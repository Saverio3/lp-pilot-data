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
    rows, ok, with_high, with_hv = [], 0, 0, 0
    for i, p in enumerate(paths):
        try:
            src = fetch(p)
            r = slither_one(p, src)
        except Exception as e:
            r = {"addr": Path(p).name, "status": f"err:{e}"}
        if r["status"] == "ok":
            ok += 1
            highs = [f for f in r["findings"] if f["impact"] == "High"]
            hv = [f for f in r["findings"] if f["high_value"]]
            if highs: with_high += 1
            if hv: with_hv += 1
            for f in r["findings"]:
                rows.append({"address": r["addr"], "name": r.get("name", ""),
                             "detector": f["detector"], "impact": f["impact"],
                             "confidence": f["confidence"]})
        if i % 10 == 0:
            L(f"  [{i}/{len(paths)}] compiled_ok={ok} with_high={with_high} high_value={with_hv}")
        time.sleep(0.05)

    with open(OUT / "findings.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["address", "name", "detector", "impact", "confidence"])
        w.writeheader(); w.writerows(rows)

    mins = (time.time() - t0) / 60
    rate_high = 100 * with_high / ok if ok else 0
    rate_hv = 100 * with_hv / ok if ok else 0
    L("\n==== BASE-RATE RESULT ====")
    L(f"sampled: {len(paths)} | compiled & analysed: {ok}")
    L(f"contracts with >=1 HIGH-severity finding: {with_high} ({rate_high:.0f}% of analysed)")
    L(f"contracts with a HIGH-VALUE class (reentrancy, arbitrary-send, suicidal, etc.): {with_hv} ({rate_hv:.0f}%)")
    L(f"time: {mins:.1f} min for {len(paths)} contracts  (~{mins*60/max(len(paths),1):.1f}s each)")
    # top detectors
    top = Counter(r["detector"] for r in rows).most_common(10)
    L("top detectors: " + ", ".join(f"{k}={v}" for k, v in top))
    verdict = ("STRONG signal - serious candidates are common; worth building" if rate_hv >= 10 else
               "MODERATE - some signal, needs triage to be useful" if rate_hv >= 3 else
               "WEAK - too rare at this quality to be a business as-is")
    L(f"VERDICT: {verdict}")
    (OUT / "REPORT.md").write_text(
        f"# Contract-scan base-rate pilot\n\n- analysed: {ok}/{len(paths)}\n"
        f"- with HIGH finding: {with_high} ({rate_high:.0f}%)\n"
        f"- with high-value class: {with_hv} ({rate_hv:.0f}%)\n"
        f"- speed: ~{mins*60/max(len(paths),1):.1f}s per contract\n\n**{verdict}**\n\n"
        f"Top detectors: " + ", ".join(f"{k} ({v})" for k, v in top) + "\n")
    flush()

if __name__ == "__main__":
    main()
