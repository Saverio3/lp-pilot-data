"""
Pilot v5: the DEFINITIVE base-rate test for the vulnerability-disclosure idea.

Question: if we scan real verified contracts uninvited, how often is there a bug a
customer would actually pay to be warned about -- i.e. "an ARBITRARY, UNPRIVILEGED
caller can steal funds or seize control" -- AND does the contract hold real money?

v5 fixes the false-positive problem v1-v4 had: it no longer calls a finding "critical"
just because Slither lit up. It TRIAGES each critical finding by access control:

  - privileged : the vulnerable function is owner/admin/role-gated  -> NOT sellable
                 (this is the PudgyPhenguins case: onlyTeamOrOwner withdraw to a
                  fixed address; Slither's arbitrary-send flag there is a FALSE POSITIVE)
  - open       : no access control -> anyone can call it            -> the sellable set
  - drain-to-caller : an OPEN send whose destination is msg.sender / a caller-supplied
                      param -> the strongest "anyone drains to themselves" subset

Safe + legitimate: static analysis on PUBLIC, already-verified source from the open
Smart Contract Sanctuary archive. We store only address + name + detector class +
triage label + value. NO exploit detail. Runs on GitHub Actions (needs solc + network).
"""
import os, re, json, time, random, subprocess, csv
import urllib.request, urllib.parse
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHAIN = os.environ.get("CHAIN", "ethereum").lower()

# per-chain config: corpus repo, Alchemy host, native CoinGecko id, and the major
# value-bearing tokens (stables + wrapped majors) used to price "real USD".
CHAINS = {
    "ethereum": {
        "repo": "tintinweb/smart-contract-sanctuary-ethereum", "host": "eth-mainnet",
        "native": "ethereum", "native_key": "eth",
        "canary": "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",  # WETH, holds millions of ETH
        "majors": {
            "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": ("USDC", 6, "usd"),
            "0xdac17f958d2ee523a2206206994597c13d831ec7": ("USDT", 6, "usd"),
            "0x6b175474e89094c44da98b954eedeac495271d0f": ("DAI", 18, "usd"),
            "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": ("WETH", 18, "eth"),
            "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599": ("WBTC", 8, "btc"),
        }},
    "bsc": {
        "repo": "tintinweb/smart-contract-sanctuary-bsc", "host": "bnb-mainnet",
        "native": "binancecoin", "native_key": "bnb",
        "canary": "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c",  # WBNB, holds millions of BNB
        "majors": {
            "0x55d398326f99059ff775485246999027b3197955": ("USDT", 18, "usd"),
            "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d": ("USDC", 18, "usd"),
            "0xe9e7cea3dedca5984780bafc599bd69add087d56": ("BUSD", 18, "usd"),
            "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c": ("WBNB", 18, "bnb"),
            "0x2170ed0880ac9a755fd29b2688956bd959f933f8": ("ETH", 18, "eth"),
        }},
    "polygon": {
        "repo": "tintinweb/smart-contract-sanctuary-polygon", "host": "polygon-mainnet",
        "native": "matic-network", "native_key": "matic",
        "canary": "0x0d500b1d8e8ef31e21c99d1db9a6444d3adf1270",  # WMATIC
        "majors": {
            "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359": ("USDC", 6, "usd"),
            "0x2791bca1f2de4661ed88a30c99a7a9449aa84174": ("USDC.e", 6, "usd"),
            "0xc2132d05d31c914a87c6611c10748aeb04b58e8f": ("USDT", 6, "usd"),
            "0x7ceb23fd6bc0add59e62ac25578270cff1b9f619": ("WETH", 18, "eth"),
            "0x0d500b1d8e8ef31e21c99d1db9a6444d3adf1270": ("WMATIC", 18, "matic"),
        }},
    "base": {
        "repo": "tintinweb/smart-contract-sanctuary-base", "host": "base-mainnet",
        "native": "ethereum", "native_key": "eth",
        "canary": "0x4200000000000000000000000000000000000006",  # WETH on Base
        "majors": {
            "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": ("USDC", 6, "usd"),
            "0x4200000000000000000000000000000000000006": ("WETH", 18, "eth"),
        }},
}
CFG = CHAINS.get(CHAIN, CHAINS["ethereum"])
REPO = CFG["repo"]
API = f"https://api.github.com/repos/{REPO}/contents"
RAW = f"https://raw.githubusercontent.com/{REPO}/master"
N_TARGET = int(os.environ.get("N_CONTRACTS", "120"))

