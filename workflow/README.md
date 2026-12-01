<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# NFV PR reviewer

A prototype **neuro-formal code review** GitHub Agentic Workflow based on
[*Neuro-Formal Verification: Agentic Language-Agnostic Formal Program Reasoning*](https://arxiv.org/abs/2608.21516).

For each PR, NFV reads the change and its stated intent, selects
behavioral properties, and translates relevant source into Dafny (default) or Lean 4. It attempts
verification and refutation, then posts one evidence-linked PR comment.
PR code is never executed.

Same-repository PRs targeting any branch are eligible; fork PRs are
skipped. Each PR gets one automatic attempt when opened non-draft or marked ready.
Admission records attempts, including failures. Pushes and repeated
ready transitions neither cancel nor repeat it. The saved snapshot is reviewed
even after merge. Retries require an explicit rerun. Both sessions require
`NFV_RELEASE_SHA`.

Results concern translated models under stated assumptions. Findings are
**conditional MODEL refutations, not confirmed source bugs**; failure to refute
does not establish correctness.

## Paper algorithm vs. workflow

The [paper's evaluated algorithm](https://arxiv.org/html/2608.21516#S3) starts
with a supplied source-level assertion. It formalizes library contracts and
documented preconditions without seeing that assertion, then freezes them.
Translation repairs use only syntax/type feedback; subsequent proof search
cannot change frozen computation or contracts. The paper evaluates Dafny proofs
and CBMC bounded refutation.

The workflow instead selects whole properties from PR intent and code. It
jointly formalizes each property with scoped code, input conditions and helper
contracts, allowing bounded draft repairs before freezing. It then tries
verification first, followed, if needed, by witnessed refutation on the same
frozen model.

Proof repair is capped at two model rounds for either backend, excluding initial
verifier attempts. Lean shares this allowance across verification, input-domain
and witness/refutation checks; core benchmark profiles allow two rounds per stage.
Syntax-repair limits are separate and unchanged. Historical benchmark evidence
retains its original budgets.

Translation uses a bare-JSON stage protocol and canonical Dafny declaration
layout. Input domains must be justified by captured source/specifications and
disclosed, not inferred from desired proof outcomes. Frozen proof repairs return
only annotation insertions; they cannot change computation or contracts.

For Dafny refutations, it tries to **minimize the failure condition** by removing
dispensable assumptions with rechecks and seeking a shorter, separately proved
statement that still fails on the accepted counterexample. Independently, it
searches for a **model-checked candidate fix** that proves the complete original
property without weakening retained assumptions or helper contracts. These
bounded searches do not change the whole property's refuted outcome or guarantee
global minimality or a source-verified repair.

These adaptations aim to improve **review efficiency and strengthen model-level
evidence**. They are not the paper's evaluated pipeline; its experimental results
do not measure workflow accuracy or efficiency.

## From a PR to an evidence-linked report

```mermaid
flowchart LR
    PR["PR source + stated intent"] --> Properties["Selected properties<br/>+ Dafny or Lean models"]
    Properties --> Checks["Verification first,<br/>then refutation if needed"]
    Checks --> Verified["verified<br/>Property proved in the model"]
    Checks --> Refuted["refuted<br/>Model counterexample accepted"]
    Checks --> Unresolved["resources exhausted<br/>or type-check/model-validation failure"]
    Verified --> Report["One PR comment<br/>+ retained evidence"]
    Refuted --> Followups["Optional checked simplification<br/>+ model-checked candidate fix"]
    Followups --> Report
    Unresolved --> Report
    classDef proved fill:#e8f5e9,stroke:#2e7d32,color:#1b5e20
    classDef refuted fill:#fff3e0,stroke:#e65100,color:#843600
    classDef unresolved fill:#f5f5f5,stroke:#616161,color:#333333
    class Verified proved
    class Refuted refuted
    class Unresolved unresolved
```

A refutation shows a counterexample input and a sketch of why the modeled
property fails, not an execution trace. Verification shows the checked
property and its assumptions. Both link to source and formal evidence;
neither establishes source-code correctness.

Reports are bounded by size and URL count; full source and formal evidence remain
in the run artifact when details are compacted.

## Report contents

| Report element | What the developer sees |
|---|---|
| Refutation | Property, counterexample input, failure sketch and relevant source |
| Verification | Property, retained assumptions and checked formal contract |
| Expandable details | Source context, model evidence and any model-checked candidate fix |
| Evidence links | Captured source and the run's full formal models and diagnostics |

## Annotated report examples

The comment header summarizes the whole review; P4 and P1 illustrate selected
properties. Numbered callouts explain each part; `...` marks shortened content.
Results concern translated models under stated assumptions, not source-code
correctness or confirmed source bugs.
Not every refutation includes a model-checked candidate fix.

![Annotated NFV comment: report-wide outcome counts, P4 inferred property, abstract counterexample and optional model-checked candidate fix with limits](images/nfv-report-refutation.png)

![P4 Details: postcondition and formal Dafny code excerpts](images/nfv-report-refutation-dafny.png)

![Annotated P1 verification: intended property, verified model outcome, quoted intention, assumptions, environment models and complete checked postcondition](images/nfv-report-verification.png)

**Installation:** [Onboarding](ONBOARDING.md).
Installation and upgrades default to the latest published stable NFV release,
resolved once to an immutable commit SHA.

NFV releases are public and need no separate download credential. Inference uses
the configured Copilot PAT or explicitly approved organization billing; client
repository access and publication use the job-scoped Actions token.

The workflow sources and generated locks use gh-aw **v1.2.2**. The reusable
workers keep threat detection enabled without creating detection tracking
issues; their diagnostics remain in Actions. Compiler maintenance is described
in the [maintainer guide](MAINTAINER.md#installer-and-workflow-maintenance).

The workflows must exist in the target branch/PR merge ref; installing NFV does
not add them to older branches.

<a id="upgrade-an-existing-installation"></a>

**More:** [Configuration](REFERENCE.md#configure-github-agentic-workflows),
[upgrades](ONBOARDING.md#upgrade-an-existing-installation), and
[configuration reference](REFERENCE.md).
For expired tokens and other common problems, see the [FAQ](FAQ.md).

Maintainers: see the [maintenance and local CLI guide](MAINTAINER.md).
The independent [micro-benchmark](MAINTAINER.md#nightly-nfv-micro-bench) does not
run in client repositories; its Discussion dashboard receives append-only
snapshot comments. Its [leaderboard and README statistics card](MAINTAINER.md#leaderboard-and-readme-statistics-card-github-pages)
refresh from persistent archives after each nightly Actions run, without per-run
commits or additional inference. New-tool submissions are not currently open;
see [scoring and integration constraints](../paper/LEADERBOARD.md).

The separate [manual Lean micro-benchmark](../README.md#manual-github-actions-benchmark)
evaluates the core Lean backend with verification first, then refutation using
the same frozen model. Isolated verification/refutation stages remain available.
Its standard and extended search profiles record their exact budgets in each
run's configuration; pilots use the same cases across profiles, with a ten-entry
paired option for balanced reference/mutant comparisons.
It does not change the nightly benchmark dashboard.

## Choose a review backend

Set repository variable **`NFV_BACKEND=lean`** to use Lean, or `dafny` to use
Dafny. Unset means Dafny. The installed reviewer automatically provisions the
selected pinned verifier; no workflow edits or additional inference credentials
are needed. See [configuration](REFERENCE.md) and [onboarding](ONBOARDING.md).

Dafny 4.11.0 / Z3 4.12.1 uses SMT-based automation, annotation-only proof repair,
assumption minimization and optional checked simplification/candidate-fix searches.
Lean 4.19.0 uses bundled Std and kernel-checked tactic proofs, with axiom inspection;
no Mathlib, `sorry`, extra axioms, unsafe/partial definitions or native evaluation.
Both verify first, then try refutation on the **same frozen complete model**.
Neither falls back to the other backend or treats proof failure as correctness.

Lean verification also proves a nonempty input domain. Refutation proves the
negation of the complete goal and separately checks that the displayed concrete
input satisfies the frozen domain and violates the whole property. Its evidence
retains native `.lean` models, proofs, diagnostics and hashes; report rendering
and presentation refresh never rerun proofs. All assumptions stay frozen.
Optional shorter-property and candidate-fix follow-ups are currently Dafny-only.

The maintainer-only [nightly micro-benchmark](MAINTAINER.md#nightly-nfv-micro-bench)
uses the same reviewer engine with either backend. Its dispatch `backend` input
defaults to `dafny`; scheduled runs use `NFV_BENCH_BACKEND` (unset means `dafny`),
independently of the PR reviewer's `NFV_BACKEND`.

The Lean review value interface supports `Int`, `Nat`, `Bool` and lists of these.
Source types, exceptional behavior and obligations must still be modeled faithfully:
silently narrowing dynamic inputs or satisfying success properties only by matching
exceptions is not valid. Unsupported semantics produce model-validation failures.
This prototype does not guarantee equal coverage or proof-search success across backends.
