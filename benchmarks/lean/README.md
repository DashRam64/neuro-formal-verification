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

## Ordered same-model runs

These runs use the core runner's `phase=both`: verify first, stop on a proof,
otherwise refute the same frozen complete model. They use identical source
inputs, prompts, core computation and budgets; only the inference model differs.
Each linked run directory retains the downloaded artifact files, raw JSONL
(gzip-compressed without changing its bytes), and a hash manifest.

| Model / Actions run | Label matches | Disagreements | Abstentions | Overall accuracy | Decisive precision | Coverage | NFV proofs / refutations | Job elapsed | Recorded AIC |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| [Opus 5.5 / 46552444995](https://github.com/microsoft/neuro-formal-verification/actions/runs/46552444995) | 168 | 18 | 20 | 81.55% | 90.32% | 90.29% | 76 / 110 | 2h13m38s | 16,012.06424 |
| [GPT-5.6 / 46585970824](https://github.com/microsoft/neuro-formal-verification/actions/runs/46585970824) | 143 | 16 | 47 | 69.42% | 89.94% | 77.18% | 64 / 95 | 3h01m31s | 13,072.09960 |

Both evaluate all 206 entries. The extended profile allows two translation
attempts before freezing the first valid model, six translation/type-check rounds
per attempt, twelve
proof-repair rounds per stage, a 300-second cumulative verifier budget per
stage, a 120-second individual verifier timeout, a 1200-second model-response
timeout and concurrency eight. Verification success skips refutation.
Job elapsed time comes from Actions job timestamps, not summed per-entry time.
AIC is the sum of saved SDK `nano_aiu` divided by one billion; these are recorded
usage totals, not independently reconciled billing.

This is a budget-matched **model comparison within the Lean core runner**, not a
budget-matched Lean/Dafny backend comparison. The nightly Dafny micro-benchmark
uses the PR-reviewer pipeline: one original-property verification attempt with
automatic SMT proof search, followed by up to ten LLM annotation repairs for
refutation. It has no dedicated LLM verification-proof repair loop; core Dafny
does. The Lean PR reviewer also has separate domain/witness checks and shared
reviewer limits, rather than this extended core profile.

These fresh ordered measurements are distinct from the independent historical
sweeps and saved-result precedence score below. NFV proofs and refutations remain
conditional on each translated model and its assumptions; label disagreements
are not confirmed source bugs.

### Recorded AIC hotspots

[`ordered-cost-analysis.json`](ordered-cost-analysis.json) derives the following
whole-entry costs from the retained raw records. Stage transcripts retain response
text and elapsed time, but **not per-response usage**: exact AIC by translation,
verification or refutation cannot be recovered. Stage response counts below are
effort measurements, not credit allocations. Do not double-count the compatibility
`proof` field, which aliases the last verification/refutation stage.

| Final outcome | Opus entries | Opus recorded AIC (% of run) | GPT-5.6 entries | GPT-5.6 recorded AIC (% of run) |
|---|---:|---:|---:|---:|
| Verified | 76 | 2,021.19 (12.6%) | 64 | 2,023.35 (15.5%) |
| Refuted | 110 | 7,522.27 (47.0%) | 95 | 4,612.94 (35.3%) |
| Abstained | 20 | 6,468.60 (40.4%) | 47 | 6,435.81 (49.2%) |

The main cost mechanism is repeated model generation, not slow Lean execution:

- **Long unsuccessful verification prefixes.** Verification consumes 1,661/2,368
  saved model responses for Opus (70.1%) and 1,895/2,939 for GPT-5.6 (64.5%).
  Every eventually refuted entry first spends all twelve verification repair
  rounds: 1,320 rounds for Opus and 1,140 for GPT-5.6. Once the negation is proved
  on that frozen model, those positive goals are known to be unprovable; this
  information was not available at the start of verification.
- **Unproductive responses still consume the full round allowance.**
  GPT-5.6's verification stage rejects 1,290/1,895 responses before invoking Lean:
  941 contain an empty/comment-only proof and 349 have no tactic block.
  Examples explicitly say the positive goal is false. These statements are not
  accepted as evidence, correctly, but the loop keeps requesting the same goal
  rather than transitioning early. Its 41 proof-stage abstentions spend all
  twelve rounds in both stages; six other abstentions fail translation.
  Opus's twenty abstentions also exhaust both stages.
- **Opus has concentrated expensive outliers.** Its ten most expensive entries
  consume 31.0% of run AIC, versus 16.2% for GPT-5.6. Opus records 35
  content-filter-blocked responses across seven entries; those entries together
  cost 4,033.26 AIC (25.2%), including their other responses. This is not an
  attribution of that entire cost to filtering. The loop treats the blocked
  response as missing tactics and continues; no transport retries were recorded
  in either run.
- **Repeated context and difficult frozen encodings amplify repairs.** Every
  proof request sends both the frozen model and the previous complete candidate,
  repeating all definitions, and creates a fresh SDK session. The hardest Opus
  cases require relationships between string split implementations, character
  predicates and recursive lists. Diagnostics show recursion-depth exhaustion,
  unknown library lemmas and unsolved induction obligations. GPT-5.6's hardest
  cases show failed string/list induction and decimal-rounding arithmetic.
  Bundled Std has no Mathlib automation. The 300-second budget charges verifier
  subprocess time, not LLM generation, so fast failed checks and malformed
  responses can still consume all twelve expensive model rounds.

| Model | Most expensive entry | Recorded AIC | Outcome |
|---|---|---:|---|
| Opus | `HumanEval_17__r2__reference` (`parse_music`) | 919.07 | Abstain |
| Opus | `HumanEval_117__r7__reference` (`select_words`) | 764.96 | Abstain |
| Opus | `HumanEval_19__r0__reference` (`sort_numbers`) | 748.55 | Abstain |
| GPT-5.6 | `HumanEval_10__r0__reference` (`make_palindrome`) | 234.63 | Abstain |
| GPT-5.6 | `HumanEval_161__r0__reference` (`solve`) | 230.40 | Abstain |
| GPT-5.6 | `HumanEval_99__r9__reference` (`closest_integer`) | 219.63 | Abstain |

The highest-cost Opus entry uses ten blocked verification responses, exhausts
both twelve-round stages, and records only 4.08 seconds of proof-verifier time.
The highest-cost GPT-5.6 entry also exhausts both stages, recording 15.76 seconds
of proof-verifier time. These times exclude model generation and are not job
elapsed time.

Potential improvements, not applied to these runs, are to record usage per
response/stage, bound repeated malformed/blocked/no-progress responses, give the
positive stage a smaller explicit allowance, and send previous tactics rather
than a second copy of the complete model. Any early stop must remain inconclusive
until a kernel-checked proof is accepted; never treat model prose as a refutation
or weaken a frozen goal. These observations do not quantify the savings or
accuracy effect of an unrun policy.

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
