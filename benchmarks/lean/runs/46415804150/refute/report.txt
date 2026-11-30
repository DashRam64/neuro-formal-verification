# Lean micro-benchmark: refute

**Complete: 206/206 entries evaluated.**

Scores include unevaluated entries as abstentions. These are separate core verification/refutation sweeps, not the nightly PR classifier. Results are model-conditional and dataset labels are not proved facts.

```text
== Lean micro-benchmark ==
  entries              : 206

  confusion matrix (positive class = Incorrect)
                            pred Incorrect  pred Correct   abstain
    label incorrect                      1             0       102
    label correct                        0             0       103

  coverage             :   0.5%  (1/206)
  accuracy (covered)   : 100.0%
  accuracy (overall)   :   0.5%  (abstain = error)
  precision (Incorrect): 100.0%
  recall    (Incorrect):   1.0%
  F1        (Incorrect):   1.9%

  SOUNDNESS VIOLATIONS : 0   <- require human triage
    Cex on correct entry     (FP): 0
    Verified on incorrect    (FN): 0

  PAIR TEST (103 complete pairs) - does the Cex track the BUG?
    discriminating (mutant refuted, reference NOT):    1  (1.0%)
    non-discriminating (BOTH refuted)             :    0  <- shared cause, not the bug
    inverted (reference refuted, mutant not)      :    0
    missed (neither refuted)                      :  102

  abstain reasons
     175  no Lean proof within the budget
      16  artifact audit failed
      14  type check failed after 3 rounds
```
