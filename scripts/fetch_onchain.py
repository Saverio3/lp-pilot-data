"""
Fetch REAL on-chain Uniswap v3 state (active liquidity + price) for MANY pools,
across every EVM chain enabled on the Alchemy key. Runs on GitHub Actions.

Why this is cheap (the old benchmark blocker is gone): we do NOT replay swaps.
Fees come from the existing daily pooldays aggregates; the only on-chain quantity
we need is active_liquidity(t) + price(t) = ~2 light eth_calls per pool per day.

Writes data/onchain_timeseries.parquet (pool, chain, date, ts, tick, price_usd,
active_liquidity, is_usd) and, for the flagship pool, data/onchain_tickdist.parquet.
Per-pool try/except: a failing pool is logged and skipped, partial results still land.
"""
import os, sys, time, json
import pandas as pd
from web3 import Web3

KEY = os.environ.get("ALCHEMY_API_KEY", "").strip()
WINDOW_DAYS = int(os.environ.get("WINDOW_DAYS", "180"))
FLAGSHIP = "0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640"   # ETH/USDC 0.05% -> tick distribution
STABLES = {"USDC", "USDT", "DAI"}
# blocks/day per chain (approx)
CHAIN = {
    "ethereum": ("eth-mainnet", 7160),
    "base":     ("base-mainnet", 43200),
    "arbitrum": ("arb-mainnet", 342000),
    "bnb":      ("bnb-mainnet", 28800),
}

POOL_ABI = json.loads("""[
 {"inputs":[],"name":"slot0","outputs":[{"type":"uint160"},{"type":"int24"},{"type":"uint16"},{"type":"uint16"},{"type":"uint16"},{"type":"uint8"},{"type":"bool"}],"stateMutability":"view","type":"function"},
 {"inputs":[],"name":"liquidity","outputs":[{"type":"uint128"}],"stateMutability":"view","type":"function"},
 {"inputs":[],"name":"tickSpacing","outputs":[{"type":"int24"}],"stateMutability":"view","type":"function"},
 {"inputs":[],"name":"token0","outputs":[{"type":"address"}],"stateMutability":"view","type":"function"},
 {"inputs":[],"name":"token1","outputs":[{"type":"address"}],"stateMutability":"view","type":"function"},
 {"inputs":[{"type":"int16"}],"name":"tickBitmap","outputs":[{"type":"uint256"}],"stateMutability":"view","type":"function"},
 {"inputs":[{"type":"int24"}],"name":"ticks","outputs":[{"type":"uint128"},{"type":"int128","name":"liquidityNet"},{"type":"uint256"},{"type":"uint256"},{"type":"int56"},{"type":"uint160"},{"type":"uint32"},{"type":"bool"}],"stateMutability":"view","type":"function"}
]""")
ERC20 = json.loads('[{"inputs":[],"name":"decimals","outputs":[{"type":"uint8"}],"stateMutability":"view","type":"function"}]')

log_lines = []
def log(m): print(m, flush=True); log_lines.append(str(m))
def flush():
    with open("data/onchain_log.txt", "w") as f: f.write("\n".join(log_lines))

def w3_for(chain):
    host = CHAIN[chain][0]
    return Web3(Web3.HTTPProvider(f"https://{host}.g.alchemy.com/v2/{KEY}", request_kwargs={"timeout": 60}))

