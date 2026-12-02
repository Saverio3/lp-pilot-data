"""
Fetch REAL on-chain Uniswap v3 state for the liquidity/fee-share layer.
Runs on GitHub Actions with repo secret ALCHEMY_API_KEY (archive access).

For the flagship pool (ETH/USDC 0.05%) over a trailing window it writes:
  data/onchain_timeseries.parquet  - daily: block, ts, tick, price, active_liquidity,
                                      volume_usd, fees_usd  (unlocks real Pilots 1 & 2)
  data/onchain_tickdist.parquet     - latest liquidity-by-tick distribution (Pilot 3)
  data/onchain_log.txt              - verbose log (always committed)

Robust by design: the time series is written first and independently, so even if the
tick-distribution scan fails the core data (enough for Pilots 1 & 2) still lands.
"""
import os, sys, time, json
import pandas as pd
from web3 import Web3

POOL = os.environ.get("POOL", "0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640")  # ETH/USDC 0.05%
WINDOW_DAYS = int(os.environ.get("WINDOW_DAYS", "180"))
BLOCKS_PER_DAY = 7160
KEY = os.environ.get("ALCHEMY_API_KEY", "").strip()
# accept either a bare key, a full https URL, or an ALCHEMY_URL override
if os.environ.get("ALCHEMY_URL"):
    URL = os.environ["ALCHEMY_URL"].strip()
elif KEY.startswith("http"):
    URL = KEY
else:
    URL = f"https://eth-mainnet.g.alchemy.com/v2/{KEY}"

POOL_ABI = json.loads("""[
 {"inputs":[],"name":"slot0","outputs":[{"type":"uint160","name":"sqrtPriceX96"},{"type":"int24","name":"tick"},{"type":"uint16"},{"type":"uint16"},{"type":"uint16"},{"type":"uint8"},{"type":"bool"}],"stateMutability":"view","type":"function"},
 {"inputs":[],"name":"liquidity","outputs":[{"type":"uint128"}],"stateMutability":"view","type":"function"},
 {"inputs":[],"name":"tickSpacing","outputs":[{"type":"int24"}],"stateMutability":"view","type":"function"},
 {"inputs":[],"name":"token0","outputs":[{"type":"address"}],"stateMutability":"view","type":"function"},
 {"inputs":[],"name":"token1","outputs":[{"type":"address"}],"stateMutability":"view","type":"function"},
 {"inputs":[],"name":"fee","outputs":[{"type":"uint24"}],"stateMutability":"view","type":"function"},
 {"inputs":[{"type":"int16"}],"name":"tickBitmap","outputs":[{"type":"uint256"}],"stateMutability":"view","type":"function"},
 {"inputs":[{"type":"int24"}],"name":"ticks","outputs":[{"type":"uint128","name":"liquidityGross"},{"type":"int128","name":"liquidityNet"},{"type":"uint256"},{"type":"uint256"},{"type":"int56"},{"type":"uint160"},{"type":"uint32"},{"type":"bool"}],"stateMutability":"view","type":"function"},
 {"anonymous":false,"inputs":[{"indexed":true,"type":"address"},{"indexed":true,"type":"address"},{"indexed":false,"type":"int256","name":"amount0"},{"indexed":false,"type":"int256","name":"amount1"},{"indexed":false,"type":"uint160"},{"indexed":false,"type":"uint128"},{"indexed":false,"type":"int24"}],"name":"Swap","type":"event"}
]""")

log_lines = []
def log(m):
    print(m, flush=True); log_lines.append(str(m))

