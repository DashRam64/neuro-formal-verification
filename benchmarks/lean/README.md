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
| [46524198114](https://github.com/microsoft/neuro-formal-verification/actions/runs/46524198114) (continued sweep) | 206 | 77 | 87 | gpt-5.6-sol |

Verification and refutation are independent sweeps, not a combined classifier.
The historical runs in this table predate the ordered `phase=both` operation.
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
The successful continuation preserves these records byte-for-byte, evaluates
only missing entries, reduces concurrency to 16/8 and raises the response timeout
to 1200 seconds. Both phases evaluate all 206 entries. Their configurations retain
both revisions and both budget sets; this is not an independent fresh run.

| Phase | NFV proofs / refutations | Abstentions | Coverage over 206 | Label agreement among decisive results | Matching target-label entries |
|---|---:|---:|---:|---:|---:|
| Verification | 77 | 129 | 37.4% | 74/77 (96.1%) | 74/103 references (71.8%) |
| Refutation | 87 | 119 | 42.2% | 79/87 (90.8%) | 79/103 mutants (76.7%) |

Baseline coverage was 3.4% for verification and 0.5% for refutation. All three
verification-label and eight refutation-label disagreements remain in the
scores. Of the 77 verification proofs, 16 use more than five proof rounds and
11 use a second translation attempt; these groups overlap. Every refutation
uses at most five proof rounds and one attempt. These observations support the
different per-phase budgets but are not a controlled attribution of each gain.

## Verify-first scoring of the saved results

[`verify-first-summary.json`](verify-first-summary.json) applies verification
precedence without new inference: use a verification result if present,
otherwise a refutation result, otherwise abstain. Its source hashes bind the
unchanged raw evidence above; labels never select which prediction to use.

| Entries | Label matches | Mismatches | Abstentions | Overall accuracy | Precision among decisive predictions | Coverage |
|---:|---:|---:|---:|---:|---:|---:|
| 206 | 153 | 10 | 43 | 74.27% | 93.87% | 79.13% |

This selects 77 verification predictions and 86 refutation predictions.
The one entry answered by both historical sweeps takes its verification result,
not an abstention. These metrics supersede the earlier conflict-abstaining
aggregate in the [discussion](https://github.com/microsoft/neuro-formal-verification/discussions/76#discussioncomment-20039628).
They re-score saved results, not a newly executed single-model pipeline:
the historical sweeps' frozen models are independent. The ordered operation
verifies first and refutes only an inconclusive property in the same frozen model.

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

Three mutant-labelled verification proofs also require caution. HumanEval/116's
changed negative-value branch is outside its documented non-negative domain.
HumanEval/151 and HumanEval/133 prove only the supplied integer/non-negative
return assertion, not the documented sum-of-squares behavior. Both models
represent inputs as `List Int`, excluding non-integer numbers from the
documentation; the proofs therefore do **not** cover those source input domains.

HumanEval/153 is decisive in both independent phases. Its verification model
equates matching exceptional results, whereas its refutation model requires a
successful return satisfying the assertion. This is a specification-translation
limitation, not a Lean kernel inconsistency. The saved-result decision rule
does not make these separately translated sweeps a measured single-model run.
Kernel acceptance checks the translated
proposition, not the faithfulness of its representation or assertion semantics.
All results, including these limitations, remain in the published scores.

The source dataset remains in [`paper/data`](../../paper/data) with its
[data license](../../paper/DATA_LICENSE.md), [provenance](../../paper/DATA_PROVENANCE.md)
and [upstream notices](../../paper/licenses). Those terms also apply to source
excerpts in the retained evidence. No benchmark Python program is executed.
