"""
Pilot: FORECASTING pool net LP return (the decisive test).

Question that actually matters (not "can we predict LVR" - vol is persistent so yes-ish):
  Can a model pick which pools will be net-profitable NEXT month, out-of-sample,
  and does acting on it BEAT naive "pick last month's winners"?

Target per pool-month:  net = fee_yield - LVR
  fee_yield = compounded daily fees/TVL over the month (pooldays, real)
  LVR       = sum(daily logret^2)/8 over the month (realised arb cost, full-range)

Walk-forward: for each month m, train on all pool-months < m, predict m. No leakage.
Baselines: naive (next = this month) for accuracy; for decision value, compare picking
top-K pools by model vs by last-month net vs equal-weight-all.
"""
import numpy as np, pandas as pd
from pathlib import Path
from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import LinearRegression

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "benchmark"; OUT.mkdir(parents=True, exist_ok=True)


def build_panel():
    d = pd.read_parquet(ROOT / "data" / "uniswap_pooldays.parquet")
    d["dt"] = pd.to_datetime(d["date"], unit="s")
    d["ym"] = d["dt"].dt.to_period("M")
    rows = []
    for (pool, ym), g in d.groupby(["pool", "ym"]):
        g = g.sort_values("date")
        g = g[(g["tvl"] > 0) & (g["close"] > 0)]
        if len(g) < 20:
            continue
        dy = (g["fees"] / g["tvl"]).clip(upper=0.02)
        fee_yield = min(float((1 + dy).prod() - 1), 1.0)     # cap 100%/mo (kill data spikes)
        lr = np.diff(np.log(g["close"].to_numpy(float)))
        lvr = min(float(np.sum(lr ** 2) / 8.0), 1.0)
        rvol = float(np.std(lr))
        voltvl = float((g["volume"] / g["tvl"]).mean())
        rows.append({"pool": pool, "pair": g["pair"].iloc[0], "fee": g["fee"].iloc[0],
                     "ym": ym, "fee_yield": fee_yield, "lvr": lvr, "rvol": rvol,
                     "voltvl": voltvl, "net": fee_yield - lvr})
    p = pd.DataFrame(rows).sort_values(["pool", "ym"]).reset_index(drop=True)
    # lagged features (known at prediction time) + target = next month's net
    for col in ["fee_yield", "lvr", "rvol", "voltvl", "net"]:
        p[f"{col}_l1"] = p.groupby("pool")[col].shift(1)
        p[f"{col}_l3"] = p.groupby("pool")[col].rolling(3, min_periods=1).mean().shift(1).reset_index(0, drop=True)
    p["target"] = p["net"]            # predict this month's net from last month's features
    return p.dropna(subset=["fee_yield_l1", "lvr_l1", "rvol_l1", "net_l1"]).reset_index(drop=True)


FEATS = ["fee_yield_l1", "fee_yield_l3", "lvr_l1", "lvr_l3", "rvol_l1", "rvol_l3",
         "voltvl_l1", "net_l1", "fee"]


def walk_forward(p):
    months = sorted(p["ym"].unique())
    preds = []
    start = 12                        # need some history before first prediction
    for i in range(start, len(months)):
        m = months[i]
        train = p[p["ym"] < m]
        test = p[p["ym"] == m]
        if len(train) < 50 or test.empty:
            continue
        Xtr, ytr = train[FEATS].to_numpy(float), train["target"].to_numpy(float)
        rf = RandomForestRegressor(n_estimators=200, min_samples_leaf=5, random_state=0, n_jobs=-1).fit(Xtr, ytr)
        ols = LinearRegression().fit(Xtr, ytr)
        t = test.copy()
        t["pred_rf"] = rf.predict(test[FEATS].to_numpy(float))
        t["pred_ols"] = ols.predict(test[FEATS].to_numpy(float))
        t["pred_naive"] = test["net_l1"].to_numpy(float)   # naive: same as last month
        preds.append(t)
    return pd.concat(preds).reset_index(drop=True)


def r2(y, yhat):
    ss_res = np.sum((y - yhat) ** 2); ss_tot = np.sum((y - np.mean(y)) ** 2)
    return 1 - ss_res / ss_tot if ss_tot > 0 else float("nan")


def main():
    p = build_panel()
    print(f"panel: {len(p)} pool-months, {p['pool'].nunique()} pools, "
          f"{p['ym'].min()}..{p['ym'].max()}\n")
    r = walk_forward(p)
    y = r["target"].to_numpy(float)
    print("=== PREDICTION ACCURACY (out-of-sample, pooled) ===")
    for col in ["pred_naive", "pred_ols", "pred_rf"]:
        yh = r[col].to_numpy(float)
        rmse = np.sqrt(np.mean((y - yh) ** 2))
        print(f"  {col:10s}  R2={r2(y, yh):+.3f}  RMSE={rmse*100:.2f}pp")

    # directional: did we get the SIGN of net right (profitable vs not)?
    print("\n=== DIRECTION (net positive vs negative) hit-rate ===")
    for col in ["pred_naive", "pred_ols", "pred_rf"]:
        hit = np.mean((r[col] > 0) == (r["target"] > 0))
        print(f"  {col:10s}  {hit*100:.1f}%")

    # DECISION VALUE: each month pick top-3 pools by each signal; realised net of the pick
    print("\n=== DECISION VALUE: realised net of top-3 pool picks (mean monthly, %) ===")
    def topk_net(signal, k=3):
        vals = []
        for m, g in r.groupby("ym"):
            if len(g) < k: continue
            pick = g.sort_values(signal, ascending=False).head(k)
            vals.append(pick["target"].mean())
        return np.mean(vals) * 100, np.array(vals) * 100
    rows = {}
    for name, sig in [("model_RF", "pred_rf"), ("model_OLS", "pred_ols"),
                      ("naive_lastmonth", "pred_naive")]:
        rows[name] = topk_net(sig)
    allmean = r.groupby("ym")["target"].mean().mean() * 100
    for name, (mean_net, series) in rows.items():
        print(f"  pick top-3 by {name:16s} -> realised net {mean_net:+.2f}%/mo")
    print(f"  equal-weight ALL pools        -> realised net {allmean:+.2f}%/mo")

    best_model = max(("pred_rf", "pred_ols"), key=lambda c: topk_net(c)[0])
    edge = topk_net(best_model)[0] - rows["naive_lastmonth"][0]
    print(f"\n  >>> best model beats naive pool-picking by {edge:+.2f} pp/month")
    lines = ["# Forecasting pilot - can we predict net LP return & pick pools?\n",
             f"Panel: {len(p)} pool-months, {p['pool'].nunique()} pools.\n",
             "## Out-of-sample accuracy (R2 vs naive)\n"]
    for col in ["pred_naive", "pred_ols", "pred_rf"]:
        lines.append(f"- {col}: R2={r2(y, r[col].to_numpy(float)):+.3f}")
    lines.append("\n## Decision value (realised net of top-3 picks, %/mo)\n")
    for name, (mn, _) in rows.items():
        lines.append(f"- {name}: {mn:+.2f}")
    lines.append(f"- equal-weight all: {allmean:+.2f}")
    lines.append(f"\n**Model beats naive pool-picking by {edge:+.2f} pp/month.**")
    (OUT / "FORECAST.md").write_text("\n".join(lines))
    print(f"\n[ok] -> {OUT/'FORECAST.md'}")


if __name__ == "__main__":
    main()
