# LP Benchmark - what passive liquidity providers actually earned

Reconstructed from real Uniswap pool data (The Graph), 2022-2026. Passive full-range positions. Simulation/measurement, not advice.

> **Honest caveat - read before trusting any number here.** These use daily pool aggregates (fees/TVL). In Uniswap v3 that is the *pool-blended* yield, dominated by concentrated LPs on the current price; a true full-range passive LP earns materially LESS (roughly 2-5x less fee yield). Endpoint IL also understates the real path cost - see the LVR column, which is the correct continuous arb cost. A trustworthy per-position number needs tick-level swap data (the expensive compute that is the moat). Treat these as an upper-bound sketch of the pattern, not the publishable figures.

- Pools analysed: **34**
- Full-history: **85%** of pools beat simply holding the two coins
- Last 90 days: **76%** of pools beat holding
- Full-history: **26%** of pools left a passive LP with a negative net return

## The gap aggregators hide (full history, by pool)

Advertised APY counts fees only. Net return subtracts what price divergence took back.

| Pool | Chain | Fee | Adv. APY | Fees | Lost to divergence | Net LP | vs Holding | Winner |
|---|---|---|--:|--:|--:|--:|--:|:--|
| ETH_USD | ethereum | 0.05% | 24.2% | +117.0% | -2.6% | +94.3% | +114.5% | LP |
| ETH_USD | ethereum | 0.30% | 12.0% | +57.9% | -2.6% | +35.2% | +55.3% | LP |
| ETH_USD | ethereum | 0.30% | 21.6% | +104.5% | -4.3% | +133.7% | +100.2% | LP |
| ETH_USD | base | 0.30% | 116.0% | +237.4% | -0.1% | +242.1% | +237.3% | LP |
| BTC_ETH | ethereum | 0.30% | 6.3% | +30.4% | -7.7% | -8.7% | +22.8% | LP |
| BTC_USD | base | 1.00% | 0.4% | +0.6% | -0.5% | -9.4% | +0.1% | LP |
| BTC_USD | ethereum | 0.30% | 15.9% | +77.1% | -2.2% | +56.0% | +74.9% | LP |
| BTC_ETH | ethereum | 0.05% | 10.5% | +51.0% | -7.6% | +11.9% | +43.3% | LP |
| ETH_USD | arbitrum | 0.05% | 59.3% | +181.1% | -0.2% | +175.5% | +180.9% | LP |
| BTC_USD | ethereum | 0.30% | 19.1% | +66.5% | -2.3% | +45.1% | +64.2% | LP |
| BTC_ETH | arbitrum | 0.05% | 18.6% | +67.9% | -6.5% | +31.8% | +61.4% | LP |
| ETH_LINK | ethereum | 0.30% | 28.4% | +131.7% | -0.1% | +136.9% | +131.6% | LP |
| BTC_USD | ethereum | 0.05% | 33.2% | +67.8% | -5.4% | +35.0% | +62.4% | LP |
| ETH_USD | arbitrum | 0.05% | 28.2% | +130.1% | -4.3% | +159.5% | +125.8% | LP |
| ETH_USD | base | 0.05% | 60.1% | +154.3% | -2.9% | +178.2% | +151.4% | LP |
| ETH_USD | arbitrum | 0.05% | 42.8% | +156.6% | -1.2% | +141.0% | +155.4% | LP |
| BTC_ETH | base | 0.04% | 22.5% | +6.0% | -0.3% | +13.3% | +5.7% | LP |
| BTC_ETH | base | 0.05% | 43.4% | +87.0% | -1.1% | +101.4% | +85.9% | LP |

## Attribution decomposition (net LP = market exposure + divergence + fees)

| Pool | Chain | Market exposure | Divergence (IL) | Fees | Net LP | LVR (arb cost) |
|---|---|--:|--:|--:|--:|--:|
| ETH_USD | ethereum | -20.1% | -2.6% | +117.0% | +94.3% | 28.2% |
| ETH_USD | ethereum | -20.1% | -2.6% | +57.9% | +35.2% | 28.6% |
| ETH_USD | ethereum | +33.5% | -4.3% | +104.5% | +133.7% | 28.5% |
| ETH_USD | base | +4.8% | -0.1% | +237.4% | +242.1% | 12.2% |
| BTC_ETH | ethereum | -31.5% | -7.7% | +30.4% | -8.7% | 8.1% |
| BTC_USD | base | -9.4% | -0.5% | +0.6% | -9.4% | 3.2% |
| BTC_USD | ethereum | -18.9% | -2.2% | +77.1% | +56.0% | 15.3% |
| BTC_ETH | ethereum | -31.4% | -7.6% | +51.0% | +11.9% | 8.2% |
| ETH_USD | arbitrum | -5.5% | -0.2% | +181.1% | +175.5% | 16.8% |
| BTC_USD | ethereum | -19.1% | -2.3% | +66.5% | +45.1% | 10.5% |
| BTC_ETH | arbitrum | -29.6% | -6.5% | +67.9% | +31.8% | 5.9% |
| ETH_LINK | ethereum | +5.3% | -0.1% | +131.7% | +136.9% | 17.1% |
| BTC_USD | ethereum | -27.4% | -5.4% | +67.8% | +35.0% | 12.8% |
| ETH_USD | arbitrum | +33.7% | -4.3% | +130.1% | +159.5% | 24.8% |
| ETH_USD | base | +26.7% | -2.9% | +154.3% | +178.2% | 14.6% |
| ETH_USD | arbitrum | -14.4% | -1.2% | +156.6% | +141.0% | 18.0% |
| BTC_ETH | base | +7.6% | -0.3% | +6.0% | +13.3% | 5715.0% |
| BTC_ETH | base | +15.5% | -1.1% | +87.0% | +101.4% | 4.1% |