# chain-scoped output so runs don't clobber each other (ethereum baseline stays at results/)
OUT = (ROOT / "results") if CHAIN == "ethereum" else (ROOT / "results" / CHAIN)
OUT.mkdir(parents=True, exist_ok=True)
WORK = ROOT / "_contracts"; WORK.mkdir(exist_ok=True)

# Detectors kept as "findings" (High/Medium). The CRITICAL subset is "anyone can take
# the money or take control" IF unprotected -- that's what triage decides.
HIGH_VALUE = {"reentrancy-eth", "reentrancy-no-eth", "arbitrary-send-eth",
              "arbitrary-send-erc20", "suicidal", "unprotected-upgrade",
              "controlled-delegatecall", "tx-origin", "unchecked-transfer",
              "weak-prng", "incorrect-equality"}
CRITICAL = {"suicidal", "arbitrary-send-eth", "arbitrary-send-erc20",
            "controlled-delegatecall", "unprotected-upgrade"}
# arbitrary-send detectors where we additionally check the destination
SEND = {"arbitrary-send-eth", "arbitrary-send-erc20"}

log = []
def L(m): print(m, flush=True); log.append(str(m))
def flush(): (OUT / "log.txt").write_text("\n".join(log))

ALCHEMY = os.environ.get("ALCHEMY_API_KEY", "").strip()
# the secret may be a bare key or a full eth-mainnet URL; extract the key and rebuild
# the host for the chain we're scanning.
_key = ALCHEMY.rstrip("/").split("/")[-1] if ALCHEMY.startswith("http") else ALCHEMY
ALCHEMY_URL = f"https://{CFG['host']}.g.alchemy.com/v2/{_key}" if _key else ""

MAJORS = CFG["majors"]
NATIVE_KEY = CFG["native_key"]
NATIVE_SYMBOL = {"eth": "ETH", "bnb": "BNB", "matic": "MATIC"}.get(NATIVE_KEY, NATIVE_KEY.upper())
NETWORK = CFG["host"]  # also the Alchemy Prices API network string
EXPLORER = {"ethereum": "https://etherscan.io/address/", "bsc": "https://bscscan.com/address/",
            "polygon": "https://polygonscan.com/address/", "base": "https://basescan.org/address/"}
def explorer(addr):
    a = addr if addr.lower().startswith("0x") else "0x" + addr
    return EXPLORER.get(CHAIN, "https://etherscan.io/address/") + a
PRICES = {"eth": 3000.0, "btc": 90000.0, "usd": 1.0, "bnb": 600.0, "matic": 0.5}

# ---------- RPC / value ----------
def rpc(method, params):
    req = urllib.request.Request(ALCHEMY_URL, method="POST",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode()).get("result")

def fetch_prices():
    ids = {"ethereum": "eth", "bitcoin": "btc", "binancecoin": "bnb", "matic-network": "matic"}
    try:
        req = urllib.request.Request(
            "https://api.coingecko.com/api/v3/simple/price?ids=" + ",".join(ids) + "&vs_currencies=usd",
            headers={"User-Agent": "scan"})
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode())
        for cg, key in ids.items():
            if cg in d and "usd" in d[cg]:
                PRICES[key] = float(d[cg]["usd"])
        L(f"prices: ETH=${PRICES['eth']:.0f} BNB=${PRICES['bnb']:.0f} MATIC=${PRICES['matic']:.2f} BTC=${PRICES['btc']:.0f}")
    except Exception as e:
        L(f"price fetch failed, using fallbacks: {e}")

def contract_value(addr):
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
        tb = rpc("alchemy_getTokenBalances", [a])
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
    return eth, eth * PRICES[NATIVE_KEY] + tok_usd, "; ".join(holdings)

