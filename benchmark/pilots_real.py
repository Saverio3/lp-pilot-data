"""
Realistic Pilots 1-3 across MANY pools from on-chain data (data/onchain_*.parquet).
Correct v3 units via native sraw fetched on-chain. Fees joined from pooldays by (pool,day).

Pilot 1 runs on every USD-quote pool -> results/benchmark/BENCHMARK_ALL.csv + report.
Pilot 2 (range placement) and Pilot 3 (liquidity map) run on the flagship ETH/USDC pool.
"""
import numpy as np, pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "benchmark"; OUT.mkdir(parents=True, exist_ok=True)
TS = ROOT / "data" / "onchain_timeseries.parquet"
TD = ROOT / "data" / "onchain_tickdist.parquet"
FLAGSHIP = "0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640"
DEP_USD = 1_000_000.0


def fee_lookup():
    d = pd.read_parquet(ROOT / "data" / "uniswap_pooldays.parquet")
    d["day"] = (d["date"] // 86400).astype(int)
    return d.set_index(["pool", "day"])["fees"].to_dict()


def pilot1_pool(g, feemap):
    g = g.sort_values("block").reset_index(drop=True)
    P = g["price_usd"].to_numpy(float)
    sraw = g["sraw"].to_numpy(float)
    Lact = g["active_liquidity"].to_numpy(float)
    d1 = int(g["dec1"].iloc[0]); stable = int(g["stable_idx"].iloc[0])
    pool = g["pool"].iloc[0]
    day = (g["ts"] // 86400).astype(int).to_numpy()
    fees = np.array([feemap.get((pool, int(dd)), np.nan) for dd in day], float)
    fees = pd.Series(fees).ffill().bfill().to_numpy()
    if len(g) < 30 or not np.isfinite(P).all() or P[0] <= 0:
        return None

    tok1_usd0 = 1.0 if stable == 1 else P[0]          # USD price of token1 at start
    Vt1_raw = DEP_USD / tok1_usd0 * 10 ** d1
    Lfull = Vt1_raw / (2 * sraw[0])
    share = Lfull / (Lact + Lfull)
    fees_earned = float(np.nansum(fees * share))

    k = P[-1] / P[0]
    lp_mult, hold_mult = np.sqrt(k), (1 + k) / 2
    fees_ret = fees_earned / DEP_USD
    net = (lp_mult - 1) + fees_ret
    lvr = float(np.nansum(np.diff(np.log(P)) ** 2) / 8.0)
    ann = 365.0 / len(g)
    return {
        "pair": g["pair"].iloc[0], "chain": g["chain"].iloc[0], "fee": g["fee"].iloc[0],
        "days": len(g), "price_start": round(P[0], 2), "price_end": round(P[-1], 2),
        "avg_fee_share_pct": round(float(share.mean()) * 100, 4),
        "real_fee_apy_pct": round(fees_ret * ann * 100, 1),
        "divergence_il_pct": round((lp_mult - hold_mult) * 100, 2),
        "lvr_pct": round(lvr * 100, 2),
        "net_lp_pct": round(net * 100, 1),
        "hold_pct": round((hold_mult - 1) * 100, 1),
        "vs_hold_pct": round((net - (hold_mult - 1)) * 100, 1),
        "lp_won": bool(net > (hold_mult - 1)),
    }


# ---- Pilot 2 (flagship) ----
def effE(delta):
    return 1.0 if not np.isfinite(delta) else 1.0 / (1.0 - 1.0 / np.sqrt(1.0 + delta))

def val_per_Lh(p, pa, pb):
    s, sa, sb = np.sqrt(p), np.sqrt(pa), np.sqrt(pb)
    if p <= pa: return (1 / sa - 1 / sb) * p
    if p >= pb: return (sb - sa)
    return (s - sa) + (1 / s - 1 / sb) * p

def pilot2(g, feemap, recenter=30):
    g = g.sort_values("block").reset_index(drop=True)
    P = g["price_usd"].to_numpy(float); sraw = g["sraw"].to_numpy(float)
    Lact = g["active_liquidity"].to_numpy(float)
    day = (g["ts"] // 86400).astype(int).to_numpy(); pool = g["pool"].iloc[0]
    fees = pd.Series([feemap.get((pool, int(dd)), np.nan) for dd in day]).ffill().bfill().to_numpy()
    logret = np.diff(np.log(P), prepend=np.log(P[0]))
    vol = pd.Series(logret).rolling(30, min_periods=5).std().bfill().to_numpy()
    REBAL = 0.001
    def width(pol, t):
        return {"full_range": np.inf, "fixed_10": 0.10, "fixed_25": 0.25,
                "vol_target": float(np.clip(2*vol[t]*np.sqrt(recenter), 0.05, 2.0))}[pol]
    def run(pol):
        D = DEP_USD; t0 = 0; d = width(pol, 0); p = P[0]
        pa, pb = (0, 1e18) if not np.isfinite(d) else (p/(1+d), p*(1+d))
        Lh = D / val_per_Lh(p, pa, pb); Lconc = (D/p*1e18)/(2*sraw[0])*effE(d)
        cash = 0.0; inr = 0
        for t in range(1, len(P)):
            p = P[t]
            if pa <= p <= pb:
                inr += 1; cash += fees[t] * Lconc/(Lact[t]+Lconc)
            if (t-t0) >= recenter and t < len(P)-1:
                D = Lh*val_per_Lh(p, pa, pb) + cash; D *= (1-REBAL); cash = 0.0
                t0 = t; d = width(pol, t); pa, pb = (0,1e18) if not np.isfinite(d) else (p/(1+d), p*(1+d))
                Lh = D/val_per_Lh(p, pa, pb); Lconc = (D/p*1e18)/(2*sraw[t])*effE(d)
        return (Lh*val_per_Lh(P[-1], pa, pb)+cash - DEP_USD)/DEP_USD*100, 100*inr/len(P)
    return {pol: tuple(round(x,1) for x in run(pol)) for pol in
            ["full_range","fixed_10","fixed_25","vol_target"]}

def pilot3(td, g):
    td = td.sort_values("tick").reset_index(drop=True)
    cur = g.sort_values("block").iloc[-1]
    td["L_active"] = td["liquidity_net"].cumsum().clip(lower=0)
    td["price_usd"] = 1e12 / (1.0001 ** td["tick"])
    sraw = np.sqrt(1e12 / td["price_usd"].clip(lower=1e-9))
    td["depth"] = td["L_active"] * sraw * 0.005 / 1e18 * td["price_usd"]
    live = td[td["L_active"] > 0]["depth"]
    return {"initialised_ticks": int(len(td)), "current_price": round(float(cur["price_usd"]),1),
            "median_depth_usd_1pct": round(float(live.median()),0),
            "thin_decile_usd": round(float(live.quantile(0.1)),0),
            "thick_decile_usd": round(float(live.quantile(0.9)),0),
            "thick_to_thin_x": round(float(live.quantile(0.9)/max(live.quantile(0.1),1)),1)}


def main():
    if not TS.exists():
        print("[wait] onchain_timeseries.parquet not present yet."); return
    ts = pd.read_parquet(TS); feemap = fee_lookup()
    print(f"loaded {len(ts)} rows, {ts['pool'].nunique()} pools\n")

    rows = []
    for pool, g in ts[ts["is_usd"]].groupby("pool"):
        r = pilot1_pool(g, feemap)
        if r: rows.append({"pool": pool, **r})
    tbl = pd.DataFrame(rows).sort_values("real_fee_apy_pct", ascending=False)
    tbl.to_csv(OUT / "BENCHMARK_ALL.csv", index=False)
    print("=== PILOT 1 - benchmark across USD pools ===")
    cols = ["pair","chain","fee","real_fee_apy_pct","lvr_pct","net_lp_pct","hold_pct","vs_hold_pct","lp_won"]
    print(tbl[cols].to_string(index=False) if len(tbl) else "(no pools)")
    if len(tbl):
        print(f"\n  pools: {len(tbl)} | LP beat holding: {100*tbl['lp_won'].mean():.0f}% | "
              f"median real fee APY: {tbl['real_fee_apy_pct'].median():.1f}% | "
              f"median LVR: {tbl['lvr_pct'].median():.2f}%")

    fg = ts[ts["pool"].str.lower() == FLAGSHIP]
    lines = ["# LP Benchmark - real on-chain results\n", tbl[cols].to_markdown(index=False) if len(tbl) else "(none)", ""]
    if len(fg) >= 30:
        p2 = pilot2(fg, feemap)
        print("\n=== PILOT 2 (flagship ETH/USDC) ===")
        for k,v in p2.items(): print(f"  {k:12s} net={v[0]}% tir={v[1]}%")
        lines += ["\n## Pilot 2 (flagship)\n"] + [f"- {k}: net={v[0]}% tir={v[1]}%" for k,v in p2.items()]
    if TD.exists() and len(fg):
        p3 = pilot3(pd.read_parquet(TD), fg)
        print("\n=== PILOT 3 (flagship liquidity map) ===")
        for k,v in p3.items(): print(f"  {k}: {v}")
        lines += ["\n## Pilot 3 (flagship)\n"] + [f"- {k}: {v}" for k,v in p3.items()]
    (OUT / "REPORT_REAL.md").write_text("\n".join(lines))
    print(f"\n[ok] -> {OUT/'BENCHMARK_ALL.csv'} , {OUT/'REPORT_REAL.md'}")


if __name__ == "__main__":
    main()
