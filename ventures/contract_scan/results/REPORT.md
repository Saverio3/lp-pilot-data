# Contract scan v5 - triaged (access-control aware) - chain: ethereum

- rpc value pipeline ok: True
- analysed: 232/500
- raw critical (v4-style, detector class only): 52
- privileged / owner-only (FALSE POSITIVE for theft): 4
- unclear: 37
- **OPEN (anyone can call): 11**  (drain-to-caller: 3)

- OPEN AND value >$10: 0 | >$1k: 0 | >$10k: 0
- drain-to-caller AND value >$1k: 0

**VERDICT: NOT A BUSINESS - after killing owner-only false positives, ~no unprivileged-exploitable bug sits in a funded contract**

findings.csv has a `triage` column; contracts_summary.csv has a `label` per contract.
