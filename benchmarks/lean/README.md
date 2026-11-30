<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# Lean micro-benchmark evidence

These are development measurements, separate from the retained paper results.
Each run directory records its immutable NFV revision, configuration, per-phase
scores and gzip-compressed JSONL evidence, including models and proof transcripts.
`manifest.json` binds the compressed and uncompressed evidence with SHA-256.

| Actions run | Entries per phase | Verification proofs | Refutations | Model |
|---|---:|---:|---:|---|
| [46415804150](https://github.com/microsoft/neuro-formal-verification/actions/runs/46415804150) | 206 | 7 | 1 | gpt-5.6-sol |

Verification and refutation are independent sweeps, not a combined classifier.
Scores use the entire selected denominator, including abstentions. Results are
conditional on the translated model; agreement with dataset labels is not proof
of source correctness. Tuning on these cases is benchmark-specific, not a
held-out estimate.

## Saved-response replay

[`replays/layout-fix.json`](replays/layout-fix.json) rechecks old responses after
correcting tactic indentation, without new inference or model changes.
Among 358 previously unresolved, successfully translated models, it recovers
14 verification proofs and 36 refutations. Every recovered proof has a saved
kernel result, allowed-axiom report and model/proof hashes.

Three recovered refutations disagree with reference labels. Their frozen models
admit unequal-length binary strings (`HumanEval/11`), malformed fruit descriptions
(`HumanEval/67`) and negative decimal inputs (`HumanEval/79`). The supplied claims
fail on those modeled inputs. These are domain/specification discrepancies to
triage, not confirmed source bugs; no input restriction was added to hide them.
This replay is not a fresh end-to-end benchmark run.

The source dataset remains in [`paper/data`](../../paper/data) with its
[data license](../../paper/DATA_LICENSE.md), [provenance](../../paper/DATA_PROVENANCE.md)
and [upstream notices](../../paper/licenses). Those terms also apply to source
excerpts in the retained evidence. No benchmark Python program is executed.
