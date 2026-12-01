# Lean micro-benchmark: both

**Complete: 206/206 entries evaluated.**

| Backend | Model | Phase |
|---|---|---|
| lean | claude-opus-5.5 | both |

Scores include unevaluated entries as abstentions. Verification runs first; only inconclusive properties proceed to refutation using the same frozen model. Results are model-conditional and dataset labels are not proved facts.

```text
== Lean micro-benchmark ==
  entries              : 206

  confusion matrix (positive class = Incorrect)
                            pred Incorrect  pred Correct   abstain
    label incorrect                     95             3         5
    label correct                       15            73        15

  coverage             :  90.3%  (186/206)
  accuracy (covered)   :  90.3%
  accuracy (overall)   :  81.6%  (abstain = error)
  precision (Incorrect):  86.4%
  recall    (Incorrect):  92.2%
  F1        (Incorrect):  89.2%

  SOUNDNESS VIOLATIONS : 18   <- require human triage
    Cex on correct entry     (FP): 15
    Verified on incorrect    (FN): 3

  PAIR TEST (103 complete pairs) - does the Cex track the BUG?
    discriminating (mutant refuted, reference NOT):   80  (77.7%)
    non-discriminating (BOTH refuted)             :   15  <- shared cause, not the bug
    inverted (reference refuted, mutant not)      :    0
    missed (neither refuted)                      :    8

  abstain reasons
      20  no Lean proof within the budget
```
