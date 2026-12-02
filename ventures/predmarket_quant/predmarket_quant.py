"""
Pilot C - Prediction-market quant: is there an exploitable edge, or are markets efficient?

Core test = CALIBRATION. If a market trades at 0.70, does that event happen ~70% of the
time? Systematic deviation (e.g. longshots overpriced) = a real, tradeable edge and the
basis of a product. Perfect calibration = the market is efficient and you have only a
data terminal (commodity).

Data: Polymarket public APIs (no key):
  gamma-api.polymarket.com/markets?closed=true   (resolved markets, outcomes, token ids)
  clob.polymarket.com/prices-history             (historical price per token)

For each resolved binary market: take the YES-price ~24h before resolution as the
"prediction", and the actual outcome. Bucket predictions, compare to realised frequency.
"""
import json, time, sys
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "results"; OUT.mkdir(exist_ok=True)
GAMMA = "https://gamma-api.polymarket.com/markets"
CLOB = "https://clob.polymarket.com/prices-history"
MAX_MARKETS = int(sys.argv[1]) if len(sys.argv) > 1 else 1500
log = []
def L(m): print(m, flush=True); log.append(str(m))


def get_resolved_markets(limit):
    import requests
    out, offset = [], 0
    while len(out) < limit:
        try:
            r = requests.get(GAMMA, params={"closed": "true", "limit": 500, "offset": offset,
                                            "order": "endDate", "ascending": "false"}, timeout=60)
            r.raise_for_status(); batch = r.json()
        except Exception as e:
            L(f"gamma fetch failed at offset {offset}: {e}"); break
        if not batch:
            break
        out += batch; offset += len(batch)
        if len(batch) < 500:
            break
        time.sleep(0.2)
    return out[:limit]


def price_before_end(token_id, end_ts):
    """YES price ~24h before resolution."""
    import requests
    try:
        r = requests.get(CLOB, params={"market": token_id, "startTs": end_ts - 7*86400,
                                        "endTs": end_ts, "fidelity": 60}, timeout=40)
        r.raise_for_status(); hist = r.json().get("history", [])
        if not hist:
            return None
        target = end_ts - 86400
        best = min(hist, key=lambda p: abs(p["t"] - target))
        return float(best["p"])
    except Exception:
        return None


def main():
    mkts = get_resolved_markets(MAX_MARKETS)
    L(f"fetched {len(mkts)} resolved markets")
    if mkts:
        L("sample market keys: " + ", ".join(list(mkts[0].keys())[:25]))

    rows = []
    for m in mkts:
        try:
            outs = m.get("outcomes"); prices = m.get("outcomePrices")
            if isinstance(outs, str): outs = json.loads(outs)
            if isinstance(prices, str): prices = json.loads(prices)
            if not outs or len(outs) != 2 or not prices:
                continue
            final = [float(x) for x in prices]
            if max(final) < 0.98:        # not cleanly resolved
                continue
            yes_won = 1 if final[0] > 0.5 else 0
            tokens = m.get("clobTokenIds")
            if isinstance(tokens, str): tokens = json.loads(tokens)
            if not tokens:
                continue
            end = m.get("endDate") or m.get("endDateIso")
            end_ts = int(pd.Timestamp(end).timestamp())
            p_yes = price_before_end(tokens[0], end_ts)
            if p_yes is None or not (0 < p_yes < 1):
                continue
            rows.append({"question": (m.get("question") or "")[:80],
                         "pred_yes": p_yes, "yes_won": yes_won,
                         "volume": float(m.get("volume") or 0)})
        except Exception:
            continue
        time.sleep(0.02)

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "markets.csv", index=False)
    L(f"usable markets with a pre-resolution price: {len(df)}")
    if len(df) < 50:
        L("too few usable markets - likely an API shape change; see sample keys above.")
        _flush(); return

    # calibration buckets
    df["bucket"] = (df["pred_yes"] * 10).clip(0, 9).astype(int)
    cal = df.groupby("bucket").agg(pred=("pred_yes", "mean"), actual=("yes_won", "mean"),
                                   n=("yes_won", "size")).reset_index()
    cal["gap_pp"] = (cal["actual"] - cal["pred"]) * 100
    # favourite-longshot: do longshots (<0.2) and favourites (>0.8) deviate?
    longshots = df[df["pred_yes"] < 0.2]
    favs = df[df["pred_yes"] > 0.8]
    ls_edge = (longshots["yes_won"].mean() - longshots["pred_yes"].mean()) * 100 if len(longshots) else float("nan")
    fav_edge = (favs["yes_won"].mean() - favs["pred_yes"].mean()) * 100 if len(favs) else float("nan")
    ece = float((cal["n"] * (cal["actual"] - cal["pred"]).abs()).sum() / cal["n"].sum())

    L("\n=== CALIBRATION (pred prob vs realised win rate) ===")
    L(cal.to_string(index=False))
    L(f"\nExpected calibration error (ECE): {ece*100:.1f} pp")
    L(f"Longshots (<20%): realised - priced = {ls_edge:+.1f} pp over {len(longshots)} markets")
    L(f"Favourites (>80%): realised - priced = {fav_edge:+.1f} pp over {len(favs)} markets")
    verdict = ("EDGE likely (systematic miscalibration)" if abs(ls_edge) > 5 or abs(fav_edge) > 5 or ece > 0.05
               else "markets look well-calibrated (efficient) - terminal is commodity, no clear edge")
    L(f"\nVERDICT: {verdict}")

    (OUT / "REPORT.md").write_text(
        "# Pilot C - prediction-market calibration (Polymarket)\n\n"
        f"- usable resolved markets: {len(df)}\n- ECE: {ece*100:.1f} pp\n"
        f"- longshot edge: {ls_edge:+.1f} pp | favourite edge: {fav_edge:+.1f} pp\n\n"
        f"**{verdict}**\n\n## Calibration table\n\n" + cal.to_markdown(index=False) + "\n")
    _flush()


def _flush():
    (OUT / "log.txt").write_text("\n".join(log))


if __name__ == "__main__":
    main()
