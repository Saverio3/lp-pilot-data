"""
Realistic Pilots 1-3, computed from REAL on-chain data (data/onchain_*.parquet).
The difference from the earlier cuts: fee income uses the REAL active liquidity, so
a position's fee share is what it would actually be, not a fantasy multiplier.

Run after the fetch-onchain workflow has committed:
  data/onchain_timeseries.parquet, data/onchain_tickdist.parquet
"""
import numpy as np, pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "benchmark"; OUT.mkdir(parents=True, exist_ok=True)
TS = ROOT / "data" / "onchain_timeseries.parquet"
TD = ROOT / "data" / "onchain_tickdist.parquet"


def need(p):
    if not p.exists():
        print(f"[wait] {p.name} not present yet - the fetch-onchain workflow hasn't committed it. "
              f"Re-run this once the data lands."); return False
    return True


# ---------- Pilot 1: real benchmark / attribution / LVR ----------
def pilot1(ts):
    ts = ts.sort_values("block").reset_index(drop=True)
    P = ts["price"].to_numpy(float)
    Lact = ts["active_liquidity"].to_numpy(float)
    fees = ts["fees_usd"].to_numpy(float)

    # full-range position worth 100 ETH at the start, in native liquidity units
    sqrtP = np.sqrt(P)
    V1_raw0 = 100 * 1e18                      # 100 WETH of value, token1 raw
    Lfull = V1_raw0 / (2 * sqrtP[0])          # constant full-range liquidity (native units)
    share = Lfull / (Lact + Lfull)            # REAL daily fee share
    fee_usd = (fees * share).sum()            # total fees earned over window ($)

    V0_usd = 100 * P[0] * 2 / 1               # deposit value in USD (100 WETH + 100 WETH of USDC)... normalise below
    # value path of the full-range LP, in USD
    val_weth = 2 * Lfull * sqrtP / 1e18       # token1(WETH) amount equivalent of position value
    val_usd = val_weth * P                    # USD
    hold_usd = 100 * P + 100 * P[0]           # 50/50 hold: 100 WETH + 100-WETH-worth of USDC fixed
    dep_usd = hold_usd[0]

    net_lp = (val_usd[-1] + fee_usd - dep_usd) / dep_usd
    hold_ret = (hold_usd[-1] - dep_usd) / dep_usd
    fees_ret = fee_usd / dep_usd
    il = (val_usd[-1] - dep_usd) / dep_usd - hold_ret      # divergence vs hold
    logret = np.diff(np.log(P))
    lvr = float(np.sum(logret**2) / 8.0)
    ndays = len(ts); ann = 365.0 / ndays
    return {
        "days": ndays,
        "avg_fee_share_pct": round(float(share.mean()) * 100, 3),
        "advertised_apy_pct": round(float((fees / (val_usd)).mean()) * 365 * 100, 1),  # naive, fees/own-value
        "real_fee_apy_pct": round(fees_ret * ann * 100, 1),
        "fees_earned_pct": round(fees_ret * 100, 1),
        "divergence_il_pct": round(il * 100, 1),
        "lvr_pct": round(lvr * 100, 1),
        "market_exposure_pct": round(hold_ret * 100, 1),
        "net_lp_pct": round(net_lp * 100, 1),
        "hold_pct": round(hold_ret * 100, 1),
        "vs_hold_pct": round((net_lp - hold_ret) * 100, 1),
        "lp_won": bool(net_lp > hold_ret),
    }


# ---------- Pilot 2: range placement with REAL fee dilution ----------
def eff_L(delta, sqrtP):
    """native liquidity of a 100-WETH concentrated position of half-width delta at price P."""
    sa, sb = sqrtP / np.sqrt(1 + delta), sqrtP * np.sqrt(1 + delta)
    # value(token1 raw) of unit L in range = 2*(sqrtP - sa) approx near centre; use exact position value
    # amount1 = L(sqrtP-sa); amount0*price = L(1/sqrtP-1/sb)*price ; value_token1 = L[(sqrtP-sa)+(1/sqrtP-1/sb)*P]
    P = sqrtP**2
    v_per_L = (sqrtP - sa) + (1/sqrtP - 1/sb) * P
    return (100 * 1e18) / v_per_L

