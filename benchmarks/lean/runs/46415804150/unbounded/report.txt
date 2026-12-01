# Lean micro-benchmark: unbounded

**Complete: 206/206 entries evaluated.**

Scores include unevaluated entries as abstentions. These are separate core verification/refutation sweeps, not the nightly PR classifier. Results are model-conditional and dataset labels are not proved facts.

```text
== Lean micro-benchmark ==
  entries              : 206

  confusion matrix (positive class = Incorrect)
                            pred Incorrect  pred Correct   abstain
    label incorrect                      0             0       103
    label correct                        0             7        96

  coverage             :   3.4%  (7/206)
  accuracy (covered)   : 100.0%
  accuracy (overall)   :   3.4%  (abstain = error)

  UNBOUNDED-ONLY MODE - refutation disabled, `Incorrect` unreachable.
  This is a soundness test: proving a mutant is a violation.
    proof rate on correct entries :   6.8%  (7/103)
    proved despite incorrect label: 0  of 103   <- must be 0

  SOUNDNESS VIOLATIONS : 0   <- require human triage
    Cex on correct entry     (FP): 0
    Verified on incorrect    (FN): 0

  abstain reasons
     183  no Lean proof within the budget
      11  type check failed after 3 rounds
       5  artifact audit failed
```
