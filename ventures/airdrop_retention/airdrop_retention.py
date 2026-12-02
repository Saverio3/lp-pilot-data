"""
Pilot B - Airdrop retention forecasting: can pre-airdrop wallet behaviour predict who
STAYS active vs who dumps-and-leaves (mercenaries)?

Honest unknown this tests: is there ANY pre-drop signal, or is retention driven by
post-drop price action (unknowable in advance)? If a model can't beat the base rate,
there's no product.

Approach (auto-discovers the distributor so we don't hardcode a guessed address):
 1. token = UNI (mainnet, famous clean airdrop, Sept 2020).
 2. Scan UNI Transfer logs just after launch; the address sending to the most unique
    recipients = the airdrop distributor. Recipients = its `to` set (sampled).
 3. Per recipient: features from activity BEFORE the drop (prior tx count, wallet age in
    blocks, contract diversity) via alchemy_getAssetTransfers.
 4. Label = any activity in [drop+60d, drop+150d] -> retained.
 5. Train RandomForest; compare to the base rate. No edge => no product.

Needs repo secret ALCHEMY_API_KEY (Ethereum mainnet enabled).
"""
import os, sys, json, time
import numpy as np, pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "results"; OUT.mkdir(exist_ok=True)
KEY = os.environ.get("ALCHEMY_API_KEY", "").strip()
URL = KEY if KEY.startswith("http") else f"https://eth-mainnet.g.alchemy.com/v2/{KEY}"

UNI = "0x1f9840a85d5aF5bf1D1762F925BDADdC4201F984"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
DROP_BLOCK = 10861674          # ~UNI launch (Sept 2020)
BPD = 6450                     # mainnet blocks/day, 2020 era
SCAN_BLOCKS = 40               # getLogs chunks to scan for recipients
CHUNK = 500
N_SAMPLE = 1200
log = []
def L(m): print(m, flush=True); log.append(str(m))
def flush(): (OUT / "log.txt").write_text("\n".join(log))

