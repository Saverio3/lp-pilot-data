"""
Pilot 2 - Optimal concentrated-liquidity range placement (forecasting).

Question: does setting your Uniswap v3 range WIDTH from a volatility FORECAST beat
naive fixed-width and full-range policies - and by how much vs a hindsight-optimal
upper bound?

This is prediction, so forecasting/ML belongs here (unlike Pilot 1). We compare:
    - full_range                     (always in range, low fees)
    - fixed_10 / fixed_25 / fixed_50 (static +/- width, monthly recenter)
    - vol_target                     (width from trailing realised-vol forecast)
    - hindsight_best_fixed           (best fixed width chosen with future knowledge - a ceiling)

Grounded on REAL pool data (The Graph pooldays): daily price = pool close,
base full-range fee rate = that pool's realised fees/TVL. Concentrating to +/-d
multiplies fee density by the v3 capital-efficiency factor E(d)=1/(1-1/sqrt(1+d)).

Honest caveats: daily granularity misses intraday range exits (so narrow-range
fees are an upper bound); fee density uses the standard E(d) approximation.
The POLICY COMPARISON is apples-to-apples because every policy runs identically.
"""
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "benchmark"
OUT.mkdir(parents=True, exist_ok=True)

RECENTER_DAYS = 30          # re-centre monthly
REBAL_COST = 0.001          # 0.1% of value per recenter (gas + conversion)
PAIRS = ["ETH_USD", "BTC_USD", "LINK_USD"]   # pairs with a real USD pool


def eff(delta: float) -> float:
    """v3 capital-efficiency multiplier for a symmetric +/-delta range vs full range."""
    if not np.isfinite(delta):
        return 1.0
    return 1.0 / (1.0 - 1.0 / np.sqrt(1.0 + delta))


def pos_value(p, pa, pb, L=1.0):
    """Value (in numeraire) of a v3 position L over [pa,pb] at price p."""
    s, sa, sb = np.sqrt(p), np.sqrt(pa), np.sqrt(pb)
    if p < pa:
        x, y = L * (1 / sa - 1 / sb), 0.0
    elif p > pb:
        x, y = 0.0, L * (sb - sa)
    else:
        x, y = L * (1 / s - 1 / sb), L * (s - sa)
    return y + x * p


def simulate(price, base_fee, delta_series):
    """Walk the price path; recenter every RECENTER_DAYS using delta_series[t].
    Returns net multiple, fee multiple, time-in-range fraction."""
    n = len(price)
    cash = 1.0                       # portfolio value, start 1.0
    # open first position
    t0 = 0
    d = delta_series[0]
    p0 = price[0]
    pa, pb = p0 / (1 + d), p0 * (1 + d)
    L = cash / pos_value(p0, pa, pb)
    in_range_days = 0
    fees_cum = 0.0
    for t in range(1, n):
        p = price[t]
        # fees accrue only while price is inside the active range
        if pa <= p <= pb:
            in_range_days += 1
            fees_cum += base_fee * eff(d)
        # recenter?
        if (t - t0) >= RECENTER_DAYS and t < n - 1:
            cash = L * pos_value(p, pa, pb) * (1 + fees_cum)   # realise value + fees
            cash *= (1 - REBAL_COST)
            fees_cum = 0.0
            t0 = t
            d = delta_series[t]
            pa, pb = p / (1 + d), p * (1 + d)
            L = cash / pos_value(p, pa, pb)
    final = L * pos_value(price[-1], pa, pb) * (1 + fees_cum)
    return final - 1.0, fees_cum, in_range_days / n


