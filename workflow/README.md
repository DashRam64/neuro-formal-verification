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

## Choose a review backend

Set repository variable **`NFV_BACKEND`** to `dafny` (default when unset) or
`lean`. The installed workflow provisions the selected pinned verifier; neither
choice requires workflow edits or additional inference credentials.
Both use the same model and billing configuration. See
[onboarding](ONBOARDING.md) and [configuration](REFERENCE.md).

| Backend | Verifier | Proof repair | Optional refutation follow-ups |
|---|---|---|---|
| `dafny` (default) | Dafny 4.11.0 / Z3 4.12.1 | Annotation insertions | Checked simplification and model-checked candidate fixes |
| `lean` | Lean 4.19.0 / bundled Std | Tactics, with kernel/axiom checks | Not available; assumptions stay frozen |

Both verify the **complete property first**, then try witnessed refutation on
the **same frozen model**. Verification requires an input-domain check;
refutation requires a feasible, violating concrete counterexample. Native models,
proofs and diagnostics are retained as evidence. Rendering and presentation
refresh never rerun proofs. Neither backend silently falls back to the other.

Unsupported source semantics produce model-validation failures, not silently
narrowed input domains. The prototype does not guarantee equal coverage or
proof-search success across backends; see [backend constraints](REFERENCE.md#backend-constraints).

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

By default, verification gets up to five proof repairs before
refutation tries up to five distinct witnesses. Ten refutation repair rounds are
split evenly across those witness slots, with remainder rounds assigned to
earlier slots; each witness also gets an initial check. Proof repairs cannot
change the frozen model's computation, complete property or contracts, and each
new witness is checked independently. The PR reviewer and nightly runner share
these [configurable budgets](REFERENCE.md#repository-variables).
Both paths request 64,000 output tokens (including reasoning) at medium reasoning
effort, for every model and both backends, through the configured Copilot provider.
This is requested headroom, not a guarantee that a provider honors the cap.
The shared defaults remain 240 seconds per model call, 60 seconds per verifier
call and 1,800 seconds per property. Empty responses are terminal infrastructure
failures, not formal outcomes or unfinished work. They are not retried as
transient errors; remaining properties or benchmark entries still run.
Infrastructure failures retain evidence and make the workflow unsuccessful.
One `NFV_REVIEW_BUDGETS` repository JSON variable can set the same repair, witness
and timeout limits for both backends and the benchmark; each run freezes its
resolved configuration. Lean uses tactic-only proof repairs, with the separate
input-domain/witness checks included in the corresponding stage's allowance.
An explicitly approved higher-budget Opus or GPT-5.6 Lean benchmark can use the
[extended profile](MAINTAINER.md#shared-budget-calibration); its result appears in
a supplementary section below the unchanged official default-budget leaderboard.
This does not change live reviewer variables or the default GPT budgets.
Syntax-repair limits are separate. Lean translation refusals use its existing
six-repair draft allowance rather than bypassing it. A refusal is feedback to
reconsider a faithful representation, never permission to narrow the documented
domain, weaken the property or invent missing semantics. An identical repeated
Lean refusal stops further draft calls rather than spending the remaining
allowance without new diagnostic information. Lean's checked value interface
supports integers, booleans, strings, nested lists, optional values, products
and tagged alternatives; concrete JSON witnesses use the same structure.
Representations must preserve relevant source semantics, including exceptions
and type distinctions. Both backends use the same source-language selection,
captured context and language-specific semantics guidance for C, C++, Java,
C#, Go, JavaScript, TypeScript, Python and Rust. Unsupported semantics still
fail explicitly; neither backend assumes Python semantics for another language.

Translation uses a bare-JSON stage protocol and backend-specific formal models.
Input domains must be justified by captured source/specifications and
disclosed, not inferred from desired proof outcomes. Frozen proof repairs return
only Dafny annotation insertions or Lean tactics; neither can change computation
or contracts. Lean can explicitly end an unsuccessful proof search as unproved;
this is not evidence for either conclusion. An unproved verification attempt
proceeds to independent witness and refutation checks. Malformed Lean JSON
consumes the current stage's existing draft, proof-repair or witness allowance,
with the response and diagnostic retained; it never reopens a frozen model
or grants extra calls.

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
    Refuted --> Report
    Refuted --> Followups["Optional Dafny follow-ups:<br/>checked simplification + candidate fix"]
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
For asynchronous local reviews or benchmarks without GitHub Actions, use the
[local NFV skill](../.github/skills/nfv-local/SKILL.md) and
[local runtime guide](MAINTAINER.md#local-skill-and-asynchronous-runs).
To review a PR by URL while staying in your own checkout, follow
[Dockerized skill setup for repository developers](MAINTAINER.md#use-the-dockerized-skill-from-your-repository).
No separate NFV checkout or webhook file is required; the trusted launcher and
dependency image are installed from one pinned NFV revision.
Local benchmarks support `--concurrency 1..8` isolated shard processes, with
sequential execution by default; higher concurrency requires explicit approval.
The image packages Dafny 4.11.0/Z3 4.12.1 and Lean 4.19.0/Std; local reviews
and benchmarks select their native pipeline with `--backend dafny` or
`--backend lean`.
See [adding the skill to a coding agent](MAINTAINER.md#add-the-skill-to-a-coding-agent)
for project/personal installation and invocation.
The independent [micro-benchmark](MAINTAINER.md#nightly-nfv-micro-bench) does not
run in client repositories; its Discussion dashboard receives append-only
snapshot comments. Its [README statistics card](MAINTAINER.md#readme-statistics-card-github-pages)
refreshes from persistent archives through GitHub Pages without per-run commits.
The public leaderboard and README card temporarily withhold Lean results until
PR 117 merges; archived evidence is preserved.
