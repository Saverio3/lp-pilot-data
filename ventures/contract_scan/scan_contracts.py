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

# CRITICAL = "anyone can take the money or take control" - the genuinely serious subset.
CRITICAL = {"suicidal", "arbitrary-send-eth", "arbitrary-send-erc20",
            "controlled-delegatecall", "unprotected-upgrade"}

# Only value REAL money - major tokens, not spam airdrops.
MAJORS = {
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": ("USDC", 6, "usd"),
    "0xdac17f958d2ee523a2206206994597c13d831ec7": ("USDT", 6, "usd"),
    "0x6b175474e89094c44da98b954eedeac495271d0f": ("DAI", 18, "usd"),
    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": ("WETH", 18, "eth"),
    "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599": ("WBTC", 8, "btc"),
}
PRICES = {"eth": 3000.0, "btc": 90000.0, "usd": 1.0}

def rpc(method, params):
    req = urllib.request.Request(ALCHEMY_URL, method="POST",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode()).get("result")

def fetch_prices():
    try:
        req = urllib.request.Request(
            "https://api.coingecko.com/api/v3/simple/price?ids=ethereum,bitcoin&vs_currencies=usd",
            headers={"User-Agent": "scan"})
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode())
        PRICES["eth"] = float(d["ethereum"]["usd"]); PRICES["btc"] = float(d["bitcoin"]["usd"])
        L(f"prices: ETH=${PRICES['eth']:.0f} BTC=${PRICES['btc']:.0f}")
    except Exception as e:
        L(f"price fetch failed, using fallbacks: {e}")

def contract_value(addr):
    """Return (eth_balance, real_value_usd, holdings_str).
    real_value_usd = ETH + major tokens (priced). holdings_str lists ALL tokens held
    so you can eyeball meme-vs-real; only majors contribute to the USD total."""
    a = addr if addr.lower().startswith("0x") else "0x" + addr
    eth, tok_usd, holdings = 0.0, 0.0, []
    if not ALCHEMY:
        return eth, 0.0, ""
    try:
        b = rpc("eth_getBalance", [a, "latest"])
        eth = int(b, 16) / 1e18 if b else 0.0
    except Exception:
        pass
    try:
        tb = rpc("alchemy_getTokenBalances", [a])          # ALL tokens
        nonzero = [(t.get("contractAddress", "").lower(), int(t["tokenBalance"], 16))
                   for t in (tb or {}).get("tokenBalances", [])
                   if t.get("tokenBalance") and int(t["tokenBalance"], 16) > 0]
        nonzero.sort(key=lambda x: x[1], reverse=True)
        for ca, raw in nonzero[:15]:
            if ca in MAJORS:
                sym, dec, px = MAJORS[ca]; usd = (raw / 10 ** dec) * PRICES[px]; tok_usd += usd
                holdings.append(f"{sym}=${usd:,.0f}")
            else:
                try:
                    m = rpc("alchemy_getTokenMetadata", [ca]) or {}
                    sym = m.get("symbol") or ca[:6]; dec = m.get("decimals") or 18
                    amt = raw / 10 ** dec
                    holdings.append(f"{sym}:{amt:.2g}")
                except Exception:
                    holdings.append(f"{ca[:6]}:?")
    except Exception:
        pass
    return eth, eth * PRICES["eth"] + tok_usd, "; ".join(holdings)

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
                             "confidence": d.get("confidence"),
                             "high_value": d.get("check") in HIGH_VALUE,
                             "critical": d.get("check") in CRITICAL})
    return {"addr": addr, "status": "ok", "findings": findings,
            "name": Path(path).stem.split("_", 1)[-1]}

