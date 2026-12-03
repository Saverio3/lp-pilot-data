"""
Pilot: base-rate test for the vulnerability-disclosure idea.
Question it answers: if we scan real verified smart contracts, how OFTEN do we find a
serious issue, and how fast? ("scan 6 months to find 1" = no business.)

Safe + legitimate: static analysis (Slither) on PUBLIC, already-verified contract source
pulled from the open Smart Contract Sanctuary archive on GitHub. We record only
address + name + detector class + severity + confidence. NO exploit detail is stored.

Runs on GitHub Actions (needs solc downloads + network). No API key required.
"""
import os, re, json, time, random, subprocess, csv
import urllib.request, urllib.parse
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "results"; OUT.mkdir(exist_ok=True)
WORK = ROOT / "_contracts"; WORK.mkdir(exist_ok=True)
REPO = "tintinweb/smart-contract-sanctuary-ethereum"
API = f"https://api.github.com/repos/{REPO}/contents"
RAW = f"https://raw.githubusercontent.com/{REPO}/master"
N_TARGET = int(os.environ.get("N_CONTRACTS", "120"))
# serious detectors worth a human's time
HIGH_VALUE = {"reentrancy-eth", "reentrancy-no-eth", "arbitrary-send-eth",
              "arbitrary-send-erc20", "suicidal", "unprotected-upgrade",
              "controlled-delegatecall", "tx-origin", "unchecked-transfer",
              "weak-prng", "incorrect-equality"}
log = []
def L(m): print(m, flush=True); log.append(str(m))
def flush(): (OUT / "log.txt").write_text("\n".join(log))

ALCHEMY = os.environ.get("ALCHEMY_API_KEY", "").strip()
ALCHEMY_URL = ALCHEMY if ALCHEMY.startswith("http") else f"https://eth-mainnet.g.alchemy.com/v2/{ALCHEMY}"
def rpc(method, params):
    req = urllib.request.Request(ALCHEMY_URL, method="POST",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode()).get("result")

def contract_value(addr):
    """Return (eth_balance, nonzero_token_count) for a contract. Best-effort."""
    a = addr if addr.lower().startswith("0x") else "0x" + addr
    eth, tokens = 0.0, 0
    if not ALCHEMY:
        return eth, tokens
    try:
        b = rpc("eth_getBalance", [a, "latest"])
        eth = int(b, 16) / 1e18 if b else 0.0
    except Exception:
        pass
    try:
        tb = rpc("alchemy_getTokenBalances", [a])
        tokens = sum(1 for t in (tb or {}).get("tokenBalances", [])
                     if t.get("tokenBalance") and int(t["tokenBalance"], 16) > 0)
    except Exception:
        pass
    return eth, tokens