def fetch_pool(w3, row, decimals_cache):
    pool = Web3.to_checksum_address(row["pool"])
    c = w3.eth.contract(address=pool, abi=POOL_ABI)
    t0 = c.functions.token0().call(); t1 = c.functions.token1().call()
    def dec(addr):
        if addr not in decimals_cache:
            decimals_cache[addr] = w3.eth.contract(address=addr, abi=ERC20).functions.decimals().call()
        return decimals_cache[addr]
    d0, d1 = dec(t0), dec(t1)
    s0_sym, s1_sym = str(row["t0"]).upper(), str(row["t1"]).upper()
    stable = 0 if s0_sym in STABLES else (1 if s1_sym in STABLES else None)

    bpd = CHAIN[row["chain"]][1]
    latest = w3.eth.block_number
    start = latest - WINDOW_DAYS * bpd
    blocks = list(range(start, latest + 1, bpd))
    rows = []
    for blk in blocks:
        try:
            s = c.functions.slot0().call(block_identifier=blk)
            L = c.functions.liquidity().call(block_identifier=blk)
            ts = w3.eth.get_block(blk)["timestamp"]
            price_raw = (s[0] / 2**96) ** 2                     # token1_raw/token0_raw
            ratio = price_raw * 10 ** (d0 - d1)                 # token1 per token0 (human)
            if stable == 0:   price_usd = 1.0 / ratio
            elif stable == 1: price_usd = ratio
            else:             price_usd = ratio                 # crypto/crypto: ratio, not USD
            rows.append({"pool": row["pool"], "chain": row["chain"], "pair": row["pair"],
                         "fee": row["fee"], "block": blk, "ts": ts, "tick": s[1],
                         "price_usd": price_usd, "sraw": s[0] / 2**96, "active_liquidity": L,
                         "dec0": d0, "dec1": d1, "stable_idx": -1 if stable is None else stable,
                         "is_usd": stable is not None})
        except Exception as e:
            pass
        time.sleep(0.02)
    return rows

def main():
    if not KEY:
        log("FATAL: ALCHEMY_API_KEY empty"); flush(); sys.exit(1)
    pools = pd.read_csv("data/uniswap_pools.csv")
    pools = pools[pools["chain"].isin(CHAIN)]                   # EVM chains Alchemy has
    all_rows = []
    for chain in pools["chain"].unique():
        try:
            w3 = w3_for(chain)
            if not w3.is_connected():
                log(f"chain {chain}: NOT connected (is it enabled on the Alchemy app?) - skipping"); continue
            dc = {}
            sub = pools[pools["chain"] == chain]
            log(f"=== chain {chain}: {len(sub)} pools, latest block {w3.eth.block_number} ===")
            for _, row in sub.iterrows():
                try:
                    r = fetch_pool(w3, row, dc)
                    all_rows += r
                    log(f"  {row['pair']} {row['pool'][:10]} fee={row['fee']}: {len(r)} snapshots")
                except Exception as e:
                    log(f"  {row['pair']} {row['pool'][:10]}: FAILED {e}")
        except Exception as e:
            log(f"chain {chain}: FAILED {e}")

    df = pd.DataFrame(all_rows)
    df.to_parquet("data/onchain_timeseries.parquet", index=False)
    log(f"[ok] {len(df)} rows across {df['pool'].nunique() if len(df) else 0} pools -> onchain_timeseries.parquet")

    # flagship tick distribution for Pilot 3
    try:
        w3 = w3_for("ethereum")
        c = w3.eth.contract(address=Web3.to_checksum_address(FLAGSHIP), abi=POOL_ABI)
        spacing = c.functions.tickSpacing().call()
        comp = c.functions.slot0().call()[1] // spacing
        net = {}
        for wp in range((comp >> 8) - 40, (comp >> 8) + 41):
            bm = c.functions.tickBitmap(wp).call()
            if bm == 0: continue
            for bit in range(256):
                if (bm >> bit) & 1:
                    t = ((wp * 256) + bit) * spacing
                    net[t] = c.functions.ticks(t).call()[1]
            time.sleep(0.02)
        pd.DataFrame([{"tick": t, "liquidity_net": n} for t, n in sorted(net.items())]) \
            .to_parquet("data/onchain_tickdist.parquet", index=False)
        log(f"[ok] flagship tick distribution: {len(net)} ticks")
    except Exception as e:
        log(f"tick distribution failed: {e}")
    flush()

if __name__ == "__main__":
    main()
