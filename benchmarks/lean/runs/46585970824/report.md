# Lean micro-benchmark: both

**Complete: 206/206 entries evaluated.**

| Backend | Model | Phase |
|---|---|---|
| lean | gpt-5.6-sol | both |

Scores include unevaluated entries as abstentions. Verification runs first; only inconclusive properties proceed to refutation using the same frozen model. Results are model-conditional and dataset labels are not proved facts.

```text
== Lean micro-benchmark ==
  entries              : 206

  confusion matrix (positive class = Incorrect)
                            pred Incorrect  pred Correct   abstain
    label incorrect                     82             3        18
    label correct                       13            61        29

  coverage             :  77.2%  (159/206)
  accuracy (covered)   :  89.9%
  accuracy (overall)   :  69.4%  (abstain = error)
  precision (Incorrect):  86.3%
  recall    (Incorrect):  79.6%
  F1        (Incorrect):  82.8%

  SOUNDNESS VIOLATIONS : 16   <- require human triage
    Cex on correct entry     (FP): 13
    Verified on incorrect    (FN): 3

  PAIR TEST (103 complete pairs) - does the Cex track the BUG?
    discriminating (mutant refuted, reference NOT):   72  (69.9%)
    non-discriminating (BOTH refuted)             :   10  <- shared cause, not the bug
    inverted (reference refuted, mutant not)      :    3
    missed (neither refuted)                      :   18

  abstain reasons
      41  no Lean proof within the budget
       6  type check failed after 6 rounds
```