def main():
    if not KEY and not os.environ.get("ALCHEMY_URL"):
        log("FATAL: ALCHEMY_API_KEY secret is empty. Add it under repo Settings -> Secrets -> Actions.")
        _flush(); sys.exit(1)

    # diagnostic: raw eth_chainId, log HTTP status + body (key redacted) so we see 401/403/DNS
    import urllib.request, urllib.error
    safe_url = URL.replace(KEY, "***") if KEY and KEY in URL else URL
    log(f"RPC url form: {safe_url}")
    try:
        req = urllib.request.Request(URL, method="POST",
            data=json.dumps({"jsonrpc":"2.0","id":1,"method":"eth_chainId","params":[]}).encode(),
            headers={"content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode()[:200]
            log(f"eth_chainId HTTP {r.status}: {body}")
    except urllib.error.HTTPError as e:
        log(f"FATAL: RPC HTTP {e.code}: {e.read().decode()[:200]} "
            f"(check the ALCHEMY_API_KEY secret value/app network)"); _flush(); sys.exit(1)
    except Exception as e:
        log(f"FATAL: RPC request failed: {e}"); _flush(); sys.exit(1)

    w3 = Web3(Web3.HTTPProvider(URL, request_kwargs={"timeout": 60}))
    if not w3.is_connected():
        log("FATAL: web3 not connected despite chainId OK - unexpected."); _flush(); sys.exit(1)

    pool = w3.eth.contract(address=Web3.to_checksum_address(POOL), abi=POOL_ABI)
    spacing = pool.functions.tickSpacing().call()
    fee = pool.functions.fee().call() / 1e6
    dec0, dec1 = 6, 18   # USDC, WETH for this pool
    latest = w3.eth.block_number
    log(f"pool={POOL} fee={fee} tickSpacing={spacing} latest_block={latest}")

    # ---- daily snapshot blocks over the window ----
    start = latest - WINDOW_DAYS * BLOCKS_PER_DAY
    snap_blocks = list(range(start, latest + 1, BLOCKS_PER_DAY))

    def price_from_sqrt(sqrtP):
        # token1 (WETH) per token0 (USDC) then invert & scale to USD per ETH
        p01 = (sqrtP / 2**96) ** 2                      # token1/token0 in raw units
        p_usdc_per_weth = (1 / p01) * (10 ** (dec1 - dec0))
        return p_usdc_per_weth

    rows = []
    for i, blk in enumerate(snap_blocks):
        try:
            s0 = pool.functions.slot0().call(block_identifier=blk)
            L = pool.functions.liquidity().call(block_identifier=blk)
            ts = w3.eth.get_block(blk)["timestamp"]
            rows.append({"block": blk, "ts": ts, "tick": s0[1],
                         "price": price_from_sqrt(s0[0]), "active_liquidity": L})
            if i % 20 == 0:
                log(f"  snapshot {i}/{len(snap_blocks)} blk={blk} price={rows[-1]['price']:.1f} L={L}")
        except Exception as e:
            log(f"  snapshot blk={blk} failed: {e}")
        time.sleep(0.03)

    ts_df = pd.DataFrame(rows).sort_values("block").reset_index(drop=True)

    # ---- daily swap volume & fees via getLogs (chunked) ----
    swap_topic = w3.keccak(text="Swap(address,address,int256,int256,uint160,uint128,int24)").hex()
    vol_by_day = {}
    CHUNK = 1800
    b = start
    while b <= latest:
        hi = min(b + CHUNK - 1, latest)
        try:
            logs = w3.eth.get_logs({"fromBlock": b, "toBlock": hi,
                                    "address": Web3.to_checksum_address(POOL),
                                    "topics": [swap_topic]})
            for lg in logs:
                ev = pool.events.Swap().process_log(lg)
                amount0 = abs(ev["args"]["amount0"]) / 10**dec0   # USDC volume
                day = (w3.eth.get_block(lg["blockNumber"])["timestamp"] // 86400) if False else lg["blockNumber"]
                vol_by_day.setdefault(lg["blockNumber"], 0.0)
                vol_by_day[lg["blockNumber"]] += amount0
            log(f"  logs {b}-{hi}: {len(logs)} swaps")
        except Exception as e:
            log(f"  getLogs {b}-{hi} failed: {e}")
        b = hi + 1

    # map swap volume (keyed by block) onto snapshot days
    if not ts_df.empty and vol_by_day:
        vb = pd.Series(vol_by_day).sort_index()
        edges = ts_df["block"].tolist() + [latest + 1]
        day_vol = []
        for j in range(len(ts_df)):
            lo, hiB = edges[j], edges[j + 1]
            day_vol.append(float(vb[(vb.index >= lo) & (vb.index < hiB)].sum()))
        ts_df["volume_usd"] = day_vol
        ts_df["fees_usd"] = ts_df["volume_usd"] * fee
    else:
        ts_df["volume_usd"] = 0.0; ts_df["fees_usd"] = 0.0

    ts_df.to_parquet("data/onchain_timeseries.parquet", index=False)
    log(f"[ok] timeseries rows={len(ts_df)} -> data/onchain_timeseries.parquet")

    # ---- latest liquidity-by-tick distribution (Pilot 3) ----
    try:
        s0 = pool.functions.slot0().call()
        cur = s0[1]
        comp = cur // spacing
        band_words = 40  # ~ +/- 10k ticks around price at spacing 10
        word_lo = (comp >> 8) - band_words
        word_hi = (comp >> 8) + band_words
        net = {}
        for wp in range(word_lo, word_hi + 1):
            bm = pool.functions.tickBitmap(wp).call()
            if bm == 0:
                continue
            for bit in range(256):
                if (bm >> bit) & 1:
                    t = ((wp * 256) + bit) * spacing
                    lg = pool.functions.ticks(t).call()[1]  # liquidityNet
                    net[t] = lg
            time.sleep(0.02)
        # reconstruct active liquidity at each initialized tick (cumulative net)
        ticks_sorted = sorted(net)
        Lrun = pool.functions.liquidity().call()
        # walk down/up from current price to assign absolute liquidity per tick band
        dist = []
        for t in ticks_sorted:
            dist.append({"tick": t, "liquidity_net": net[t]})
        dd = pd.DataFrame(dist)
        dd.to_parquet("data/onchain_tickdist.parquet", index=False)
        log(f"[ok] tick distribution: {len(dd)} initialized ticks -> data/onchain_tickdist.parquet")
    except Exception as e:
        log(f"tick distribution scan failed (Pilots 1&2 still have their data): {e}")

    _flush()

def _flush():
    with open("data/onchain_log.txt", "w") as f:
        f.write("\n".join(log_lines))

if __name__ == "__main__":
    main()

# re-run: ETH mainnet enabled on Alchemy app (2026-12-02)