def gh(url):
    req = urllib.request.Request(url, headers={"User-Agent": "scan", "Accept": "application/vnd.github+json"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok: req.add_header("Authorization", f"Bearer {tok}")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())

def list_sol_files():
    """Collect a sample of .sol file paths from a few mainnet subdirectories."""
    paths = []
    try:
        subdirs = [d["name"] for d in gh(f"{API}/contracts/mainnet") if d["type"] == "dir"]
    except Exception as e:
        L(f"could not list mainnet dir: {e}"); return paths
    random.shuffle(subdirs)
    for sd in subdirs:
        if len(paths) >= N_TARGET * 2:
            break
        try:
            files = gh(f"{API}/contracts/mainnet/{sd}")
            sols = [f["path"] for f in files if f["name"].endswith(".sol")]
            paths += sols
            L(f"  dir {sd}: {len(sols)} contracts (running total {len(paths)})")
        except Exception as e:
            L(f"  dir {sd} failed: {e}")
        time.sleep(0.3)
    random.shuffle(paths)
    return paths[:N_TARGET]

def fetch(path):
    url = f"{RAW}/{urllib.parse.quote(path)}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "scan"}), timeout=60) as r:
        return r.read().decode("utf-8", "replace")

def pick_solc(src):
    m = re.search(r"pragma solidity\s+([^;]+);", src)
    if not m: return None
    v = re.search(r"(\d+)\.(\d+)\.(\d+)", m.group(1))
    if not v:
        mnr = re.search(r"0\.(\d+)", m.group(1))
        return {"4":"0.4.26","5":"0.5.17","6":"0.6.12","7":"0.7.6","8":"0.8.26"}.get(mnr.group(1)) if mnr else None
    return f"{v.group(1)}.{v.group(2)}.{v.group(3)}"

installed = set()
def ensure_solc(ver):
    if ver in installed: return True
    try:
        subprocess.run(["solc-select", "install", ver], capture_output=True, timeout=180)
        installed.add(ver); return True
    except Exception:
        return False

def slither_one(path, src):
    addr = Path(path).name.split("_")[0]
    ver = pick_solc(src)
    if not ver or not ensure_solc(ver):
        return {"addr": addr, "status": "no-solc"}
    f = WORK / "c.sol"; f.write_text(src)
    outj = WORK / "o.json"
    env = dict(os.environ, SOLC_VERSION=ver)
    try:
        subprocess.run(["slither", str(f), "--json", str(outj)],
                       capture_output=True, timeout=180, env=env)
    except Exception:
        return {"addr": addr, "status": "slither-error"}
    if not outj.exists():
        return {"addr": addr, "status": "compile-fail"}
    try:
        data = json.loads(outj.read_text())
    except Exception:
        return {"addr": addr, "status": "compile-fail"}
    outj.unlink(missing_ok=True)
    if not data.get("success"):
        return {"addr": addr, "status": "compile-fail"}
    findings = []
    for d in data.get("results", {}).get("detectors", []):
        if d.get("impact") in ("High", "Medium"):
            findings.append({"detector": d.get("check"), "impact": d.get("impact"),
                             "confidence": d.get("confidence"), "high_value": d.get("check") in HIGH_VALUE})
    return {"addr": addr, "status": "ok", "findings": findings,
            "name": Path(path).stem.split("_", 1)[-1]}

def main():
    t0 = time.time()
    paths = list_sol_files()
    L(f"sampled {len(paths)} contracts to scan")
    contracts = {}   # addr -> {name, findings:[...]}
    ok = 0
    for i, p in enumerate(paths):
        try:
            src = fetch(p)
            r = slither_one(p, src)
        except Exception as e:
            r = {"addr": Path(p).name, "status": f"err:{e}"}
        if r["status"] == "ok":
            ok += 1
            if r["findings"]:
                contracts[r["addr"]] = {"name": r.get("name", ""), "findings": r["findings"]}
        if i % 10 == 0:
            L(f"  [{i}/{len(paths)}] compiled_ok={ok} flagged={len(contracts)}")
        time.sleep(0.05)

    # enrich flagged contracts with on-chain value
    L(f"\nfetching on-chain value for {len(contracts)} flagged contracts...")
    for addr, c in contracts.items():
        eth, toks = contract_value(addr)
        c["eth"] = eth; c["tokens"] = toks
        time.sleep(0.03)

    # write per-finding rows (with value) and a per-contract summary sorted by value
    rows = []
    for addr, c in contracts.items():
        for f in c["findings"]:
            rows.append({"address": addr, "name": c["name"], "detector": f["detector"],
                         "impact": f["impact"], "confidence": f["confidence"],
                         "eth_balance": round(c["eth"], 4), "token_count": c["tokens"]})
    rows.sort(key=lambda r: r["eth_balance"], reverse=True)
    with open(OUT / "findings.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["address", "name", "detector", "impact",
                                           "confidence", "eth_balance", "token_count"])
        w.writeheader(); w.writerows(rows)

    summary = []
    for addr, c in contracts.items():
        highs = [f for f in c["findings"] if f["impact"] == "High"]
        hv = [f for f in c["findings"] if f["high_value"]]
        summary.append({"address": addr, "name": c["name"], "eth_balance": round(c["eth"], 4),
                        "token_count": c["tokens"], "n_high": len(highs), "n_high_value": len(hv),
                        "classes": ",".join(sorted({f["detector"] for f in hv}))})
    summary.sort(key=lambda s: (s["eth_balance"], s["token_count"]), reverse=True)
    with open(OUT / "contracts_summary.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["address", "name", "eth_balance", "token_count",
                                           "n_high", "n_high_value", "classes"])
        w.writeheader(); w.writerows(summary)

    # money-relevant base rate
    flagged = len(contracts)
    hv_contracts = [c for c in contracts.values() if any(f["high_value"] for f in c["findings"])]
    has_value = [c for c in hv_contracts if c["eth"] > 0.01 or c["tokens"] > 0]
    mins = (time.time() - t0) / 60
    L("\n==== BASE-RATE RESULT ====")
    L(f"sampled {len(paths)} | compiled & analysed {ok} | flagged {flagged}")
    L(f"high-value-class contracts: {len(hv_contracts)} ({100*len(hv_contracts)/ok:.0f}% of analysed)")
    L(f"...of those that ACTUALLY HOLD VALUE (>0.01 ETH or tokens): {len(has_value)} "
      f"({100*len(has_value)/max(len(hv_contracts),1):.0f}% of high-value-class)")
    L(f"MONEY-RELEVANT HIT RATE: {len(has_value)}/{ok} analysed = "
      f"{100*len(has_value)/max(ok,1):.1f}% of contracts had a serious issue AND held value")
    L(f"time: {mins:.1f} min")
    top = Counter(r["detector"] for r in rows).most_common(8)
    L("top detectors: " + ", ".join(f"{k}={v}" for k, v in top))
    L("\ntop flagged contracts BY VALUE:")
    for s in summary[:12]:
        if s["eth_balance"] > 0 or s["token_count"] > 0:
            L(f"  {s['address'][:12]} {s['name'][:20]:20} {s['eth_balance']} ETH, "
              f"{s['token_count']} tokens | {s['classes']}")

    money_rate = 100 * len(has_value) / max(ok, 1)
    verdict = ("WORTH BUILDING - serious bugs in contracts that hold money are common enough"
               if money_rate >= 5 else
               "THIN - serious bugs exist but rarely in contracts anyone funds; triage/targeting is everything"
               if money_rate >= 1 else
               "TOO RARE - at this corpus, almost nothing serious AND funded; need better targeting")
    L(f"VERDICT: {verdict}")
    (OUT / "REPORT.md").write_text(
        f"# Contract-scan base-rate pilot (value-filtered)\n\n"
        f"- analysed: {ok}/{len(paths)}\n- flagged (any finding): {flagged}\n"
        f"- high-value-class: {len(hv_contracts)}\n"
        f"- high-value-class AND holds value (>0.01 ETH or tokens): **{len(has_value)}**\n"
        f"- money-relevant hit rate: **{money_rate:.1f}%** of analysed contracts\n\n"
        f"**{verdict}**\n\nSee contracts_summary.csv (sorted by value).\n")
    flush()

if __name__ == "__main__":
    main()
