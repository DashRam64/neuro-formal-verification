<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# NFV PR reviewer maintainer guide

For developers and maintainers working on NFV and its runtime.
To review a PR, choose [AW-based or Docker-based review](README.md#choose-how-to-review-a-pr).
Installing the AW reviewer in a repository? Use [onboarding](ONBOARDING.md).
Repository variables and secrets are in [configuration](REFERENCE.md).

## Connected NFV workflows

AW review, local review and the benchmark share the native PR-review engine,
but differ in input preparation and publication:

```mermaid
flowchart TD
  PR["PR event"] --> Admit["AW admission and immutable snapshot"]
  Admit --> Context["Reusable source-context AW"]
  Context --> Manifest["Bounded file/symbol manifest"]
  Manifest --> Capture["Recapture immutable source blobs"]
  Capture --> Extract["Extract whole intended properties"]

  Local["Local skill: change + intent or PR URL"] --> LocalCapture["Capture immutable source blobs"]
  Hints["Optional context manifest"] -.-> LocalCapture
  LocalCapture --> Extract

  Extract --> Engine["Shared PR-review engine"]
  Engine --> Freeze["Translate, validate and freeze model"]
  Freeze --> Verify["Native verification: Dafny or Lean"]
  Verify -->|proved| Proof["NFV proof"]
  Verify -->|not proved| Refute["Whole-property refutation + witness checks"]
  Refute --> Outcomes["NFV refutation or abstention"]
  Proof --> Evidence["Native evidence and deterministic report"]
  Outcomes --> Evidence
  Evidence --> AWPublish["AW review: publish PR comment"]
  Evidence --> LocalReport["Local review: Markdown report only"]

  Bench["Frozen 206-entry benchmark"] --> Blind["Label-blinded cases + supplied specifications"]
  Blind --> Shards["Isolated shard workers"]
  Shards --> Engine
  Evidence --> Revalidate["Benchmark: revalidate native evidence"]
  Revalidate --> Score["Score against withheld labels"]
  Score --> AWStats["AW benchmark: artifacts, archive and dashboard"]
  Score --> LocalStats["Docker/local benchmark: summary and retained evidence"]
```

Only the selected mode's output path runs. The benchmark skips PR intent
extraction and repository-context gathering; it uses supplied specifications.
Only AW review runs the dedicated source-context agent. Local review accepts
optional path/symbol hints, recaptured as immutable source rather than trusted
prose contracts. Both Docker and AW support native Dafny and Lean pipelines.
Operational failures are retained separately from formal model outcomes.
NFV proofs and refutations concern translated models under stated assumptions,
not source-correctness proofs or confirmed source bugs.

## Publish a release

Run **Publish NFV release** (`release.yml`) from the Actions tab with branch
**dev** selected. Both the original dispatcher and triggering actor must have
the repository's **admin** or **maintain** role. Plain write access, triage,
read access and unrecognized custom roles are denied. A read-only authorization
job checks current GitHub roles before the publishing job can receive
`contents: write`; publication checks them again. Role-lookup errors fail closed.
Repository name, immutable numeric ID and fork status are checked: this
workflow cannot publish from a fork, renamed copy or replacement repository.

Choose **patch**, **minor** or **major**. Before dispatching, complete the
[required release approvals and snapshot review](../CONTRIBUTING.md#before-publishing-a-release)
outside the workflow. CI and role authorization do not supply those approvals.

The workflow increments the highest published stable `vMAJOR.MINOR.PATCH`
release, ignoring drafts and prereleases. Patch increments the last component;
minor resets patch to zero; major resets minor and patch to zero. It publishes
a stable GitHub release with generated notes and marks it latest. It does not
change package-version metadata, client runtime pins or existing tags.

The exact `dev` commit captured at dispatch must have successful push CI from
`ci.yml`. Wait for that CI before dispatching. The workflow fails if `dev`
advances during preparation, CI is incomplete/unsuccessful, or the next tag
already exists. Tag creation is atomic: a competing tag creator makes the run
fail rather than reusing its tag. The workflow creates a draft release and
verifies the tag before public promotion. Configure tag rules to restrict
changes to release tags; the workflow itself never moves or deletes them.
Rerunning a workflow attempt is rejected before API access, including after an
ambiguous API failure. Inspect any retained tag/draft or published release and
reconcile its state before approving a fresh dispatch. No automatic cleanup or
publication retries occur. Release requests are serialized without cancelling
an active release.

These checks secure this workflow, not every route to GitHub's release API.
Repository administrators must protect `dev` and the release workflow
against unauthorized edits, and configure tag rules restricting release-tag
creation, updates and deletion to approved maintainers/automation. Otherwise a
user with write access could bypass the workflow using another workflow or
direct API calls. Changing repository-wide protections requires administrator
access; the release workflow does not grant itself that access or change them.
Fork execution is disabled here; this does not disable public repository forking.

Equivalent CLI dispatch:

```text
gh workflow run release.yml --repo microsoft/neuro-formal-verification --ref dev -f bump=patch
```

Replace `patch` with `minor` or `major` as needed. The run summary links the
published release and records its full source SHA. This workflow does not run
inference.

## Publish a container

After publishing a stable GitHub release, manually run **Publish NFV container**
(`publish-container.yml`) on **dev**, supplying its `vMAJOR.MINOR.PATCH` tag.
Release publication uses `GITHUB_TOKEN`, which does not automatically trigger
another release-event workflow; container publication is a separate dispatch:

```text
gh workflow run publish-container.yml --repo microsoft/neuro-formal-verification --ref dev -f release_tag=v0.2.0
```

Replace the example tag with the actual published release. Both original and
triggering actors must have admin/maintain roles. Forks, drafts, prereleases,
unrecognized roles and reruns are rejected. The tag is resolved to an immutable
SHA in `dev` history with successful push CI, then checked again before pushing.

An isolated read-only job builds the Linux amd64 image from that released
snapshot and smoke-tests Dafny, Lean and CLI help without network access or
inference credentials. A separate job loads the tested artifact and publishes
to `ghcr.io/microsoft/neuro-formal-verification/nfv-local`, using the job-scoped
token with `packages: write`. No PAT or inference token is needed. Version and
full `sha-<commit>` tags are published; no `latest` tag is maintained. Existing
tags are refused. Failures may leave a partial publication; inspect and
reconcile it manually rather than rerunning or overwriting images.

The run summary and `nfv-image-reference` artifact record the pullable digest,
with the release version and full source SHA in the summary. Clients must pin
that digest and use a matching launcher/skill revision. Digest and source labels
are provenance, not independent proof of source/image equivalence. Registry
tags can be changed by other package writers; restrict package write access.
An administrator may need to allow Actions package creation, grant this
repository access to an existing package, and set the package visibility to
**Public** after its first publication. Until then anonymous pulls will fail.
No package permissions or organization policies are changed by this workflow.

## Installer and workflow maintenance

The Linux-first [installer](install.py) needs Python 3.10+, Git and authenticated
`gh`. Its help lists bootstrap verification and post-merge activation options:

```text
python install.py --help
```

The installer defaults to the latest published stable release; `--release TAG`
selects an explicit stable release. `--ref` remains an explicit trusted-revision
override, not the default. Client setup follows the single
[release-selection policy](ONBOARDING.md#select-a-release), passing the resolved
SHA explicitly for compatibility with older released installers.
The installer reads the compiler pin as data from the selected immutable
release's installer; it never executes that captured source or falls back to
the development pin if it is unavailable or invalid.

Use pinned **gh-aw v1.4.5** for this checkout's PR workflows. This upstream
prerelease includes [per-invocation accounting](https://github.com/github/gh-aw/pull/80036):
skipped top-level and reusable agents count as confirmed zero, while executed
components with missing accounting remain conservative. Client installation uses
the compiler pinned in the selected release, not this development version.
After editing either workflow, compile it and retain the
source, compiled lock and changed package/action records under `.github/aw/`:

```text
gh aw compile nfv-source-context nfv-pr-review --approve
python workflow/install.py --harden-locks
```

The standard-library hardening step removes only v1.4.5's unused activation and
conclusion `id-token: write` grants, without granting OIDC to the reusable caller.
It checks the compiler/manifest, rejects authored identity features and remaining
OIDC consumers, validates both locks before writing, and is repeatable. Do not
hand-edit locks or omit this step on upgrade. The installer applies it before
committing. Both workflows keep CLI 1.0.103. The review driver uses the compiler's
Python SDK 1.0.16 harness, which shares protocol 3 with NFV's pinned Python SDK
1.0.4; the default Node SDK 2 harness requires incompatible protocol 4.
The driver removes the harness's `PYTHONPATH` before starting NFV's own Python
environment. NFV's SDK, verifier pins and model selection are unchanged.
Generated sandbox dependencies follow the pinned compiler.
The independent benchmark worker remains on gh-aw v1.2.2.

For compiler migrations, review upstream breaking changes first, then use
`gh aw upgrade --no-agent --no-mcp --no-skill --no-actions --approve` to preserve
shared agent assets and existing action pins. Recompile only the workflows
included in the migration, then apply their documented permission policy.
Keep the installer, package minimum version and setup guidance aligned.
Retain unrelated existing action-lock entries when reviewing generated changes.
Compare generated permissions and authentication, not only compilation results.
`admission` is compiler-owned; NFV's durable-attempt job is `nfv_admission`.
Reusable workers disable only detection tracking issues to avoid an issue-write
requirement in callers; detection and its handoff gates remain enabled.
The benchmark caller additionally grants `pull-requests: read` for generated
safe-output branch checks; both reusable callers need only `actions: read`.
Explicit safe-output timeouts retain 45 minutes
instead of the compiler's implicit 15-minute slim-runner default.
The compiler's daily-credit guardrail now accounts in AIC rather than effective
token estimates; configured credit thresholds and per-run budgets are unchanged.

The PR admission job checks the main daily-credit output before any checkout
or attempt reservation. The context budget-status job runs on eligible calls
and fails only its budget-blocked step; making that job budget-conditional would
skip the under-budget agent because custom jobs are agent prerequisites.
Budget failures say review was not performed and point to activation's recorded
versus estimated usage. A source-context block happens after reservation and
retains it. Budget settings and intentional ineligible/no-applicable-code skips
are unchanged; NFV remains advisory, not a required merge check.

Offline runtime regression checks can additionally exercise a trusted checkout
of the pinned gh-aw source: set `NFV_GH_AW_RUNTIME` to its `actions/setup/js`
directory, then run `python -m unittest discover -s workflow/tests -p test_install.py`.
This uses mocked Actions responses, no inference or hosted runs. It checks the
top-level plus reusable skipped-agent case and conservative missing accounting.

Maintainer invariants and sandbox guidance are in [AGENTS.md](../AGENTS.md);
agent setup guidance is in the [NFV skill](../.github/skills/nfv-pr-review/SKILL.md).

## Local commands and model configuration

Use a trusted NFV checkout at the intended immutable release, Python 3.11+,
an authenticated Copilot CLI, **Dafny 4.11.0 / Z3 4.12.1** or **Lean 4.19.0**, and the release's
`github-copilot-sdk==1.0.4`. From that checkout:

```powershell
python -m pip install ".[inference]" .\workflow
nfv-workflow --help
```

Collection reads PR source as immutable data; never check out or execute PR code.
The default collector rejects superseded snapshots; `--event-snapshot` explicitly
keeps the event's snapshot, as the installed workflows do.

```powershell
nfv-workflow collect --event event.json --out .nfv-work\bundle.json
```

The following extraction and analysis commands make **billable model calls**:

```powershell
$env:NFV_MODEL = "APPROVED_MODEL"
nfv-workflow extract --bundle .nfv-work\bundle.json --model $env:NFV_MODEL --out .nfv-work\properties.json
nfv-workflow run --bundle .nfv-work\bundle.json --properties .nfv-work\properties.json --model $env:NFV_MODEL --out .nfv-work\evidence
```

`run` and general `evaluate` accept `--syntax-rounds`, `--proof-rounds-verif`,
`--proof-rounds`, `--num-refut`,
`--verifier-timeout`, `--[no-]simplify-refutations` and `--[no-]check-fixes`.
`run` and general `evaluate` accept `--backend dafny|lean`; an explicit
option overrides `NFV_BACKEND`, and an unset variable defaults to Dafny. Local Lean
discovery uses `NFV_LEAN_PATH` or `PATH`; Actions installs the checksum-pinned
toolchain automatically. Proof repair appends tactics to the whole frozen model;
the two-repair cap is shared across verification, domain and witness/refutation
checks, with at most half allocated to the initial verification attempt.
All Lean models and kernel/axiom diagnostics are retained in native `.lean` evidence.
Optional shorter-property/candidate-fix searches remain Dafny-only.

`evaluate` collects fresh source and checks an AW submission; `check` is the
offline, restricted scalar path. Use each command's `--help` for arguments.

To refresh an accepted report's source presentation without rerunning proofs
or publishing, use this **billable** command:

```powershell
nfv-workflow present --report .\nfv-evidence\report.json `
  --bundle .\nfv-evidence\bundle.json --model APPROVED_MODEL `
  --evidence-url EVIDENCE_URL --out .\nfv-presentation
```

It writes separate hash-bound `presentation.json` and generated `comment.md`;
accepted evidence is unchanged. Never manually edit generated reports.
`presentation-transcript.json` retains raw responses, available usage and
validation diagnostics, including rejected JSON or mappings. The reviewer keeps
this transcript alongside its evidence too. Presentation remains one call per
finding, with no automatic repair calls or proof reruns; invalid output still
stops publication.

Publication of trusted local evidence is preview-only unless `--apply` is given:

```powershell
nfv-workflow publish --bundle .nfv-work\bundle.json `
  --report .nfv-work\evidence\report.json `
  --evidence-url EVIDENCE_URL --category General
```

Use a real uploaded artifact URL or immutable commit path. `publish` creates a
Discussion when applied; it is separate from the installed PR-comment reviewer.
`--repository OWNER/repo` chooses its destination. Saved `followups.json` and
`presentation.json` are read beside the report, or supplied with `--followups`
and `--presentation`; rendering does not rerun proofs.

## Local skill and asynchronous runs

User installation, coding-agent prompts and PR-review commands are in the
[Docker-based review guide](README.md#docker-based-review). The following
details cover runtime development and native execution from a trusted NFV
checkout, not the inspected repository:

```powershell
python -m pip install ".[inference]" "./workflow[local]"
nfv-workflow local --help
```

Native execution needs Dafny 4.11.0/bundled Z3 4.12.1 or Lean 4.19.0, and an authenticated
Copilot account with access to the explicitly selected model. Containers are
optional. The Linux amd64 dependency image includes Python, the pinned SDK,
Dafny/Z3, Lean 4.19.0 with bundled Std, and the trusted NFV packages; CBMC is
not needed by this reviewer. Lean is checksum-pinned and does not use Mathlib:

```powershell
docker build --platform linux/amd64 -t nfv-local:latest .
docker run --rm nfv-local:latest local --help
docker run --rm --entrypoint python nfv-local:latest -m nfv.shared.config
docker run --rm --entrypoint /opt/nfv-verifier/lean-4.19.0-linux/bin/lean nfv-local:latest --version
```

Local `--backend lean` selects the native Lean reviewer and benchmark pipeline,
retains its native Lean evidence and never falls back to Dafny.
`--backend dafny` remains the default; trusted `NFV_BACKEND` can supply the
default when the flag is omitted. Each run freezes the resolved backend in
`run.json`, so a later environment change cannot switch its verifier.
Existing run configurations without a backend remain Dafny.
Native Lean selection uses `NFV_LEAN_PATH` or PATH and validates Lean 4.19.0;
it does not require the Dafny/Z3 toolchain. Docker paths come from the image,
not the invoking shell's `NFV_LEAN_PATH`.

Build only from a trusted NFV revision. The image copies only runtime packages
and required licensing metadata, not datasets, retained results, tests or
credentials. The local-directory build context also excludes those files;
remote Git contexts can contain more files, so image contents use an explicit
copy allowlist independent of context filtering. The base image and
OS packages are not a fully reproducible dependency lock; the Dafny archive is
checksum-verified. Runtime image tags are resolved to image IDs before launch.
For container inference, securely set `COPILOT_GITHUB_TOKEN` in the host
environment and, when account/API lookup needs it, `GH_TOKEN`; pass environment
variable names, never token values in commands. Tokens are not saved in run
metadata. No home directory or inspected checkout is mounted into the worker.
Git and the trusted Python CLI still run on the host to capture the inputs.
Git must be an executable on the invoking terminal's `PATH`; an app-managed
Git available to the agent is not necessarily available in a user terminal.
Check with `python -c "import shutil; print(shutil.which('git'))"` and
`git --version`. If discovery prints `None`, install Git or add its executable
directory to that terminal's `PATH` before reviewing committed changes.
The Git-dependent offline tests skip when Git is unavailable; other tests
can still run, but those skips do not validate source capture.

### Use the Dockerized skill from your repository

See [Dockerized skill setup](README.md#use-the-dockerized-skill-from-your-repository)
and [reviewing a PR from a coding agent](README.md#review-a-pr-from-your-coding-agent)
in the user guide.

### Add the skill to a coding agent

See [coding-agent skill installation](README.md#add-the-skill-to-a-coding-agent)
for personal/project discovery and the matching pinned user guide.

### Runtime lifecycle and source capture

The following commands are **billable**. `--authorize-inference` records the
caller's explicit authorization; it is not a billing cap. Native compute avoids
Actions usage but does not provide free Copilot inference or organization billing.
From the repository being inspected:

```powershell
nfv-workflow local start --base dev --head HEAD `
  --intent-file .\intent.md --model APPROVED_MODEL --authorize-inference
```

Use `--runtime docker --image nfv-local:latest` for a detached container instead
of a detached native process. Only committed base/head trees are captured,
not staged, unstaged or untracked changes. A PR can instead use
`--pr https://github.com/OWNER/REPO/pull/NUMBER`, optionally with extra explicit
intent, without a target checkout or webhook file. The read-only API freezes
the initial base/head commits and PR description, then captures comparison
commits and source blobs at those immutable SHAs, even if the PR later changes.
Open (including draft) and merged PRs are supported, including fork PRs for
manual local review. Closed-unmerged PRs and non-`github.com` hosts fail
explicitly. The installed Actions workflow's fork/admission policy is unchanged.
`--event .\event.json` remains available for a saved PR event; choose only one
PR input or local base/head. Collection is inspection-only; no subject
dependencies, hooks, diff drivers, imports or tests are executed.
`--context-manifest` can name bounded additional paths/symbols recaptured from
the same immutable snapshot.

`start` returns JSON with a run ID, directory and log path. The default output
root is `.nfv-work\runs` under the invoking directory. Use the same directory
on later calls, or set `--runs-dir ABSOLUTE_PATH` before each subcommand:

```powershell
nfv-workflow local status RUN_ID
nfv-workflow local result RUN_ID
nfv-workflow local cancel RUN_ID
```

Workers continue after the conversation closes while the machine/runtime stays
running. `status` reports phases and failure diagnostics; `worker.log` includes
per-property progress. `result` requires a completed error-free report and
returns `evidence\comment.md`, generated by the PR's whole-property renderer
with local source/evidence references. It is not manually edited or published.
Input bundles are hash-bound; container input/config mounts are read-only.
Native evidence checkpoints remain incremental and writable.

Cancellation kills only the recorded worker process tree or its identified
container and preserves interrupted evidence. Native PID reuse is checked
against process creation time. An unexpected exit is failed, not completed.
The default wall-clock limit is six hours; `--timeout-seconds` sets an explicitly
authorized run budget. Repair limits are at most six syntax and ten proof
rounds; verifier/property timeouts are configurable. There is no automatic
resume or notification integration. Retained containers and run directories
are not deleted automatically; stop/retrieve first and remove only the
specific finished run/container you intend to clean up.

### Local nfv-micro-bench

Use the frozen dataset from the trusted NFV revision and its exact release SHA:

```powershell
nfv-workflow local start --benchmark --backend dafny `
  --dataset TRUSTED_NFV_CHECKOUT\paper\data\nl2post_safe.json `
  --release-sha TRUSTED_NFV_SHA --entries 5 `
  --model APPROVED_MODEL --authorize-inference
```

Five random entries are the default pilot; `--entries 206` requests a full sweep
and needs explicit approval and an appropriate wall-clock budget. Local shards
run sequentially by default; `--concurrency 8` permits up to eight simultaneous
shards inside the same container (or native worker). Each shard runs its cases
sequentially in a separate process, isolating model sessions, environment and
evidence. Concurrency accepts 1 through 8 and applies only to benchmarks; agree
on the concurrency before starting billable inference. It can reduce wall-clock
time but increases simultaneous memory/CPU use and may encounter inference rate
limits. Fatal shard failures stop the other active shards without retrying.
Per-shard logs are in `benchmark-evidence\SHARD\worker.log`; status records
the active shards and completed-shard count. The wall-clock deadline and
cancellation cover the entire worker process tree. All shards use
the nightly benchmark's label-blinded supplied
properties, native acceptance revalidation and scoring. Labels are excluded
from model requests. This is the PR-review benchmark, not the paper runner;
context collection, minimization and optional fix follow-ups remain disabled.
Recognized internal Dafny/Boogie argument, invalid-operation and null-reference
exceptions are isolated to the current property: the entry records a
model-validation failure and an abstention with `failure_kind: verifier_crash`,
then the sweep continues without retrying that entry. Native diagnostics are
retained and summaries show the crash count. These are not proofs or refutations.
Missing tools, invalid invocation, inference/authentication failures and other
recognized infrastructure failures are recorded separately from model outcomes
and do not prevent later benchmark entries from running. Complete sweeps with
infrastructure failures remain visibly degraded, not successful formal verdicts.
Invalid configuration, checkpoint I/O failures and corrupt evidence still stop
the worker and retain a partial summary when it can be validated.
Use `--backend dafny` or `--backend lean` for the corresponding native reviewer
and acceptance checks. Both verifier toolchains are packaged in the image.
The manifest freezes the backend, budgets and inference settings; workers and
summary validation reject mismatched evidence. CBMC remains paper-only.

The final output is `summary\report.md`, `summary\summary.json` and
`benchmark-evidence\` with the native models/checkpoints. Errors retain a partial
summary when native evidence can be validated. Interrupted/cancelled runs
cannot be returned as completed results. Proxy AI-credit accounting is not
available locally. Reports separately sum per-response SDK credit usage when
every recorded response supplies it, accepting integer or floating-point
nano-credit values. Missing or invalid values remain unavailable, not zero.
Recorded model usage is not an invoice or a monetary cap.
No GitHub publication or nightly dashboard update occurs.

An NFV checkout is not required: ask the setup agent to download the unchanged
`paper/data/nl2post_safe.json` from the approved NFV SHA through GitHub's
read-only contents API into `~/.local/share/nfv/APPROVED_NFV_SHA/dataset.json`.
The dependency image deliberately excludes this dataset. For Docker, add
`--runtime docker --image nfv-local:APPROVED_NFV_SHA` and use that downloaded
file for `--dataset`, with the same approved SHA for `--release-sha`.
Ask the skill to prepare a five-entry pilot, confirm the model and billing
account, and obtain explicit inference authorization before starting.
## Core-runner experiments

The research runner is separate from the PR-reviewer engine. For either backend,
install the inference dependency with `python -m pip install ".[inference]"`,
then materialize benchmark sources with `python -m paper.prepare`. Install the
selected verifier on `PATH`, or set `NFV_DAFNY_PATH` / `NFV_Z3_PATH` for Dafny
4.11.0 / Z3 4.12.1, or `NFV_LEAN_PATH` for Lean 4.19.0.

These commands make billable model calls; use an approved model and fresh output
files:

```text
python -m nfv.run --backend dafny --phase unbounded --model MODEL --limit 1 --out paper/new-results/dafny-verify.jsonl --no-log
python -m nfv.run --backend lean --phase unbounded --model MODEL --limit 1 --out paper/new-results/lean-verify.jsonl --no-log
```

For either backend, `--phase refute` runs isolated refutation; use a separate
output file. The core Lean `--phase both` path verifies first, then refutes the
same frozen model if needed; it does not use the reviewer's additional
domain/witness protocol. Core Dafny experiments use their own phase/search policy.
Core and reviewer measurements are not interchangeable. Core proof repair is
capped at two rounds; the reviewer defaults to five verification repairs and ten
refutation repairs across five witnesses for either backend. Unsuccessful proofs
abstain.
See the [paper artifact](../paper/README.md) for reproduction instructions.

### Manual diagnostic workflow

The [manual core Lean workflow](../.github/workflows/nfv-lean-bench.yml) is a
maintainer diagnostic, not part of client installation or the nightly reviewer
benchmark. It runs only on explicit dispatch using the selected NFV revision,
checksum-pinned Lean 4.19.0 and personal-credit inference through
`COPILOT_GITHUB_TOKEN`; source checkout uses the job-scoped Actions token.
An approved run can be dispatched with:

```text
gh workflow run nfv-lean-bench.yml --repo microsoft/neuro-formal-verification --ref dev -f entries=206 -f phase=both
```

`entries=5` selects a deterministic random pilot; `entries=10` selects five
reference/mutant pairs. `phase=both` is ordered verification/refutation;
`unbounded` and `refute` isolate either stage.
The `standard` profile uses one translation attempt, three syntax rounds, two
proof-repair rounds and 60 cumulative verifier seconds per stage; `extended`
uses two attempts, six syntax rounds, two proof-repair rounds and 300 seconds.
Translation attempts stop after the first validated model. Both profiles default
to concurrency four (`1` through `24`) and 120 seconds per verifier call.
`llm_timeout` separately bounds model responses (default 600, maximum 3600 seconds).
Dispatching spends credits with no monetary cap.

Run artifacts retain inputs, configuration, checksums, verifier version, license
notices, raw proof evidence, usage logs and scored summaries for 30 days.
Partial runs remain unsuccessful and count unevaluated entries as abstentions.
Saved, validated JSONL can be continued with `nfv.lean_benchmark evaluate --resume`
without re-evaluating completed entries. Results are not imported into the
PR-reviewer leaderboard. Keep development run logs in Actions artifacts or
local ignored storage, not a backend-specific results directory in the source tree.

## Nightly nfv-micro-bench

For NFV maintainers operating the benchmark in this repository or a maintained
NFV fork, **not client repositories**. It checks all 206 frozen entries using
the PR review engine with supplied specifications, not PR-intent extraction or
the paper pipeline. Benchmark source is text, never executed; the dataset and
retained paper results are unchanged.

### Configure and dispatch

Merge the benchmark workflows to the host's actual default branch for cron.
Scheduled runs resolve trusted `dev` once per sweep; manual runs use the selected
workflow revision. Runs record that immutable SHA, dataset checksum, selected
model, backend and existing repair/time budgets. Benchmark model/backend selection
is separate from the PR reviewer's `NFV_MODEL` and `NFV_BACKEND`.

Manual dispatch defaults to **Dafny** and selects `backend=dafny` or
`backend=lean`. Scheduled runs cover **both backends**, using `gpt-5.6-sol`
and all 206 entries for each; the cron time determines the backend.
The repository variable `NFV_BENCH_BACKEND` does not select scheduled backends.
Trusted setup installs only the selected pinned verifier: Dafny 4.11.0 with its
bundled Z3, or Lean 4.19.0 with bundled Std. The selected backend is frozen in the
prepared manifests, checked before each worker starts and revalidated against
native evidence during publication. Unsupported values fail without fallback.

Use the personal-credit `COPILOT_GITHUB_TOKEN` PAT. Source checkout and repository
API operations use the job-scoped `GITHUB_TOKEN`; no release credential is needed.
Enable Discussions and set `NFV_DISCUSSION_CATEGORY`
to an existing category (default `General`). Only the publisher's job-scoped
`GITHUB_TOKEN` publishes by adding Discussions and comments, never editing them.
No separate publication credential is needed. Missing credentials/category or
oversized budgets fail preflight before model calls.

Set **`NFV_BENCH_ENABLED=true`** to opt in. Both scheduled and manual sweeps
require it. The schedules are **08:17 UTC daily** (Dafny) and
**09:17 UTC daily** (Lean), both using `gpt-5.6-sol` and the standard shared
repository repair/time budgets. Opus, GPT-6.2 and extended-budget sweeps are
manual-only and require separate authorization. Dispatch defaults to
`claude-opus-5.5` and all 206 entries. A billable five-entry random pilot uses:

```text
gh workflow run nfv-micro-bench.yml --ref dev -f entries=5 -f model=claude-opus-5.5 -f backend=dafny --repo OWNER/REPO
```

Use `-f backend=lean` for a separately approved Lean pilot. Selecting a backend
does not authorize inference or enable the existing schedule.
For model/backend comparisons, pass the same `-f sample_seed=IDENTIFIER` with `entries=5`
on each dispatch and select `-f model=APPROVED_MODEL`. Seeded pilots rank entry
identities by a stable hash, never labels, and record the seed in run metadata;
the seed and labels do not reach inference. Empty seeds preserve random pilots;
full sweeps reject a seed. Use one fixed sample chosen before reading results.

#### Shared budget calibration

Calibrate Dafny and Lean with the same model, immutable NFV revision, sample and
`NFV_REVIEW_BUDGETS`; change one budget dimension at a time. Fix unsupported
representations and translation refusals before increasing proof budgets:
extra proof repairs cannot rescue a draft that never reaches a verifier.
Lean supports strings and bounded nested lists, optional values, products and
tagged alternatives without changing the frozen-model or kernel-proof checks.
Explicit refusals share its draft allowance; an identical repeated refusal
stops rather than spending the remaining allowance on the same diagnostic.
Distinguish these from malformed proof or witness JSON after model freezing.
Lean retains format diagnostics and charges retries to that stage's existing
allowance. An explicit unproved response ends only the current proof search;
it cannot substitute for kernel-checked verification, domain or witness evidence.
Prefer faithful transparent sequence encodings when opaque string operations
need lemmas outside bundled Std; preserve the source language's Unicode or
code-unit semantics rather than introducing an unsupported ASCII restriction.

An efficiency candidate retains the default repair, verifier-call and
per-property ceilings but uses two witness candidates, allocating five of the
ten refutation repairs to each. A 480-second model timeout leaves room for slow
responses without the historical core profile's 1,200-second allowance:

```json
{"syntax_rounds":6,"proof_rounds_verif":5,"proof_rounds":10,"num_refut":2,"verifier_timeout":60,"model_timeout":480,"entry_seconds":1800}
```

This is a calibration candidate, **not the default or a demonstrated optimum**.
The benchmark still disables assumption minimization. A larger per-witness
allowance can help a proof without increasing the total repair ceiling, while
fewer witness proposals reduce possible model calls. Compare witness allocation
and model timeout separately against the default five-witness, 240-second
profile using approved, identically seeded pilots before combining them.
Manual dispatch accepts this JSON in `review_budgets` for that run only; empty
input preserves repository configuration, and schedules always use repository
settings. Preparation validates and freezes the resolved limits before inference;
workers use the frozen manifest. Calibration does not require changing live
reviewer variables or other queued runs.
Keep both backends on the same candidate; do not special-case benchmark entries
or change source/domain fidelity to improve scores. Only completed paired
206-entry native runs establish F1, accuracy, precision, coverage and total AIC
for a proposed common profile. Inspect inference and threat-detection credits
separately, retain unsuccessful calls, and do not infer dollar savings from
repair-call counts. Pilots and historical core-runner results cannot establish
native full-run quality or change leaderboard eligibility.

The supplementary extended-budget Lean bucket for Opus 5.5 and GPT-5.6 appears
below the official matched-budget leaderboard and uses this native reviewer profile:

```json
{"syntax_rounds":12,"proof_rounds_verif":12,"proof_rounds":12,"num_refut":1,"verifier_timeout":120,"model_timeout":1200,"entry_seconds":9000}
```

Pass it as `review_budgets` for an explicitly approved Opus or GPT-5.6 Lean sweep.
The default-budget GPT and Dafny/Lean rankings remain unchanged. This profile
approximates the larger allowances of the historical core Lean experiment;
it does not reproduce that protocol's independent translation attempts or
cumulative per-stage verifier accounting. Twelve refutation repairs target one
fixed witness. It preserves native whole-model, domain and witness checks.
The historical expense is not a forecast or spending cap for a new native run.

Pilots report a denominator of five, not full-dataset accuracy. A default full sweep
uses 26 shards of at most eight entries, with up to ten active six-hour workers.
Longer entry allowances automatically reduce the shard size, frozen in the run
manifest, to fit 330 minutes of entry and verifier allowances per worker.
The extended profile uses 103 two-entry shards; a single entry that cannot fit
is rejected before inference. More shards add setup and threat-detection costs.
The two daily sweeps can consume substantial personal credits; there is
**no monetary cap**. Non-cancelling concurrency serializes overlapping sweeps.
`queue: max` retains up to 100 pending runs instead of replacing an earlier
queued run. A full queue still rejects additional runs visibly in Actions.
Preparation requires GitHub Actions to be operational on GitHub Status, but
cannot prevent later outages. No flag or secret is enabled by adding workflow files.

### Results, billing and evidence

Accepted verification predicts **correct**, accepted witnessed refutation
predicts **incorrect**, otherwise **abstain**. Existing proof/model-validation
and input-domain checks apply. Labels and identifying provenance are withheld
from model requests. Exhausted annotation repairs abstain; provider/verifier
infrastructure failures are recorded separately and do not stop later entries.
They are neither formal outcomes nor abstentions. This benchmark omits presentation
inference, repository-context collection and optional minimization/fix follow-ups.

The publisher revalidates native Dafny or Lean evidence before scoring label-matching decisive
predictions (accuracy) and decisive predictions (coverage) over all 206 entries.
**Precision** means accuracy among decisive results, or **N/A** if none, not
incorrect-class precision. Unevaluated entries stay in the denominator;
interrupted sweeps publish **PARTIAL** statistics and remain unsuccessful.
A sweep is complete once every entry has a native outcome or a terminal
infrastructure failure. Statistics distinguish attempted entries, evaluated
native outcomes, infrastructure failures and entries not evaluated. Infrastructure
failures stay in the full accuracy/coverage/F1 denominator, but are excluded from
decisive accuracy. Complete sweeps with infrastructure failures remain visibly
unsuccessful in Actions after statistics and evidence have been archived.
Transient model-service errors get at most four transport attempts with the same
request and timeout; they do not consume additional proof-repair rounds. An
empty-response error alone is not considered transient: a provider can bill its
entire output-token allowance without returning a choice. Such errors fail
immediately rather than repeating the paid request or becoming a property outcome.
Both backends and every model request 64,000 output tokens, including reasoning,
with medium reasoning effort through the unchanged configured Copilot provider;
the run records this request policy separately from repair/time budgets.
The requested cap does not guarantee equivalent provider-side output limits.
Structural failures and interruptions still leave a genuinely incomplete sweep.
Completed checkpoints are retained, but workers do not resume
them automatically. With explicit approval for the exact unfinished count,
dispatch with `resume_run_id=<original-run-id>` and `resume_entries=<count>`,
the original model/backend, and empty `review_budgets` and `sample_seed`.
Preparation revalidates the original Actions-owned inputs and native evidence
before spending credits. Only unfinished entries run; completed abstentions
and terminal infrastructure failures also remain fixed.
The reviewer release, properties and budgets stay frozen,
while a separate pinned selector handles continuation orchestration.
The new run retains provenance, original failures, unchanged completed reports,
and combined original/retry usage ledgers. Interrupted continuations remain
partial. Another continuation or sweep requires approval; this path accepts an
original run, not an already continued run.
Model-conditional verdicts are not source-correctness claims; original dataset
labels are not independently proved facts. Lean verification requires its frozen
whole-goal proof and a separate nonempty input-domain proof; refutation requires
the whole negation and a feasible, violating concrete witness proof.

Reports retain confusion counts, abstentions, failures, timestamps, model,
backend, release SHA and evidence links. **AI credits (AIC)** sum per-response proxy
ledger credits, including failed attempts, separately for inference and threat
detection and combined. Missing accounting is unavailable, not zero; malformed
usage fails. Recorded credits are not an invoice.

To add accounting to a previously published completed run without inference or
changing predictions, acceptance or completion:

```text
python -m nfv_workflow.benchmark account --summary <saved-summary.json> --usage <downloaded-usage-artifacts> --out <accounting-directory>
```

Usage accounting accepts named `*-usage` artifact directories or the flattened
contents produced when `download-artifact` matches exactly one artifact.
Do not mix these layouts in one accounting directory.

Workers checkpoint after each entry. Evidence uploads get two bounded attempts;
the trusted publisher can recover a matching native checkpoint from the main
agent artifact. Recovered shards are identified and never double-counted.
Missing or mismatched evidence fails visibly; upload retries do not rerun inference.
Prepared inputs/native evidence last **seven days**, statistics **30 days**.
Download needed artifacts before expiry. Hashes bind artifacts, not semantic
correspondence or authorship.

### Dashboard and historical archives

The **Nightly nfv-micro-bench evaluation dashboard** Discussion receives generated
dashboard snapshots as new comments. Read its **newest snapshot comment**, not
the original post, for the latest completed full run and recent runs, with metrics,
AIC, model, UTC date, exact NFV commit and evidence links.
Pin the Discussion manually through GitHub's Discussion menu.

Dashboard and site tables expose the backend separately from the inference model;
legacy records without a backend field are Dafny. An Actions publisher can append
a refreshed snapshot from existing archives with
`python -m nfv_workflow.benchmark dashboard --repository OWNER/REPO`.
This does not rerun inference or modify historical comments. Only native reviewer
evidence enters as `NFV`; separate core-runner experiments are not imported.
Pilots, partial/failed scored sweeps and historical backfills cannot displace
newer completed full runs. Failures before preparation remain in Actions.

Monthly **Nightly nfv-micro-bench evaluation archive - Month Year** Discussions
retain immutable statistics comments per Actions run/attempt independently of
artifact expiry.
Archives are written before the dashboard and indexed across years; existing
per-run reports remain unchanged legacy history. Months/order use the Actions
run creation time in **UTC**, not publication/retry time.

Existing titles, original posts and earlier comments are never edited, including
custom or pinned titles. Keep hidden markers: they identify the trusted bot's
dashboard/archive records. Exact publication replays reuse existing comments.
Different attempts or changed statistics append new comments, identified by
run/attempt and a statistics digest; rescoring clock changes alone reuse the
original statistics. Dashboard snapshots show one selected result per run:
the newest successful attempt, or the newest attempt if none succeeded.
An older or incomplete retry cannot downgrade success. Within an attempt, the
newest changed statistics are selected, and replaying an earlier snapshot cannot
replace them. Months remain bound to the original run across retries.
Duplicate snapshot identities or incomplete pagination fail.
Non-cancelling coordinator concurrency serializes publication. A failed
publication may already have written the archive: **retry only publication**
while evidence is available, not paid inference. Retrying a failed worker
reruns that shard; there is no automatic best-of search.

### Leaderboard and README statistics card (GitHub Pages)

The root README links a deterministic SVG to the dashboard and the
[leaderboard](https://microsoft.github.io/neuro-formal-verification/). The separate
`nfv-benchmark-pages.yml` workflow reads the same validated, Actions-owned monthly
archives. The README card uses the dashboard's latest completed full 206-entry
run selection; the leaderboard selects best historical completed full results.
It publishes `index.html`, `leaderboard.json` and the existing `benchmark.svg`
in one Pages artifact. Each tool/backend/model's highest-F1 completed full run
or successful attempt enters the ranking, with coverage then recency breaking ties.
Its date, NFV commit and budgets remain visible. The page and downloadable data have
no run-history listing; older runs remain in Actions and Discussion archives.
Pilots and partial failures cannot downgrade completed full results.
The table ranks by F1 using agreement as recall and decisive accuracy as
precision. Raw verdict counts stay in the downloadable data; estimated USD
cost uses 100 AIC per dollar. Only one selected result per configuration is listed.
Missing or invalid archived statistics fail the build without deploying.
It makes no inference calls, needs no PAT, edits no Discussions and pushes no
repository changes. Archive statistics survive evidence-artifact expiry.
The native Dafny/Lean PR-review track is model-conditional, not a certificate of
whole-source equivalence or original-domain coverage. Lean records identify the
native reviewer evidence protocol; relabeling core-runner experiments is invalid.
Pages reads the persistent native statistics archives and has no dependency on
local development-run bundles. Completed native Lean runs enter through the same
archive validation and selection path as Dafny.
Both backends must record the same complete reviewer budget: six syntax repairs,
five verification repairs, ten refutation repairs across five witness candidates,
60 seconds per verifier call, 240 seconds per model call and 1,800 seconds per
program, with assumption minimization disabled. Missing or different budgets are
ineligible for both the table and README card; their archives remain unchanged.
The Pages command temporarily withholds Lean from HTML, downloadable JSON and
the README card with `--hold-backend-until-merged lean=117`. It reads this
repository's PR merge status through the GitHub API on every build; closed but
unmerged PRs retain the hold, and inaccessible or invalid status fails the build.
Once PR 117 merges, the next refresh restores normally eligible Lean results.
Archives, reports and statistics are never edited by a publication hold.
Other backends require checker integration, not just a metadata label. See
[scoring and integration constraints](../paper/LEADERBOARD.md). New-tool submissions
are not currently open.

For `microsoft/neuro-formal-verification`, a repository administrator must enable
**Settings > Pages > Build and deployment > Source: GitHub Actions**. The existing
`github-pages` environment permits the `dev` branch; preserve that restriction
and any required approvals. Organization Actions/Pages policy must permit Pages,
the pinned official upload/deploy actions, and deployment-job `pages: write` /
`id-token: write`. A maintainer account without admin access cannot enable the
Pages resource; resolve policy blocks with an administrator, not another token
or a broader environment.

Before enabling, confirm no other workflow/site owns Pages: a deployment replaces
the entire site, not just one file. This workflow owns the leaderboard and card;
integrate other content into its artifact before sharing that site. After merging
to `dev` and configuring Pages, activate and bootstrap without inference:

```text
gh variable set NFV_BENCH_PAGES_ENABLED --body true --repo microsoft/neuro-formal-verification
gh workflow run nfv-benchmark-pages.yml --ref dev --repo microsoft/neuro-formal-verification
gh run list --workflow nfv-benchmark-pages.yml --repo microsoft/neuro-formal-verification --limit 5
gh api repos/microsoft/neuro-formal-verification/pages --jq .html_url
curl --fail https://microsoft.github.io/neuro-formal-verification/benchmark.svg
```

Each benchmark workflow completion on `dev` refreshes the site, including failed
runs with archived partial statistics. Failures before archival remain visible
in Actions; they do not erase the last completed full result. Every push to
`dev`, including the hold's release PR merge, also refreshes it. Manual dispatch
rebuilds from persistent archives and does not restart a benchmark. GitHub caching can delay
visible updates.
To stop future deployments, set `NFV_BENCH_PAGES_ENABLED=false`; the last deployed
card remains available until an administrator disables the site.
