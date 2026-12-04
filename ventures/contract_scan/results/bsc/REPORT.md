# Contract scan v5 - triaged (access-control aware) - chain: bsc

- rpc value pipeline ok: True
- analysed: 401/500
- raw critical (v4-style, detector class only): 119
- privileged / owner-only (FALSE POSITIVE for theft): 1
- unclear: 75
- **OPEN (anyone can call): 43**  (drain-to-caller: 2)

- OPEN AND value >$10: 0 | >$1k: 0 | >$10k: 0
- drain-to-caller AND value >$1k: 0

**VERDICT: NOT A BUSINESS - after killing owner-only false positives, ~no unprivileged-exploitable bug sits in a funded contract**

findings.csv has a `triage` column; contracts_summary.csv has a `label` per contract.