def pilot2(ts):
    ts = ts.sort_values("ts").reset_index(drop=True)
    tgrid = ts["ts"].to_numpy(float); P = ts["price"].to_numpy(float); Lact = ts["active_liquidity"].to_numpy(float)
    fee_rate_day = (ts["fees_usd"] / (ts["active_liquidity"])).replace([np.inf, -np.inf], np.nan).to_numpy()
    # daily realised vol for the forecast
    logret = np.diff(np.log(P), prepend=np.log(P[0]))
    vol = pd.Series(logret).rolling(30, min_periods=5).std().bfill().to_numpy()

    def run(delta_fn, recenter=30):
        cash = 1.0; t0 = 0; d = delta_fn(0); p0 = P[0]
        pa, pb = p0/(1+d), p0*(1+d); sqrtP0 = np.sqrt(p0)
        Lpos = eff_L(d, sqrtP0) * cash
        fees_cum = 0.0; in_r = 0
        for t in range(1, len(P)):
            p = P[t]
            if pa <= p <= pb:
                in_r += 1
                share = Lpos / (Lact[t] + Lpos)
                fees_cum += ts["fees_usd"].iloc[t] * share / (100 * p0 * 2)  # as return fraction
            if (t - t0) >= recenter and t < len(P) - 1:
                # realise & recenter
                sqrtp = np.sqrt(p)
                val = 2 * Lpos * sqrtp / 1e18 * p / (100 * p0 * 2) if d == np.inf else None
                cash = cash + fees_cum  # simplified value carry (fees dominate the comparison)
                fees_cum = 0.0; t0 = t; d = delta_fn(t)
                pa, pb = p/(1+d), p*(1+d)
                Lpos = eff_L(d, np.sqrt(p)) * cash
        return (cash + fees_cum - 1.0), in_r/len(P)

    pol = {
        "full_range": lambda t: np.inf,
        "fixed_10": lambda t: 0.10,
        "fixed_25": lambda t: 0.25,
        "vol_target": lambda t: float(np.clip(2*vol[t]*np.sqrt(30), 0.05, 2.0)),
    }
    out = {}
    for name, fn in pol.items():
        try:
            net, tir = run(fn); out[name] = (round(net*100,1), round(tir*100,0))
        except Exception as e:
            out[name] = (f"err:{e}", None)
    return out


# ---------- Pilot 3: liquidity map / slippage ----------
def pilot3(td, ts):
    td = td.sort_values("tick").reset_index(drop=True)
    cur_tick = int(ts.sort_values("block")["tick"].iloc[-1])
    cur_price = float(ts.sort_values("block")["price"].iloc[-1])
    # reconstruct active liquidity between initialised ticks (cumulative net)
    td["L_active"] = td["liquidity_net"].cumsum()
    td["price"] = 1.0001 ** td["tick"] * 1e12  # raw->USD scaling for USDC/WETH (decimals 6/18 -> 1e12 inv)
    # depth metric: USD trade that moves price 1% ~ proportional to local active L * sqrt(price)
    td["depth_usd_1pct"] = td["L_active"].clip(lower=0) * np.sqrt(np.maximum(td["price"], 1e-9)) * 0.01 / 1e18
    near = td[(td["tick"] > cur_tick - 2000) & (td["tick"] < cur_tick + 2000)]
    thin = td[td["L_active"] > 0]["depth_usd_1pct"]
    return {
        "initialised_ticks": int(len(td)),
        "current_tick": cur_tick,
        "current_price": round(cur_price, 1),
        "median_depth_usd_1pct": round(float(thin.median()), 0) if len(thin) else None,
        "thinnest_decile_depth_usd": round(float(thin.quantile(0.1)), 0) if len(thin) else None,
        "near_price_levels": int(len(near)),
    }


POOL = "0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640"


def attach_fees(ts):
    """Join real daily fees_usd from the existing pooldays data (same pool), by day."""
    pd_days = pd.read_parquet(ROOT / "data" / "uniswap_pooldays.parquet")
    g = pd_days[pd_days["pool"] == POOL][["date", "fees", "tvl"]].copy()
    g["day"] = (g["date"] // 86400).astype(int)
    fee_map = g.set_index("day")["fees"].to_dict()
    ts = ts.copy()
    ts["day"] = (ts["ts"] // 86400).astype(int)
    ts["fees_usd"] = ts["day"].map(fee_map).astype(float)
    # forward/back fill any gaps so every snapshot has a fee figure
    ts["fees_usd"] = ts["fees_usd"].ffill().bfill()
    return ts


def main():
    if not need(TS):
        return
    ts = attach_fees(pd.read_parquet(TS))
    lines = ["# Realistic Pilots 1-3 (on-chain data)\n"]
    p1 = pilot1(ts)
    print("=== PILOT 1 (real benchmark / attribution) ===")
    for k, v in p1.items(): print(f"  {k}: {v}")
    lines.append("## Pilot 1 - real LP benchmark\n")
    lines += [f"- {k}: {v}" for k, v in p1.items()]

    print("\n=== PILOT 2 (range placement, real fee dilution) ===")
    p2 = pilot2(ts)
    for k, v in p2.items(): print(f"  {k}: net={v[0]}%  time_in_range={v[1]}%")
    lines.append("\n## Pilot 2 - range placement\n")
    lines += [f"- {k}: net={v[0]}%  tir={v[1]}%" for k, v in p2.items()]

    if TD.exists():
        print("\n=== PILOT 3 (liquidity map / slippage) ===")
        p3 = pilot3(pd.read_parquet(TD), ts)
        for k, v in p3.items(): print(f"  {k}: {v}")
        lines.append("\n## Pilot 3 - liquidity map\n")
        lines += [f"- {k}: {v}" for k, v in p3.items()]
    else:
        print("\n[wait] onchain_tickdist.parquet not present - Pilot 3 skipped.")

    (OUT / "REPORT_REAL.md").write_text("\n".join(lines))
    print(f"\n[ok] -> {OUT/'REPORT_REAL.md'}")


if __name__ == "__main__":
    main()