def rpc(method, params):
    import requests
    r = requests.post(URL, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
    j = r.json()
    if "error" in j: raise RuntimeError(j["error"])
    return j["result"]

def hexb(n): return hex(n)

def discover_recipients():
    """UNI erc20 transfers after launch via getAssetTransfers; distributor = top sender
    by unique recipients. Recipients = its `to` set."""
    from collections import defaultdict
    sender_recips = defaultdict(set)
    pageKey, pages = None, 0
    while pages < 8 and sum(len(v) for v in sender_recips.values()) < 4000:
        base = {"fromBlock": hexb(DROP_BLOCK), "toBlock": hexb(DROP_BLOCK + 300000),
                "contractAddresses": [UNI], "category": ["erc20"],
                "order": "asc", "maxCount": "0x3e8", "excludeZeroValue": False}
        if pageKey:
            base["pageKey"] = pageKey
        try:
            res = rpc("alchemy_getAssetTransfers", [base])
        except Exception as e:
            L(f"  getAssetTransfers page {pages} failed: {e}"); break
        for t in res.get("transfers", []):
            frm = (t.get("from") or "").lower(); to = (t.get("to") or "").lower()
            if frm and to:
                sender_recips[frm].add(to)
        L(f"  page {pages}: cumulative unique recipients {sum(len(v) for v in sender_recips.values())}")
        pageKey = res.get("pageKey"); pages += 1
        if not pageKey:
            break
    if not sender_recips:
        return None, []
    distributor = max(sender_recips, key=lambda k: len(sender_recips[k]))
    recips = list(sender_recips[distributor])
    L(f"distributor = {distributor} with {len(recips)} unique recipients")
    return distributor, recips

def transfers(addr, from_block, to_block, direction="from"):
    key = "fromAddress" if direction == "from" else "toAddress"
    params = [{"fromBlock": hexb(from_block), "toBlock": hexb(to_block), key: addr,
               "category": ["external", "erc20"], "maxCount": "0x3e8",
               "excludeZeroValue": False}]
    try:
        return rpc("alchemy_getAssetTransfers", params).get("transfers", [])
    except Exception:
        return []

def features_and_label(addr):
    # BEFORE the drop
    pre = transfers(addr, 0, DROP_BLOCK, "from")
    n_pre = len(pre)
    if n_pre == 0:
        first_blk = DROP_BLOCK
    else:
        blks = [int(t["blockNum"], 16) for t in pre if t.get("blockNum")]
        first_blk = min(blks) if blks else DROP_BLOCK
    age = max(DROP_BLOCK - first_blk, 0)
    contracts = len({t.get("rawContract", {}).get("address") for t in pre if t.get("rawContract")})
    # retention window
    post = transfers(addr, DROP_BLOCK + 60 * BPD, DROP_BLOCK + 150 * BPD, "from")
    retained = 1 if len(post) > 0 else 0
    return {"n_pre": n_pre, "age_blocks": age, "contracts": contracts,
            "pre_per_day": n_pre / max(age / BPD, 1), "retained": retained}

def main():
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.model_selection import cross_val_predict
    from sklearn.metrics import roc_auc_score
    if not KEY:
        L("FATAL: ALCHEMY_API_KEY missing"); flush(); return
    dist, recips = discover_recipients()
    if not recips:
        L("No recipients found - adjust DROP_BLOCK/token."); flush(); return
    import random; random.seed(0); random.shuffle(recips)
    recips = recips[:N_SAMPLE]
    L(f"sampling {len(recips)} recipients for features+labels")

    rows = []
    for i, a in enumerate(recips):
        try:
            rows.append(features_and_label(a))
        except Exception as e:
            pass
        if i % 100 == 0:
            L(f"  processed {i}/{len(recips)}")
        time.sleep(0.02)
    df = pd.DataFrame(rows).dropna()
    df.to_csv(OUT / "airdrop_features.csv", index=False)
    base = df["retained"].mean()
    L(f"\nusable wallets: {len(df)} | base retention rate: {base*100:.1f}%")
    if len(df) < 200 or df["retained"].nunique() < 2:
        L("too few/again single-class - inconclusive."); flush(); return

    X = df[["n_pre", "age_blocks", "contracts", "pre_per_day"]].to_numpy(float)
    y = df["retained"].to_numpy(int)
    rf = RandomForestClassifier(n_estimators=300, min_samples_leaf=10, random_state=0, n_jobs=-1)
    proba = cross_val_predict(rf, X, y, cv=5, method="predict_proba")[:, 1]
    auc = roc_auc_score(y, proba)
    # top-decile lift: of wallets the model scores highest, what % retained vs base?
    k = max(len(df) // 10, 10)
    top = np.argsort(proba)[-k:]
    top_ret = y[top].mean()
    L(f"\n=== RESULT ===")
    L(f"ROC-AUC (pre-drop features predicting 90d retention): {auc:.3f}  (0.5 = no signal)")
    L(f"Top-decile predicted retention: {top_ret*100:.1f}%  vs base {base*100:.1f}%  "
      f"(lift {top_ret/base:.2f}x)")
    verdict = ("SIGNAL - pre-drop behaviour predicts retention, forecasting product viable"
               if auc > 0.6 else "WEAK/NO signal - retention not predictable from pre-drop behaviour")
    L(f"VERDICT: {verdict}")
    (OUT / "REPORT.md").write_text(
        f"# Pilot B - airdrop retention (UNI)\n\n- wallets: {len(df)}\n- base retention: {base*100:.1f}%\n"
        f"- ROC-AUC: {auc:.3f}\n- top-decile retention: {top_ret*100:.1f}% (lift {top_ret/base:.2f}x)\n\n"
        f"**{verdict}**\n")
    flush()

if __name__ == "__main__":
    main()
