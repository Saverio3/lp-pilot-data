"""
Realistic Pilots 1-3 from REAL on-chain data (data/onchain_*.parquet), with correct
Uniswap v3 units. Pool: ETH/USDC 0.05% (token0 USDC 6dp, token1 WETH 18dp).

Unit note (the thing that bit the first cut): on-chain `liquidity` is defined against
the RAW sqrt-price  sraw = sqrt(price_raw),  price_raw = 1e12 / price_usd.
Fee SHARE is computed in native-L units (sraw); position VALUE uses human prices.
Fees come from the existing pooldays data (same pool), joined by day.
"""
import numpy as np, pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "benchmark"; OUT.mkdir(parents=True, exist_ok=True)
TS = ROOT / "data" / "onchain_timeseries.parquet"
TD = ROOT / "data" / "onchain_tickdist.parquet"
POOL = "0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640"
SCALE = 10 ** (18 - 6)          # 1e12, USDC/WETH decimal gap
DEP_USD = 1_000_000.0          # reference LP size: $1,000,000


def need(p):
    if not p.exists():
        print(f"[wait] {p.name} not present yet."); return False
    return True


def attach_fees(ts):
    d = pd.read_parquet(ROOT / "data" / "uniswap_pooldays.parquet")
    g = d[d["pool"] == POOL][["date", "fees"]].copy()
    g["day"] = (g["date"] // 86400).astype(int)
    fee_map = g.set_index("day")["fees"].to_dict()
    ts = ts.sort_values("block").reset_index(drop=True)
    ts["day"] = (ts["ts"] // 86400).astype(int)
    ts["fees_usd"] = ts["day"].map(fee_map).astype(float).ffill().bfill()
    return ts


# ---------------- Pilot 1: real benchmark / attribution ----------------
def pilot1(ts):
    P = ts["price"].to_numpy(float)
    Lact = ts["active_liquidity"].to_numpy(float)
    fees = ts["fees_usd"].to_numpy(float)
    sraw = np.sqrt(SCALE / P)                       # raw sqrt-price for liquidity

    # $1M full-range position -> native liquidity (constant), real fee share each day
    Vweth_raw = DEP_USD / P[0] * 1e18               # value expressed in WETH raw at t0
    Lfull = Vweth_raw / (2 * sraw[0])
    share = Lfull / (Lact + Lfull)
    fees_earned = float(np.sum(fees * share))       # USD

    k = P[-1] / P[0]
    lp_mult = np.sqrt(k)                            # full-range LP value multiple
    hold_mult = (1 + k) / 2
    il = lp_mult - hold_mult                        # divergence vs hold (value pts)
    fees_ret = fees_earned / DEP_USD
    net_lp = (lp_mult - 1) + fees_ret
    logret = np.diff(np.log(P))
    lvr = float(np.sum(logret ** 2) / 8.0)
    ann = 365.0 / len(ts)
    return {
        "window_days": len(ts),
        "price_start": round(P[0], 1), "price_end": round(P[-1], 1),
        "avg_fee_share_pct": round(float(share.mean()) * 100, 4),
        "fees_earned_usd_on_1M": round(fees_earned, 0),
        "real_fee_apy_pct": round(fees_ret * ann * 100, 1),
        "divergence_il_pct": round(il * 100, 2),
        "lvr_pct": round(lvr * 100, 2),
        "market_exposure_pct": round((hold_mult - 1) * 100, 1),
        "net_lp_pct": round(net_lp * 100, 1),
        "hold_pct": round((hold_mult - 1) * 100, 1),
        "vs_hold_pct": round((net_lp - (hold_mult - 1)) * 100, 1),
        "lp_won": bool(net_lp > (hold_mult - 1)),
    }


# ---------------- Pilot 2: range placement, real fee dilution ----------------
def effE(delta):
    # v3 capital-efficiency multiplier vs full range; full range (delta=inf) -> 1.0
    return 1.0 if not np.isfinite(delta) else 1.0 / (1.0 - 1.0 / np.sqrt(1.0 + delta))


def val_per_Lh(p, pa, pb):
    """position value (USDC) per unit human-sqrt liquidity Lh."""
    s, sa, sb = np.sqrt(p), np.sqrt(pa), np.sqrt(pb)
    if p <= pa:
        return (1 / sa - 1 / sb) * p
    if p >= pb:
        return (sb - sa)
    return (s - sa) + (1 / s - 1 / sb) * p


def pilot2(ts, recenter=30):
    P = ts["price"].to_numpy(float)
    Lact = ts["active_liquidity"].to_numpy(float)
    fees = ts["fees_usd"].to_numpy(float)
    sraw = np.sqrt(SCALE / P)
    logret = np.diff(np.log(P), prepend=np.log(P[0]))
    vol = pd.Series(logret).rolling(30, min_periods=5).std().bfill().to_numpy()

    def width(policy, t):
        if policy == "full_range": return np.inf
        if policy == "fixed_10": return 0.10
        if policy == "fixed_25": return 0.25
        if policy == "vol_target": return float(np.clip(2 * vol[t] * np.sqrt(recenter), 0.05, 2.0))

    REBAL_COST = 0.001
    def run(policy):
        D = DEP_USD; t0 = 0; d = width(policy, 0); p = P[0]
        pa, pb = (0, 1e18) if not np.isfinite(d) else (p / (1 + d), p * (1 + d))
        Lh = D / val_per_Lh(p, pa, pb)                 # position liquidity (value units)
        Lconc = (D / p * 1e18) / (2 * sraw[0]) * effE(d)   # native L for fee share
        cash_fees = 0.0; in_r = 0
        for t in range(1, len(P)):
            p = P[t]
            if pa <= p <= pb:
                in_r += 1
                share = Lconc / (Lact[t] + Lconc)
                cash_fees += fees[t] * share            # fees banked separately
            if (t - t0) >= recenter and t < len(P) - 1:
                D = Lh * val_per_Lh(p, pa, pb) + cash_fees        # realise position + fees
                D *= (1 - REBAL_COST)
                cash_fees = 0.0; t0 = t; d = width(policy, t)
                pa, pb = (0, 1e18) if not np.isfinite(d) else (p / (1 + d), p * (1 + d))
                Lh = D / val_per_Lh(p, pa, pb)
                Lconc = (D / p * 1e18) / (2 * sraw[t]) * effE(d)
        D_final = Lh * val_per_Lh(P[-1], pa, pb) + cash_fees
        return (D_final - DEP_USD) / DEP_USD * 100, 100 * in_r / len(P)

    out = {}
    for pol in ["full_range", "fixed_10", "fixed_25", "vol_target"]:
        try:
            net, tir = run(pol); out[pol] = (round(net, 1), round(tir, 0))
        except Exception as e:
            out[pol] = (f"err:{e}", None)
    return out


# ---------------- Pilot 3: liquidity map / slippage ----------------
def pilot3(td, ts):
    td = td.sort_values("tick").reset_index(drop=True)
    last = ts.sort_values("block").iloc[-1]
    cur_tick, cur_price = int(last["tick"]), float(last["price"])
    td["L_active"] = td["liquidity_net"].cumsum().clip(lower=0)
    td["price_usd"] = SCALE / (1.0001 ** td["tick"])          # tick -> human price
    sraw = np.sqrt(SCALE / td["price_usd"].clip(lower=1e-9))
    # USD trade that moves price ~1%: dAmount1 = L * sraw * 0.005 (WETH raw) -> USD
    td["depth_usd_1pct"] = td["L_active"] * sraw * 0.005 / 1e18 * td["price_usd"]
    live = td[td["L_active"] > 0]
    near = td[(td["tick"] > cur_tick - 1000) & (td["tick"] < cur_tick + 1000)]
    return {
        "initialised_ticks": int(len(td)),
        "current_price": round(cur_price, 1),
        "depth_at_price_usd_1pct": round(float(near["depth_usd_1pct"].median()), 0) if len(near) else None,
        "median_depth_usd_1pct": round(float(live["depth_usd_1pct"].median()), 0),
        "thinnest_decile_usd": round(float(live["depth_usd_1pct"].quantile(0.1)), 0),
        "thickest_decile_usd": round(float(live["depth_usd_1pct"].quantile(0.9)), 0),
        "thick_to_thin_ratio": round(float(live["depth_usd_1pct"].quantile(0.9) /
                                           max(live["depth_usd_1pct"].quantile(0.1), 1)), 1),
    }


def main():
    if not need(TS):
        return
    ts = attach_fees(pd.read_parquet(TS))
    p1 = pilot1(ts)
    print("=== PILOT 1 (real benchmark / attribution) ===")
    for k, v in p1.items(): print(f"  {k}: {v}")
    print("\n=== PILOT 2 (range placement, real fee dilution) ===")
    p2 = pilot2(ts)
    for k, v in p2.items(): print(f"  {k:12s} net={v[0]}%  time_in_range={v[1]}%")
    p3 = None
    if TD.exists():
        print("\n=== PILOT 3 (liquidity map / slippage) ===")
        p3 = pilot3(pd.read_parquet(TD), ts)
        for k, v in p3.items(): print(f"  {k}: {v}")

    lines = ["# Realistic Pilots 1-3 (real on-chain data, ETH/USDC 0.05%)\n",
             "## Pilot 1 - real LP benchmark\n"] + [f"- {k}: {v}" for k, v in p1.items()]
    lines += ["\n## Pilot 2 - range placement\n"] + [f"- {k}: net={v[0]}%  tir={v[1]}%" for k, v in p2.items()]
    if p3: lines += ["\n## Pilot 3 - liquidity map\n"] + [f"- {k}: {v}" for k, v in p3.items()]
    (OUT / "REPORT_REAL.md").write_text("\n".join(lines))
    print(f"\n[ok] -> {OUT/'REPORT_REAL.md'}")


if __name__ == "__main__":
    main()
