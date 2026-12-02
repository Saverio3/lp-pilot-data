"""
Pilot C - Prediction-market quant: is there an exploitable edge, or are markets efficient?

Core test = CALIBRATION. If a market trades at 0.70, does that event happen ~70% of the
time? Systematic deviation (e.g. longshots overpriced) = a real, tradeable edge.

Data: Polymarket CLOB API (no key):
  clob.polymarket.com/markets         (markets with token ids + winner flag + end date)
  clob.polymarket.com/prices-history  (historical price per token)
For each resolved binary market: YES-price ~24h before resolution = "prediction";
winner flag = actual outcome. Bucket predictions vs realised frequency.
"""
import json, time, sys
import numpy as np, pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "results"; OUT.mkdir(exist_ok=True)
CLOB_MARKETS = "https://clob.polymarket.com/markets"
CLOB_HIST = "https://clob.polymarket.com/prices-history"
MAX = int(sys.argv[1]) if len(sys.argv) > 1 else 2500
log = []
def L(m): print(m, flush=True); log.append(str(m))
def flush(): (OUT / "log.txt").write_text("\n".join(log))


def get_resolved():
    import requests
    out, cursor, pages = [], "", 0
    while pages < 60 and len(out) < MAX:
        try:
            params = {"next_cursor": cursor} if cursor else {}
            r = requests.get(CLOB_MARKETS, params=params, timeout=60); r.raise_for_status()
            j = r.json()
        except Exception as e:
            L(f"clob markets fetch failed: {e}"); break
        data = j.get("data", [])
        if pages == 0 and data:
            L("sample market keys: " + ", ".join(data[0].keys()))
            L("sample token keys: " + ", ".join(data[0].get("tokens", [{}])[0].keys()))
        out += [m for m in data if m.get("closed")]
        cursor = j.get("next_cursor", "")
        pages += 1
        if not data or not cursor or cursor == "LTE=":
            break
        time.sleep(0.15)
    return out[:MAX]


def price_before_end(token_id, end_ts):
    import requests
    try:
        r = requests.get(CLOB_HIST, params={"market": token_id, "startTs": end_ts - 7*86400,
                                             "endTs": end_ts, "fidelity": 60}, timeout=40)
        r.raise_for_status(); hist = r.json().get("history", [])
        if not hist:
            return None
        target = end_ts - 86400
        return float(min(hist, key=lambda p: abs(p["t"] - target))["p"])
    except Exception:
        return None


def main():
    mkts = get_resolved()
    L(f"fetched {len(mkts)} closed markets")
    rows = []
    for m in mkts:
        try:
            toks = m.get("tokens") or []
            if len(toks) != 2:
                continue
            # winner flag
            if any("winner" in t for t in toks):
                yes_won = 1 if toks[0].get("winner") else 0
            else:
                continue
            end = m.get("end_date_iso") or m.get("endDate")
            if not end:
                continue
            end_ts = int(pd.Timestamp(end).timestamp())
            p_yes = price_before_end(toks[0]["token_id"], end_ts)
            if p_yes is None or not (0 < p_yes < 1):
                continue
            rows.append({"q": (m.get("question") or m.get("description") or "")[:70],
                         "pred_yes": p_yes, "yes_won": yes_won})
        except Exception:
            continue
        time.sleep(0.02)

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "markets.csv", index=False)
    L(f"usable resolved markets with a pre-resolution price: {len(df)}")
    if len(df) < 50:
        L("too few usable markets; see sample keys above."); flush(); return

    df["bucket"] = (df["pred_yes"] * 10).clip(0, 9).astype(int)
    cal = df.groupby("bucket").agg(pred=("pred_yes", "mean"), actual=("yes_won", "mean"),
                                   n=("yes_won", "size")).reset_index()
    ls = df[df["pred_yes"] < 0.2]; fav = df[df["pred_yes"] > 0.8]
    ls_edge = (ls["yes_won"].mean() - ls["pred_yes"].mean()) * 100 if len(ls) else float("nan")
    fav_edge = (fav["yes_won"].mean() - fav["pred_yes"].mean()) * 100 if len(fav) else float("nan")
    ece = float((cal["n"] * (cal["actual"] - cal["pred"]).abs()).sum() / cal["n"].sum())
    L("\n=== CALIBRATION ===\n" + cal.to_string(index=False))
    L(f"\nECE: {ece*100:.1f} pp | longshot edge {ls_edge:+.1f}pp ({len(ls)}) | "
      f"favourite edge {fav_edge:+.1f}pp ({len(fav)})")
    verdict = ("EDGE likely (systematic miscalibration)"
               if (abs(ls_edge) > 5 or abs(fav_edge) > 5 or ece > 0.05) else
               "markets look efficient - terminal is commodity, no clear edge")
    L(f"VERDICT: {verdict}")
    (OUT / "REPORT.md").write_text(
        f"# Pilot C - prediction-market calibration (Polymarket)\n\n- markets: {len(df)}\n"
        f"- ECE: {ece*100:.1f} pp\n- longshot edge: {ls_edge:+.1f}pp | favourite edge: {fav_edge:+.1f}pp\n\n"
        f"**{verdict}**\n\n" + cal.to_markdown(index=False) + "\n")
    flush()


if __name__ == "__main__":
    main()
