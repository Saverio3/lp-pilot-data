# Pilot A - causal event studies (synthetic control on chain TVL)

Effect = causal % change in TVL vs a synthetic twin; placebo_p<=0.2 = unlikely to be noise.

| target    | event                              | date       |   effect_pct |   placebo_p |   n_donors |
|:----------|:-----------------------------------|:-----------|-------------:|------------:|-----------:|
| Arbitrum  | ARB token airdrop / token launch   | 2023-03-23 |         36.1 |       0.067 |         14 |
| Optimism  | OP token launch                    | 2022-05-31 |          4.4 |       0.923 |         12 |
| Polygon   | zkEVM mainnet beta announce window | 2023-01-17 |          7.3 |       0.571 |         13 |
| Avalanche | Avalanche Cortina upgrade window   | 2023-04-05 |         -8.5 |       0.4   |         14 |
| Sui       | Sui mainnet launch                 | 2023-05-03 |        -25.4 |       0.067 |         14 |

2/5 events show an effect unlikely to be noise (placebo p<=0.2).