def main():
    days = pd.read_parquet(ROOT / "data" / "uniswap_pooldays.parquet")
    rows = []
    for pair in PAIRS:
        sub = days[days["pair"] == pair]
        if sub.empty:
            continue
        # deepest pool for this pair
        pool = sub.groupby("pool")["tvl"].median().idxmax()
        g = sub[sub["pool"] == pool].sort_values("date")
        g = g[(g["close"] > 0) & (g["tvl"] > 0)]
        g = g[g["tvl"] >= 0.25 * g["tvl"].median()]
        price = g["close"].to_numpy(float)
        if len(price) < 200:
            continue
        base_fee = float((g["fees"] / g["tvl"]).clip(upper=0.02).median())  # daily full-range fee rate

        # trailing 30d realised daily vol -> forecast
        logret = np.diff(np.log(price), prepend=np.log(price[0]))
        vol = pd.Series(logret).rolling(30, min_periods=5).std().bfill().to_numpy()
        horizon = np.sqrt(RECENTER_DAYS)
        vol_delta = np.clip(2.0 * vol * horizon, 0.05, 2.0)   # cover ~+/-2 sigma over the month

        policies = {
            "full_range":  np.full(len(price), np.inf),
            "fixed_10":    np.full(len(price), 0.10),
            "fixed_25":    np.full(len(price), 0.25),
            "fixed_50":    np.full(len(price), 0.50),
            "vol_target":  vol_delta,
        }
        res = {}
        for name, ds in policies.items():
            net, _, tir = simulate(price, base_fee, ds)
            res[name] = (net, tir)
        # hindsight best fixed width
        hs = max(
            (simulate(price, base_fee, np.full(len(price), dd))[0], dd)
            for dd in (0.05, 0.10, 0.15, 0.25, 0.35, 0.50, 0.75, 1.0)
        )
        for name, (net, tir) in res.items():
            rows.append({"pair": pair, "pool": pool, "days": len(price),
                         "policy": name, "net_return_pct": round(net * 100, 1),
                         "time_in_range_pct": round(tir * 100, 1)})
        rows.append({"pair": pair, "pool": pool, "days": len(price),
                     "policy": "hindsight_best", "net_return_pct": round(hs[0] * 100, 1),
                     "time_in_range_pct": None})

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "pilot2_range_placement.csv", index=False)

    piv = df.pivot_table(index="pair", columns="policy", values="net_return_pct", aggfunc="first")
    order = ["full_range", "fixed_10", "fixed_25", "fixed_50", "vol_target", "hindsight_best"]
    piv = piv[[c for c in order if c in piv.columns]]

    print("=== Pilot 2: net return by policy (%), real pool price + fee data ===\n")
    print(piv.round(1).to_string())
    print("\n=== did vol_target beat the naive policies? ===")
    naive = ["full_range", "fixed_10", "fixed_25", "fixed_50"]
    for pair in piv.index:
        vt = piv.loc[pair, "vol_target"]
        best_naive = piv.loc[pair, [c for c in naive if c in piv.columns]].max()
        hs = piv.loc[pair, "hindsight_best"]
        gap = (vt - best_naive)
        capture = 100 * (vt - piv.loc[pair, naive].min()) / (hs - piv.loc[pair, naive].min()) if hs != piv.loc[pair, naive].min() else float("nan")
        print(f"  {pair:9s} vol_target={vt:7.1f}%  best_naive={best_naive:7.1f}%  "
              f"edge={gap:+6.1f}pp  hindsight={hs:7.1f}%")

    avg_vt = piv["vol_target"].mean()
    avg_bn = piv[naive].max(axis=1).mean()
    print(f"\n  AVG  vol_target={avg_vt:.1f}%  avg best-naive={avg_bn:.1f}%  edge={avg_vt-avg_bn:+.1f}pp")
    (OUT / "PILOT2.md").write_text(
        "# Pilot 2 - range placement (net return %, by policy)\n\n"
        "Real pool price + fee data. Daily granularity (narrow-range fees are an upper bound).\n\n"
        + piv.round(1).to_markdown() + "\n"
    )
    print(f"\n[ok] -> {OUT/'pilot2_range_placement.csv'} , {OUT/'PILOT2.md'}")


if __name__ == "__main__":
    main()
