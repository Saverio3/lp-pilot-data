"""
Pilot 1 - LP Benchmark & Return Attribution engine.

For every real Uniswap pool in data/uniswap_pools.csv, reconstruct what a PASSIVE
full-range liquidity provider actually earned, and decompose it into its causes:

    net LP return  =  market exposure  +  divergence (IL)  +  fees
    (and the continuous-time arb cost, LVR, reported alongside IL)

This is measurement, not prediction - pure accounting from the price path and the
pool's realised fees. Random forest has no place here on purpose.

Inputs  : data/uniswap_pooldays.parquet  (per-pool per-day volume, tvl, fees, close)
          data/uniswap_pools.csv          (pool list)
Outputs : results/benchmark/lp_benchmark.csv   (one row per pool per window)
          results/benchmark/REPORT.md          (human summary)

Full-range constant-product maths (price ratio k = P_end / P_start, value basis):
    LP value multiple (no fees) = sqrt(k)
    Hold (50/50) multiple       = (1 + k) / 2
    => IL (return pts)          = (sqrt(k) - 1) - (k - 1)/2        <= 0
    => market exposure (pts)    = (k - 1)/2
    => fees (pts)               = sum_days( fees_usd / tvl_usd )
    => net LP (pts)             = sqrt(k) - 1 + fees
LVR (Milionis et al.) continuous arb cost for full-range CPMM:
    dLVR = (sigma^2 / 8) * V dt   ->  approx (1/8) * sum( r_t^2 )  using daily log-returns
"""
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "benchmark"
OUT.mkdir(parents=True, exist_ok=True)

WINDOWS = {"30d": 30, "90d": 90, "365d": 365, "full": None}


def metrics_for(df: pd.DataFrame, days: int | None) -> dict | None:
    """df: one pool's daily rows sorted by date. days=None -> full history."""
    df = df.sort_values("date")
    if days is not None:
        df = df.tail(days)
    df = df[(df["close"] > 0) & (df["tvl"] > 0)]
    if len(df) < 10:
        return None

    # drop bootstrap/outlier days: tiny-TVL days produce absurd daily fee yields
    med_tvl = df["tvl"].median()
    df = df[df["tvl"] >= 0.25 * med_tvl]
    if len(df) < 10:
        return None

    close = df["close"].to_numpy(float)
    k = close[-1] / close[0]                       # price ratio over window

    # fee yield: passive LP earns its TVL share of the pool's daily fees.
    # NOTE: this is the pool-BLENDED yield (fees/TVL). In Uniswap v3 a true
    # full-range passive LP earns LESS, because concentrated LPs on the current
    # price capture most fees. Separating them needs tick-level data (the moat).
    daily_yield = (df["fees"] / df["tvl"]).clip(upper=0.02)   # cap 2%/day residual spikes
    fee_yield = float((1.0 + daily_yield).prod() - 1.0)       # compounded

    # endpoint decomposition (return points, value basis)
    lp_nofee = np.sqrt(k) - 1.0
    hold = (k - 1.0) / 2.0
    il = lp_nofee - hold                           # <= 0 ; "lost to price divergence"
    net_lp = lp_nofee + fee_yield                  # what the passive LP actually made
    vs_hold = net_lp - hold                        # beat just holding?

    # LVR: continuous arb cost from realised variance of daily log returns
    logret = np.diff(np.log(close))
    lvr = float(np.sum(logret ** 2) / 8.0)         # cumulative, return points

    n = len(df)
    ann = 365.0 / n
    return {
        "days": n,
        "price_ratio_k": round(k, 4),
        "advertised_apy": round(fee_yield * ann * 100, 2),   # fees-only, annualised
        "fees_pct": round(fee_yield * 100, 2),
        "divergence_il_pct": round(il * 100, 2),
        "lvr_pct": round(lvr * 100, 2),
        "market_exposure_pct": round(hold * 100, 2),
        "net_lp_pct": round(net_lp * 100, 2),
        "hold_pct": round(hold * 100, 2),
        "vs_hold_pct": round(vs_hold * 100, 2),
        "lp_won": bool(vs_hold > 0),
    }


