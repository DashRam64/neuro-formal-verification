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
| [46524198114](https://github.com/microsoft/neuro-formal-verification/actions/runs/46524198114) (continued sweep) | 206 | pending | 87 | gpt-5.6-sol |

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

## Paired budget pilot

Run [46503184357](https://github.com/microsoft/neuro-formal-verification/actions/runs/46503184357)
uses five tasks selected with seed zero, each with its reference and mutant.
Every arm gets the same ten inputs but independent translations.

| Profile | Attempts / syntax / proof rounds | Verifier seconds per attempt | Reference proofs | Mutant refutations | Label disagreements |
|---|---|---:|---:|---:|---:|
| Standard | 1 / 3 / 5 | 60 | 1/5 | 5/5 | 0 |
| Extended | 2 / 6 / 12 | 300 | 3/5 | 5/5 | 0 |

The extended verification arm uses 240 model calls versus 57 for standard;
extended refutation uses 168 versus 45, without additional pilot refutations.
The full comparison therefore uses extended verification and standard
refutation. The first full sweep used concurrency 24/12 respectively
without changing per-entry proof budgets. These small, stochastic,
benchmark-specific measurements do not establish a general optimum.

The first tuned full run
[46510387590](https://github.com/microsoft/neuro-formal-verification/actions/runs/46510387590)
is retained as **partial**, with the original unsuccessful job status. It saved
79 verification and 190 refutation records before model-response timeouts.
It contains 69 verification proofs (two label disagreements) and 86 refutations
(eight label disagreements); unevaluated entries still count as abstentions.
Recovery preserves these records byte-for-byte, evaluates only missing entries,
reduces concurrency to 16/8 and raises the response timeout to 1200 seconds.
The recovery configuration records both revisions and both budget sets.

The continued refutation phase is complete: 206/206 evaluated, with 87 NFV
refutations, 119 abstentions and 79/87 decisive results agreeing with labels.
It refutes 79/103 mutant-labelled entries (76.7%); the same eight
reference-label disagreements remain. Verification is still running.

### Interpreting label disagreements

The partial run's eight reference-labelled refutations use these frozen-model
inputs. They expose modeled domain or successful-return requirements; they are
not confirmed source bugs.

| Task | Modeled input | Interpretation |
|---|---|---|
| HumanEval/11 | `"0"`, `""` | The documented binary-string domain does not require equal lengths. |
| HumanEval/17 | `" "` | Whitespace splitting admits no note tokens, whereas explicit-space splitting produces empty tokens. |
| HumanEval/114 | `[]` | The model requires a successful minimum over an empty input. |
| HumanEval/153 | `class_name=""`, `extensions=[]` | The model requires a successful maximum over empty extensions. |
| HumanEval/4 | `[]` | The model rejects division by zero instead of returning a value satisfying the assertion. |
| HumanEval/111 | `" "` | The model admits whitespace-only input but cannot take the maximum of empty counts. |
| HumanEval/47 | `[]` | The model requires a successful median of an empty list. |
| HumanEval/106 | `n=-1` | The asserted returned length cannot equal a negative integer. |

Two mutant-labelled verification proofs also require caution. HumanEval/116's
changed negative-value branch is outside its documented non-negative domain.
HumanEval/151 proves only the supplied integer/non-negative return assertion,
not the documented sum-of-squares behavior. Its model also represents inputs as
`List Int`, excluding the non-integer numbers mentioned in the documentation;
the proof therefore does **not** cover that source input domain. Kernel
acceptance checks the translated proposition, not the faithfulness of these
representations. All disagreements remain included in the published scores.

The source dataset remains in [`paper/data`](../../paper/data) with its
[data license](../../paper/DATA_LICENSE.md), [provenance](../../paper/DATA_PROVENANCE.md)
and [upstream notices](../../paper/licenses). Those terms also apply to source
excerpts in the retained evidence. No benchmark Python program is executed.
