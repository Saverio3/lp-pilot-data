# Contract scan v6 - drain-to-caller + ALL-token value - chain: bsc

- rpc value pipeline ok: True
- analysed: 9563 in 164 min
- raw critical: 2790 | privileged: 40 | unclear: 1533 | open: 1119
- **drain-to-caller (anyone withdraws to own wallet): 98**
- **drain-to-caller holding > $0.5 in ANY token (native or meme): 12**

**VERDICT: SIGNAL - 12 drain-to-caller contracts actually hold value (incl. non-native). WORTH A LOOK.**

drain_funded.csv = the money question (value in any token). drain_all.csv = every drain-to-caller incl. $0. Columns: native + non-native + total USD, per-token breakdown, explorer link.
