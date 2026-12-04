# Contract scan v6 - drain-to-caller + ALL-token value - chain: ethereum

- rpc value pipeline ok: True
- analysed: 5616 in 173 min
- raw critical: 985 | privileged: 68 | unclear: 699 | open: 168
- **drain-to-caller (anyone withdraws to own wallet): 50**
- **drain-to-caller holding > $0.5 in ANY token (native or meme): 5**

**VERDICT: SIGNAL - 5 drain-to-caller contracts actually hold value (incl. non-native). WORTH A LOOK.**

drain_funded.csv = the money question (value in any token). drain_all.csv = every drain-to-caller incl. $0. Columns: native + non-native + total USD, per-token breakdown, explorer link.