def price_tokens(addrs):
    """USD price per token via Alchemy Prices API (by-address). {addr_lower: usd_price}.
    Prices ANY token with market data -- incl. meme tokens with real DEX liquidity.
    Tokens with no price (illiquid/worthless) are simply absent from the result."""
    out = {}
    if not _key or not addrs:
        return out
    url = f"https://api.g.alchemy.com/prices/v1/{_key}/tokens/by-address"
    uniq = list({a.lower() for a in addrs})
    for i in range(0, len(uniq), 25):
        body = {"addresses": [{"network": NETWORK, "address": a} for a in uniq[i:i + 25]]}
        try:
            req = urllib.request.Request(url, method="POST", data=json.dumps(body).encode(),
                                         headers={"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=40) as r:
                d = json.loads(r.read().decode())
            for item in d.get("data", []):
                a = (item.get("address") or "").lower()
                for p in (item.get("prices") or []):
                    if p.get("currency") == "usd":
                        try: out[a] = float(p.get("value")); break
                        except Exception: pass
        except Exception as e:
            L(f"  price_tokens batch failed: {e}")
        time.sleep(0.15)
    return out

def contract_value_full(addr):
    """Rich valuation: price EVERY held token (not just majors) via Alchemy Prices API.
    Returns native amount/usd, non-native (token) usd, total usd, and a per-token breakdown.
    This is the fix for 'the value is in meme tokens we were ignoring'."""
    a = addr if addr.lower().startswith("0x") else "0x" + addr
    res = {"native_amt": 0.0, "native_usd": 0.0, "nonnative_usd": 0.0, "total_usd": 0.0,
           "n_tokens": 0, "n_priced": 0, "breakdown": ""}
    if not _key:
        return res
    try:
        b = rpc("eth_getBalance", [a, "latest"]); res["native_amt"] = int(b, 16) / 1e18 if b else 0.0
    except Exception:
        pass
    res["native_usd"] = res["native_amt"] * PRICES[NATIVE_KEY]
    toks = []  # (addr, sym, amt)
    try:
        tb = rpc("alchemy_getTokenBalances", [a])
        nonzero = [(t.get("contractAddress", "").lower(), int(t["tokenBalance"], 16))
                   for t in (tb or {}).get("tokenBalances", [])
                   if t.get("tokenBalance") and int(t["tokenBalance"], 16) > 0]
        nonzero.sort(key=lambda x: x[1], reverse=True)
        for ca, raw in nonzero[:40]:
            dec, sym = 18, ca[:6]
            if ca in MAJORS:
                sym, dec, _ = MAJORS[ca]
            else:
                try:
                    m = rpc("alchemy_getTokenMetadata", [ca]) or {}
                    sym = m.get("symbol") or ca[:6]
                    dec = m.get("decimals") if m.get("decimals") is not None else 18
                except Exception:
                    pass
            toks.append((ca, sym, raw / 10 ** int(dec or 18)))
    except Exception:
        pass
    res["n_tokens"] = len(toks)
    prices = price_tokens([t[0] for t in toks])
    parts = []
    for ca, sym, amt in toks:
        px = prices.get(ca)
        if px is None and ca in MAJORS:
            _, _, pk = MAJORS[ca]; px = PRICES[pk]
        if px is not None:
            usd = amt * px; res["nonnative_usd"] += usd; res["n_priced"] += 1
            parts.append(f"{sym}=${usd:,.2f}")
        else:
            parts.append(f"{sym}:{amt:.3g}(unpriced)")
    res["total_usd"] = res["native_usd"] + res["nonnative_usd"]
    res["breakdown"] = "; ".join(parts[:25])
    return res

# ---------- corpus ----------
def gh(url):
    req = urllib.request.Request(url, headers={"User-Agent": "scan", "Accept": "application/vnd.github+json"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok: req.add_header("Authorization", f"Bearer {tok}")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())

def list_sol_files():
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

# ---------- triage (the v5 core) ----------
# Access-control signals that mean "not just anyone can call this".
AC_KEYWORDS = re.compile(
    r"\b(only[A-Za-z]+|is[A-Z][A-Za-z]*|requiresauth|authorized|restricted|onlyrole|"
    r"hasrole|_checkrole|_checkowner|ownable|governance|onlygov|onlyadmin|onlyowner|"
    r"onlyoperator|onlyminter|onlymanager|onlyteam)\b", re.I)

def _func_header_and_body(src, func_name):
    """Return (header_text, body_text) for the first definition of func_name, or (None, None).
    header = everything between the param list and the opening brace (holds modifiers/visibility)."""
    m = re.search(r"function\s+" + re.escape(func_name) + r"\s*\(", src)
    if not m:
        return None, None
    i = m.end()  # just after '('
    # walk to end of param list (balance parens)
    depth = 1
    while i < len(src) and depth:
        if src[i] == "(": depth += 1
        elif src[i] == ")": depth -= 1
        i += 1
    header_start = i
    brace = src.find("{", i)
    semi = src.find(";", i)
    if brace == -1 or (semi != -1 and semi < brace):
        return (src[header_start:semi] if semi != -1 else None), None  # declaration only
    header = src[header_start:brace]
    # walk body braces
    j = brace + 1; depth = 1
    while j < len(src) and depth:
        if src[j] == "{": depth += 1
        elif src[j] == "}": depth -= 1
        j += 1
    return header, src[brace + 1:j - 1]

def access_controlled(src, func_name):
    """True = owner/admin/role gated; False = open to anyone; None = unknown."""
    if not func_name:
        return None
    header, body = _func_header_and_body(src, func_name)
    if header is None and body is None:
        return None
    # 1) modifier / keyword in the function header (e.g. 'public onlyTeamOrOwner')
    if header and AC_KEYWORDS.search(header):
        return True
    # 2) inline guard in the body: require/if on msg.sender vs an owner/admin/role
    if body:
        if re.search(r"(require|if)\s*\(.{0,120}msg\.sender.{0,120}(owner|admin|role|governance|team|_msgSender)",
                     body, re.I | re.S):
            return True
        if re.search(r"(require|if)\s*\(.{0,120}(owner|admin|role|governance|team).{0,120}msg\.sender",
                     body, re.I | re.S):
            return True
        if re.search(r"_checkOwner\s*\(|_checkRole\s*\(|_onlyOwner\s*\(", body):
            return True
    # 3) internal/private can't be called by "anyone" directly; reachability needs the
    #    call graph we don't have from text -> defer to manual review (unclear), don't
    #    count as open.
    if header and re.search(r"\b(internal|private)\b", header):
        return None
    if header is not None or body is not None:
        return False
    return None

def drains_to_caller(src, func_name):
    """For an OPEN arbitrary-send: does value go to msg.sender or a caller-supplied param?"""
    header, body = _func_header_and_body(src, func_name)
    if not body:
        return False
    # param names from the signature
    params = []
    m2 = re.search(r"function\s+" + re.escape(func_name) + r"\s*\(", src)
    if m2:
        i = m2.end(); depth = 1; start = i
        while i < len(src) and depth:
            if src[i] == "(": depth += 1
            elif src[i] == ")": depth -= 1
            i += 1
        plist = src[start:i - 1]
        for part in plist.split(","):
            toks = part.strip().split()
            if len(toks) >= 2:
                params.append(toks[-1].lstrip("_").strip())
    targets = [r"msg\.sender"] + [re.escape(p) for p in params if p]
    for t in targets:
        tok = r"(?<![A-Za-z0-9_])" + t
        # (a) recipient is the call object:  payable(msg.sender).transfer(..) | to.call{..}(..) | to.send(..)
        if re.search(r"(payable\s*\(\s*)?" + tok + r"\s*\)?\s*\.\s*(transfer|send|call)", body, re.I):
            return True
        # (b) recipient passed as an argument:  token.transfer(msg.sender, amt) | .call{..}(.. to ..)
        if re.search(r"\.\s*(transfer|send|call)\b[^;]{0,140}" + tok, body, re.I):
            return True
        # (c) selfdestruct(msg.sender)
        if re.search(r"selfdestruct\s*\(\s*(payable\s*\(\s*)?" + tok, body, re.I):
            return True
    return False

def slither_one(path, src):
    addr = Path(path).name.split("_")[0]
    ver = pick_solc(src)
    if not ver or not ensure_solc(ver):
        return {"addr": addr, "status": "no-solc"}
    f = WORK / "c.sol"; f.write_text(src)
    outj = WORK / "o.json"
    outj.unlink(missing_ok=True)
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
        if d.get("impact") not in ("High", "Medium"):
            continue
        check = d.get("check")
        # pull the function this finding is about
        fname = None
        for el in d.get("elements", []):
            if el.get("type") == "function":
                fname = el.get("name"); break
        is_crit = check in CRITICAL
        triage = ""
        if is_crit:
            ac = access_controlled(src, fname) if fname else None
            if ac is True:
                triage = "privileged"          # owner/admin only -> false positive for theft
            elif ac is False:
                triage = "open"                # anyone can call -> sellable
                if check in SEND and fname and drains_to_caller(src, fname):
                    triage = "drain-to-caller"  # strongest: anyone drains to themselves
            else:
                triage = "unclear"             # couldn't resolve the function
        findings.append({"detector": check, "impact": d.get("impact"),
                         "confidence": d.get("confidence"), "func": fname or "",
                         "high_value": check in HIGH_VALUE, "critical": is_crit,
                         "triage": triage})
    return {"addr": addr, "status": "ok", "findings": findings,
            "name": Path(path).stem.split("_", 1)[-1]}

# ---------- main ----------
def main():
    t0 = time.time()
    L(f"=== contract scan v5 | chain={CHAIN} | repo={REPO} ===")
    fetch_prices()
    # canary: value a known-funded wrapped-native contract. If it reads $0, the RPC/key
    # doesn't cover this chain -> every value is bogus, so DON'T trust a $0 "empty" result.
    rpc_ok = True
    can = CFG.get("canary")
    if can and ALCHEMY_URL:
        _, cval, _ = contract_value(can)
        rpc_ok = cval > 1000
        L(f"canary {can[:10]} value=${cval:,.0f} -> RPC value pipeline {'OK' if rpc_ok else 'BROKEN (key may not cover '+CHAIN+')'}")
    elif not ALCHEMY_URL:
        rpc_ok = False; L("no ALCHEMY key -> values unavailable")
    paths = list_sol_files()
    L(f"sampled {len(paths)} contracts to scan")
    contracts = {}
    ok = 0
    max_min = float(os.environ.get("MAX_MINUTES", "0"))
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

    # classify each contract by its STRONGEST triage label
    def best_label(c):
        labels = {f["triage"] for f in c["findings"] if f["critical"]}
        for lab in ("drain-to-caller", "open", "unclear", "privileged"):
            if lab in labels:
                return lab
        return ""
    for addr, c in contracts.items():
        c["label"] = best_label(c)

    # ---- v6 DRASTIC FINAL CHECK: drain-to-caller ONLY, price EVERY token (not just majors) ----
    MIN_VALUE = float(os.environ.get("MIN_VALUE", "0.5"))
    raw_crit = [c for c in contracts.values() if any(f["critical"] for f in c["findings"])]
    priv = sum(1 for c in contracts.values() if c["label"] == "privileged")
    unclear = sum(1 for c in contracts.values() if c["label"] == "unclear")
    openc = sum(1 for c in contracts.values() if c["label"] == "open")
    drain_addrs = [a for a, c in contracts.items() if c["label"] == "drain-to-caller"]

    L(f"\nanalysed {ok} | drain-to-caller found: {len(drain_addrs)}")
    L(f"pricing EVERY token held by the {len(drain_addrs)} drain-to-caller contracts (meme tokens incl.)...")
    drain_rows = []
    for n, addr in enumerate(drain_addrs):
        c = contracts[addr]
        dfs = [f for f in c["findings"] if f["triage"] == "drain-to-caller"]
        v = contract_value_full(addr)
        drain_rows.append({
            "chain": CHAIN, "address": addr, "name": c["name"],
            "detectors": ",".join(sorted({f["detector"] for f in dfs})),
            "funcs": ",".join(sorted({f["func"] for f in dfs if f["func"]})),
            "native_symbol": NATIVE_SYMBOL, "native_amount": round(v["native_amt"], 6),
            "native_usd": round(v["native_usd"], 2), "nonnative_usd": round(v["nonnative_usd"], 2),
            "total_usd": round(v["total_usd"], 2), "n_tokens": v["n_tokens"], "n_priced": v["n_priced"],
            "token_breakdown": v["breakdown"], "explorer_url": explorer(addr)})
        if n % 10 == 0:
            L(f"  priced [{n}/{len(drain_addrs)}]")
        time.sleep(0.03)

    drain_rows.sort(key=lambda r: r["total_usd"], reverse=True)
    funded = [r for r in drain_rows if r["total_usd"] > MIN_VALUE]
    cols = ["chain", "address", "name", "detectors", "funcs", "native_symbol", "native_amount",
            "native_usd", "nonnative_usd", "total_usd", "n_tokens", "n_priced",
            "token_breakdown", "explorer_url"]
    with open(OUT / "drain_all.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols); w.writeheader(); w.writerows(drain_rows)
    with open(OUT / "drain_funded.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols); w.writeheader(); w.writerows(funded)

    mins = (time.time() - t0) / 60
    L(f"\n==== v6 DRAIN-TO-CALLER + ANY-TOKEN VALUE [chain={CHAIN}] ====")
    L(f"analysed {ok} in {mins:.0f} min | raw critical {len(raw_crit)} | privileged {priv} | unclear {unclear} | open {openc}")
    L(f"drain-to-caller total: {len(drain_addrs)}")
    L(f"drain-to-caller with ANY-token value > ${MIN_VALUE}: {len(funded)}")
    if funded:
        L("\nFUNDED drain-to-caller (anyone withdraws to own wallet AND holds value):")
        for r in funded[:40]:
            L(f"  ${r['total_usd']:>12,.2f}  (native ${r['native_usd']:,.2f} + tokens ${r['nonnative_usd']:,.2f})  "
              f"{r['name'][:18]:18} {r['detectors']:22} {r['token_breakdown'][:60]}")
    else:
        L("  (none: no drain-to-caller contract holds > $%.2f in ANY token, native or not)" % MIN_VALUE)

    if not rpc_ok:
        verdict = f"VALUE DATA UNAVAILABLE on {CHAIN} (canary failed) - counts valid, $ NOT; use a key that covers {CHAIN}"
    elif len(funded) >= 3:
        verdict = f"SIGNAL - {len(funded)} drain-to-caller contracts actually hold value (incl. non-native). WORTH A LOOK."
    else:
        verdict = "NOT A BUSINESS - even counting every meme token, ~no anyone-drains-to-self bug sits in a funded contract"
    L(f"\nrpc_value_ok={rpc_ok}")
    L(f"VERDICT: {verdict}")

    (OUT / "REPORT.md").write_text(
        f"# Contract scan v6 - drain-to-caller + ALL-token value - chain: {CHAIN}\n\n"
        f"- rpc value pipeline ok: {rpc_ok}\n- analysed: {ok} in {mins:.0f} min\n"
        f"- raw critical: {len(raw_crit)} | privileged: {priv} | unclear: {unclear} | open: {openc}\n"
        f"- **drain-to-caller (anyone withdraws to own wallet): {len(drain_addrs)}**\n"
        f"- **drain-to-caller holding > ${MIN_VALUE} in ANY token (native or meme): {len(funded)}**\n\n"
        f"**VERDICT: {verdict}**\n\n"
        "drain_funded.csv = the money question (value in any token). drain_all.csv = every "
        "drain-to-caller incl. $0. Columns: native + non-native + total USD, per-token breakdown, explorer link.\n")
    flush()

if __name__ == "__main__":
    main()