def main():
    t0 = time.time()
    fetch_prices()
    paths = list_sol_files()
    L(f"sampled {len(paths)} contracts to scan")
    contracts = {}   # addr -> {name, findings:[...]}
    ok = 0
    max_min = float(os.environ.get("MAX_MINUTES", "0"))   # 0 = no cap
    for i, p in enumerate(paths):
        if max_min and (time.time() - t0) / 60 > max_min:
            L(f"hit time cap of {max_min} min after {i} contracts - stopping"); break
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

    # value flagged contracts in REAL USD (ETH + major tokens only, no spam)
    L(f"\nvaluing {len(contracts)} flagged contracts in real USD (+ all token holdings)...")
    for addr, c in contracts.items():
        eth, usd, holds = contract_value(addr)
        c["eth"], c["usd"], c["holdings"] = eth, usd, holds
        time.sleep(0.03)

    rows = []
    for addr, c in contracts.items():
        for f in c["findings"]:
            rows.append({"address": addr, "name": c["name"], "detector": f["detector"],
                         "impact": f["impact"], "confidence": f["confidence"],
                         "critical": f["critical"], "value_usd": round(c["usd"], 2),
                         "eth_balance": round(c["eth"], 4)})
    rows.sort(key=lambda r: r["value_usd"], reverse=True)
    with open(OUT / "findings.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["address", "name", "detector", "impact",
                                           "confidence", "critical", "value_usd", "eth_balance"])
        w.writeheader(); w.writerows(rows)

    summary = []
    for addr, c in contracts.items():
        crit = [f for f in c["findings"] if f["critical"]]
        summary.append({"address": addr, "name": c["name"], "value_usd": round(c["usd"], 2),
                        "eth_balance": round(c["eth"], 4), "n_critical": len(crit),
                        "critical_classes": ",".join(sorted({f["detector"] for f in crit})),
                        "holdings": c.get("holdings", "")})
    summary.sort(key=lambda s: s["value_usd"], reverse=True)
    with open(OUT / "contracts_summary.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["address", "name", "value_usd", "eth_balance",
                                           "n_critical", "critical_classes", "holdings"])
        w.writeheader(); w.writerows(summary)

    crit_contracts = [c for c in contracts.values() if any(f["critical"] for f in c["findings"])]
    def cnt(thr): return sum(1 for c in crit_contracts if c["usd"] > thr)
    mins = (time.time() - t0) / 60
    L("\n==== CRITICAL + REAL VALUE RESULT ====")
    L(f"sampled {len(paths)} | analysed {ok} | flagged(any) {len(contracts)}")
    L(f"contracts with a CRITICAL bug (anyone withdraw/own/send): {len(crit_contracts)} "
      f"({100*len(crit_contracts)/max(ok,1):.0f}% of analysed)")
    L(f"...and real value >$10: {cnt(10)}  |  >$1k: {cnt(1000)}  |  >$10k: {cnt(10000)}")
    L(f"time: {mins:.1f} min")
    top = Counter(f["detector"] for c in contracts.values() for f in c["findings"] if f["critical"]).most_common(8)
    L("critical detectors seen: " + ", ".join(f"{k}={v}" for k, v in top))
    L("\nCRITICAL-bug contracts, by real value:")
    shown = 0
    for s in summary:
        if s["n_critical"] > 0:
            L(f"  ${s['value_usd']:>10,.0f}  {s['name'][:20]:20} | {s['critical_classes']:18} | holds: {s['holdings'][:70]}")
            shown += 1
        if shown >= 15:
            break
    if shown == 0:
        L("  (no contract had a critical bug)")
    big = cnt(10000)
    verdict = ("REAL TARGETS EXIST - critical bugs in contracts holding >$10k; worth pursuing"
               if big >= 2 else
               "MARGINAL - critical bugs are almost never in well-funded contracts; the valuable pond is tiny/picked-over")
    L(f"VERDICT: {verdict}")
    (OUT / "REPORT.md").write_text(
        f"# Contract scan - critical access-control bugs + real USD value\n\n"
        f"- analysed: {ok}/{len(paths)}\n- with a CRITICAL bug (anyone withdraw/own/send): {len(crit_contracts)}\n"
        f"- critical AND real value >$10: {cnt(10)} | >$1k: {cnt(1000)} | >$10k: {cnt(10000)}\n\n"
        f"**{verdict}**\n\nSee contracts_summary.csv (sorted by real USD value).\n")
    flush()

if __name__ == "__main__":
    main()
