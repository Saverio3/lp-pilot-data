"""
Pilot 2 (hourly) - range placement tested at INTRADAY granularity.

Fixes the daily-data artefact: narrow ranges now correctly lose fees whenever the
hourly price leaves the range. Price path = Binance 1-min resampled to hourly;
base full-range fee rate = real pool fees/TVL (pooldays), pro-rated per hour.
"""
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "benchmark"
RECENTER_H = 24 * 30          # recenter monthly (hours)
REBAL_COST = 0.001
PAIRS = {"ETH_USD": "ETHUSDT", "BTC_USD": "BTCUSDT", "LINK_USD": "LINKUSDT"}
YEARS = [2022, 2023, 2024, 2025, 2026]


def eff(delta):
    return 1.0 if not np.isfinite(delta) else 1.0 / (1.0 - 1.0 / np.sqrt(1.0 + delta))


def pos_value(p, pa, pb, L=1.0):
    s, sa, sb = np.sqrt(p), np.sqrt(pa), np.sqrt(pb)
    if p < pa:
        x, y = L * (1 / sa - 1 / sb), 0.0
    elif p > pb:
        x, y = 0.0, L * (sb - sa)
    else:
        x, y = L * (1 / s - 1 / sb), L * (s - sa)
    return y + x * p


def simulate(price, fee_per_step, delta_series):
    n = len(price)
    cash, t0, d = 1.0, 0, delta_series[0]
    pa, pb = price[0] / (1 + d), price[0] * (1 + d)
    L = cash / pos_value(price[0], pa, pb)
    in_range, fees = 0, 0.0
    for t in range(1, n):
        p = price[t]
        if pa <= p <= pb:
            in_range += 1
            fees += fee_per_step * eff(d)
        if (t - t0) >= RECENTER_H and t < n - 1:
            cash = L * pos_value(p, pa, pb) * (1 + fees) * (1 - REBAL_COST)
            fees, t0, d = 0.0, t, delta_series[t]
            pa, pb = p / (1 + d), p * (1 + d)
            L = cash / pos_value(p, pa, pb)
    return L * pos_value(price[-1], pa, pb) * (1 + fees) - 1.0, in_range / n


def load_hourly(sym):
    frames = []
    for y in YEARS:
        f = ROOT / "data" / f"{sym}_1m_{y}.parquet"
        if f.exists():
            frames.append(pd.read_parquet(f, columns=["t", "close"]))
    d = pd.concat(frames).drop_duplicates("t").sort_values("t")
    d["ts"] = pd.to_datetime(d["t"], unit="ms")
    h = d.set_index("ts")["close"].resample("1h").last().dropna()
    return h.to_numpy(float)


def main():
    days = pd.read_parquet(ROOT / "data" / "uniswap_pooldays.parquet")
    rows = []
    for pair, sym in PAIRS.items():
        sub = days[days["pair"] == pair]
        pool = sub.groupby("pool")["tvl"].median().idxmax()
        g = sub[sub["pool"] == pool]
        g = g[(g["close"] > 0) & (g["tvl"] > 0)]
        daily_fee = float((g["fees"] / g["tvl"]).clip(upper=0.02).median())
        fee_per_h = daily_fee / 24.0

        price = load_hourly(sym)
        logret = np.diff(np.log(price), prepend=np.log(price[0]))
        # trailing 30d (720h) realised vol, expressed per-step
        vol_h = pd.Series(logret).rolling(720, min_periods=48).std().bfill().to_numpy()
        vol_delta = np.clip(2.0 * vol_h * np.sqrt(RECENTER_H), 0.05, 2.0)

        policies = {
            "full_range": np.full(len(price), np.inf),
            "fixed_10": np.full(len(price), 0.10),
            "fixed_25": np.full(len(price), 0.25),
            "fixed_50": np.full(len(price), 0.50),
            "vol_target": vol_delta,
        }
        out = {}
        for name, ds in policies.items():
            net, tir = simulate(price, fee_per_h, ds)
            out[name] = net
            rows.append({"pair": pair, "policy": name,
                         "net_return_pct": round(net * 100, 1),
                         "time_in_range_pct": round(tir * 100, 1)})
        hs = max(simulate(price, fee_per_h, np.full(len(price), dd))[0]
                 for dd in (0.05, 0.10, 0.15, 0.25, 0.35, 0.5, 0.75, 1.0))
        rows.append({"pair": pair, "policy": "hindsight_best",
                     "net_return_pct": round(hs * 100, 1), "time_in_range_pct": None})

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "pilot2_hourly.csv", index=False)
    piv = df.pivot_table(index="pair", columns="policy", values="net_return_pct", aggfunc="first")
    order = ["full_range", "fixed_10", "fixed_25", "fixed_50", "vol_target", "hindsight_best"]
    piv = piv[[c for c in order if c in piv.columns]]
    tir = df.pivot_table(index="pair", columns="policy", values="time_in_range_pct", aggfunc="first")

    print("=== Pilot 2 HOURLY: net return by policy (%) ===\n")
    print(piv.round(1).to_string())
    print("\n=== time in range (%) ===\n")
    print(tir[["fixed_10", "fixed_25", "fixed_50", "vol_target"]].round(0).to_string())
    print("\n=== vol_target vs best naive ===")
    naive = ["full_range", "fixed_10", "fixed_25", "fixed_50"]
    for pair in piv.index:
        vt, bn = piv.loc[pair, "vol_target"], piv.loc[pair, naive].max()
        print(f"  {pair:9s} vol_target={vt:8.1f}%  best_naive={bn:8.1f}%  edge={vt-bn:+7.1f}pp")
    print(f"\n  AVG vol_target={piv['vol_target'].mean():.1f}%  "
          f"avg best-naive={piv[naive].max(axis=1).mean():.1f}%  "
          f"edge={piv['vol_target'].mean()-piv[naive].max(axis=1).mean():+.1f}pp")
    (OUT / "PILOT2_HOURLY.md").write_text(
        "# Pilot 2 (hourly) - range placement net return %\n\n" + piv.round(1).to_markdown() + "\n")


if __name__ == "__main__":
    main()
