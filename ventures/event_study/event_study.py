"""
Pilot A - Causal event studies for crypto via SYNTHETIC CONTROL.

Question: when a chain ships an upgrade (or any dated event), did it CAUSALLY move
TVL, and by how much - vs what would have happened anyway?

Method: build a "synthetic twin" of the target chain as a weighted blend of OTHER
chains (donors) that tracked it closely BEFORE the event. Non-negative weights that
sum to 1, fit on the pre-event window. Post-event gap (actual - synthetic) = effect.
Placebo: run the same method pretending each donor had the event; if fake effects are
as big as the real one, the result is noise. p-value = rank of real effect among placebos.

Data: DeFiLlama historical chain TVL (free, no key):
  https://api.llama.fi/v2/historicalChainTvl/{chain}

Run:  python event_study.py            (fetch real data, run all events)
      python event_study.py --selftest (no network: validate the maths on simulated data)
"""
import sys, json, time
import numpy as np
import pandas as pd
from pathlib import Path
from scipy.optimize import nnls

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "results"; OUT.mkdir(exist_ok=True)

# (target_chain, event_date, label). Chains are DeFiLlama slugs. Dates approximate; refine later.
EVENTS = [
    ("Arbitrum", "2023-03-23", "ARB token airdrop / token launch"),
    ("Optimism", "2022-05-31", "OP token launch"),
    ("Polygon", "2023-01-17", "zkEVM mainnet beta announce window"),
    ("Base", "2023-08-09", "Base mainnet open to public"),
    ("Avalanche", "2023-04-05", "Avalanche Cortina upgrade window"),
    ("Sui", "2023-05-03", "Sui mainnet launch"),
]
DONORS = ["Ethereum", "BSC", "Solana", "Tron", "Avalanche", "Polygon", "Arbitrum",
          "Optimism", "Base", "Fantom", "Cronos", "Mantle", "Linea", "Sui", "Aptos",
          "Gnosis", "Celo", "Metis", "Blast", "Scroll"]

PRE, POST = 60, 45   # days before/after used for fit / effect


def synth_control(target_pre, donors_pre):
    """Non-negative weights (sum~1) mapping donors to target over the pre window.
    target_pre: (T,) ; donors_pre: (n_donors, T) ; returns w: (n_donors,)."""
    A = donors_pre.T                                  # (T, n_donors)
    b = target_pre                                    # (T,)
    ones = np.ones((1, donors_pre.shape[0])) * 10.0   # soft sum-to-1 constraint
    A_aug = np.vstack([A, ones])                      # (T+1, n_donors)
    b_aug = np.concatenate([b, [10.0]])               # (T+1,)
    w, _ = nnls(A_aug, b_aug)
    s = w.sum()
    return w / s if s > 0 else w


def effect_for(series_map, target, t0_idx):
    """Return pct effect = mean post-event gap / pre-event level, using donors."""
    tgt = series_map[target]
    donor_names = [d for d in series_map if d != target]
    D = np.array([series_map[d] for d in donor_names])      # donors x time
    pre_t = tgt[t0_idx - PRE:t0_idx]
    pre_D = D[:, t0_idx - PRE:t0_idx]
    base = np.mean(pre_t)
    if base <= 0 or pre_t.shape[0] < PRE:
        return None
    # normalise to pre-event mean = 1 so chains of different size are comparable
    w = synth_control(pre_t / base, pre_D / np.maximum(pre_D.mean(axis=1, keepdims=True), 1e-9))
    synth = (w @ (D / np.maximum(D.mean(axis=1, keepdims=True), 1e-9)))
    actual = tgt / base
    post_gap = actual[t0_idx:t0_idx + POST] - synth[t0_idx:t0_idx + POST]
    return float(np.mean(post_gap) * 100)   # pct-of-pre-level effect


def selftest():
    # simulate: common trend + target gets a +20% step after t0
    np.random.seed(0)
    n, t0 = 160, 100
    trend = np.cumsum(np.random.normal(0, 0.5, n)) + 100
    donors = {f"d{i}": trend * (0.8 + 0.4*np.random.rand()) + np.random.normal(0, 1, n)
              for i in range(8)}
    target = trend.copy()
    target[t0:] *= 1.20   # true +20% effect
    series = {"TARGET": target, **donors}
    eff = effect_for(series, "TARGET", t0)
    # placebo on donors
    placebos = [effect_for(series, d, t0) for d in donors]
    placebos = [p for p in placebos if p is not None]
    pval = (1 + sum(abs(p) >= abs(eff) for p in placebos)) / (1 + len(placebos))
    print(f"[selftest] estimated effect = {eff:.1f}% (true = ~20%), placebo p = {pval:.2f}")
    assert 10 < eff < 30, "synthetic control did not recover the known effect"
    print("[selftest] PASS - maths recovers a known +20% effect")


def fetch_chain_tvl(chain):
    import requests
    url = f"https://api.llama.fi/v2/historicalChainTvl/{chain}"
    r = requests.get(url, timeout=60); r.raise_for_status()
    d = pd.DataFrame(r.json())
    d["date"] = pd.to_datetime(d["date"], unit="s").dt.normalize()
    return d.set_index("date")["tvl"]


def main():
    import requests
    chains = sorted(set(DONORS + [e[0] for e in EVENTS]))
    tvl = {}
    for c in chains:
        try:
            tvl[c] = fetch_chain_tvl(c); print(f"  fetched {c}: {len(tvl[c])} days")
        except Exception as e:
            print(f"  {c}: fetch failed {e}")
        time.sleep(0.3)

    rows = []
    for target, date, label in EVENTS:
        if target not in tvl:
            continue
        t0 = pd.Timestamp(date).normalize()
        # common daily grid across available chains around the event
        idx = pd.date_range(t0 - pd.Timedelta(days=PRE + 5), t0 + pd.Timedelta(days=POST + 5))
        smap = {}
        for c, s in tvl.items():
            ss = s.reindex(idx).interpolate().bfill().ffill()
            if ss.notna().all() and ss.min() > 0:
                smap[c] = ss.to_numpy(float)
        if target not in smap or len(smap) < 6:
            print(f"  [skip] {target} {date}: not enough donor coverage")
            continue
        t0_idx = list(idx).index(t0)
        eff = effect_for(smap, target, t0_idx)
        placebos = [effect_for(smap, d, t0_idx) for d in smap if d != target]
        placebos = [p for p in placebos if p is not None]
        pval = (1 + sum(abs(p) >= abs(eff) for p in placebos)) / (1 + len(placebos)) if eff is not None else None
        rows.append({"target": target, "event": label, "date": date,
                     "effect_pct": round(eff, 1) if eff is not None else None,
                     "placebo_p": round(pval, 3) if pval is not None else None,
                     "n_donors": len(smap) - 1})
        print(f"  {target:10s} {date}: effect={eff:+.1f}%  placebo_p={pval:.3f}")

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "event_study.csv", index=False)
    sig = df[df["placebo_p"] <= 0.2] if len(df) else df
    lines = ["# Pilot A - causal event studies (synthetic control on chain TVL)\n",
             "Effect = causal % change in TVL vs a synthetic twin; placebo_p<=0.2 = unlikely to be noise.\n",
             df.to_markdown(index=False) if len(df) else "(no results)",
             f"\n{len(sig)}/{len(df)} events show an effect unlikely to be noise (placebo p<=0.2)." if len(df) else ""]
    (OUT / "REPORT.md").write_text("\n".join(lines))
    print(f"\n[ok] -> {OUT/'event_study.csv'}")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        main()