def main() -> None:
    pools = pd.read_csv(ROOT / "data" / "uniswap_pools.csv")
    days = pd.read_parquet(ROOT / "data" / "uniswap_pooldays.parquet")

    rows = []
    for _, p in pools.iterrows():
        sub = days[days["pool"] == p["pool"]]
        if sub.empty:
            continue
        for wname, wdays in WINDOWS.items():
            m = metrics_for(sub, wdays)
            if m is None:
                continue
            rows.append({
                "chain": p["chain"], "pair": p["pair"], "fee": p["fee"],
                "pool": p["pool"], "tvl_now": p["tvl_now"], "window": wname, **m,
            })

    res = pd.DataFrame(rows)
    res.to_csv(OUT / "lp_benchmark.csv", index=False)

    full = res[res["window"] == "full"].copy()
    w90 = res[res["window"] == "90d"].copy()

    def win_rate(d):
        return 100.0 * d["lp_won"].mean() if len(d) else float("nan")

    lines = []
    lines.append("# LP Benchmark - what passive liquidity providers actually earned\n")
    lines.append("Reconstructed from real Uniswap pool data (The Graph), 2022-2026. "
                 "Passive full-range positions. Simulation/measurement, not advice.\n")
    lines.append("> **Honest caveat - read before trusting any number here.** These use daily "
                 "pool aggregates (fees/TVL). In Uniswap v3 that is the *pool-blended* yield, "
                 "dominated by concentrated LPs on the current price; a true full-range passive "
                 "LP earns materially LESS (roughly 2-5x less fee yield). Endpoint IL also "
                 "understates the real path cost - see the LVR column, which is the correct "
                 "continuous arb cost. A trustworthy per-position number needs tick-level swap "
                 "data (the expensive compute that is the moat). Treat these as an upper-bound "
                 "sketch of the pattern, not the publishable figures.\n")
    lines.append(f"- Pools analysed: **{full['pool'].nunique()}**")
    lines.append(f"- Full-history: **{win_rate(full):.0f}%** of pools beat simply holding the two coins")
    lines.append(f"- Last 90 days: **{win_rate(w90):.0f}%** of pools beat holding")
    neg = (full["net_lp_pct"] < 0).mean() * 100
    lines.append(f"- Full-history: **{neg:.0f}%** of pools left a passive LP with a negative net return\n")

    lines.append("## The gap aggregators hide (full history, by pool)\n")
    lines.append("Advertised APY counts fees only. Net return subtracts what price divergence took back.\n")
    show = full.sort_values("tvl_now", ascending=False).head(18)
    lines.append("| Pool | Chain | Fee | Adv. APY | Fees | Lost to divergence | Net LP | vs Holding | Winner |")
    lines.append("|---|---|---|--:|--:|--:|--:|--:|:--|")
    for _, r in show.iterrows():
        winner = "LP" if r["lp_won"] else "holding"
        lines.append(
            f"| {r['pair']} | {r['chain']} | {r['fee']*100:.2f}% | "
            f"{r['advertised_apy']:.1f}% | +{r['fees_pct']:.1f}% | {r['divergence_il_pct']:.1f}% | "
            f"{r['net_lp_pct']:+.1f}% | {r['vs_hold_pct']:+.1f}% | {winner} |"
        )
    lines.append("")
    lines.append("## Attribution decomposition (net LP = market exposure + divergence + fees)\n")
    lines.append("| Pool | Chain | Market exposure | Divergence (IL) | Fees | Net LP | LVR (arb cost) |")
    lines.append("|---|---|--:|--:|--:|--:|--:|")
    for _, r in show.iterrows():
        lines.append(
            f"| {r['pair']} | {r['chain']} | {r['market_exposure_pct']:+.1f}% | "
            f"{r['divergence_il_pct']:.1f}% | +{r['fees_pct']:.1f}% | {r['net_lp_pct']:+.1f}% | "
            f"{r['lvr_pct']:.1f}% |"
        )
    lines.append("")
    (OUT / "REPORT.md").write_text("\n".join(lines))

    print(f"[ok] {len(res)} rows, {full['pool'].nunique()} pools -> {OUT/'lp_benchmark.csv'}")
    print(f"[ok] full-history LP-beats-holding: {win_rate(full):.0f}%  |  90d: {win_rate(w90):.0f}%")
    print(f"[ok] pools with negative net return (full): {neg:.0f}%")
    print("\n--- top pools by TVL (full history) ---")
    cols = ["pair", "chain", "fee", "advertised_apy", "fees_pct",
            "divergence_il_pct", "net_lp_pct", "vs_hold_pct", "lp_won"]
    print(full.sort_values("tvl_now", ascending=False).head(18)[cols].to_string(index=False))


if __name__ == "__main__":
    main()
