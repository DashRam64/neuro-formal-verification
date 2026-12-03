<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# NFV PR reviewer maintainer guide

For developers and maintainers working on NFV or running its CLI locally.
Installing NFV in a repository? Use [onboarding](ONBOARDING.md) instead.
Repository variables and secrets are in [configuration](REFERENCE.md).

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

Use **gh-aw v1.2.2** for this checkout's workflows. Client installation uses
the compiler pinned in the selected release, not this development version.
After editing either workflow, compile it and retain the
source, compiled lock and changed package/action records under `.github/aw/`:

```text
gh aw compile nfv-source-context nfv-pr-review --approve
```

For compiler migrations, review upstream breaking changes first, then use
`gh aw upgrade --no-agent --no-mcp --no-skill --no-actions --approve` to preserve
shared agent assets and existing action pins. Recompile all three agentic
workflows with `gh aw compile --strict --approve`, including the benchmark
worker. Keep the installer, package minimum version and setup guidance aligned.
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

The [local NFV skill](../.github/skills/nfv-local/SKILL.md) wraps the existing
review and benchmark engine without requiring GitHub Actions. Install from a
trusted NFV release containing the local CLI, not from the inspected repository:

Developers can [install and invoke it from their own repository](#use-the-dockerized-skill-from-your-repository)
without maintaining an NFV source checkout.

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

For a developer, the working directory is the existing `OWNER/REPO` checkout.
This procedure applies to any `github.com/OWNER/REPO` repository.
The skill and trusted launcher live in personal directories; only the
dependency container contains Dafny, Z3 and the inference SDK. The inspected
repository is never mounted, checked out at the PR head, imported or executed.
You do not need to clone NFV or add its packages to your project's environment.

Use Bash on Linux or WSL, with Python 3.11+ and venv support, Git, GitHub CLI,
Copilot CLI and a running Docker daemon with Linux amd64 container support.
Check these in the same terminal from which you launch Copilot:

```bash
python3 --version
git --version
gh auth status
copilot --version
docker info
```

Authenticate GitHub CLI with `gh auth login` if necessary. Do not run Copilot
as root. Docker access is required for the launcher, not just image builds;
the Docker group grants effectively root-level access and requires approval
on managed machines. In WSL, use a Linux virtualenv rather than a Windows one.
Paste commands without Markdown code-fence lines.

**Choose a trusted revision.** Use the latest published stable NFV release that
contains `nfv-workflow local start --pr`, resolved once to a full commit SHA,
following [release selection](ONBOARDING.md#select-a-release). If no such release
exists, stop or explicitly authorize testing a maintainer-provided development
SHA. Never substitute the default branch tip. Replace `APPROVED_NFV_SHA` in the
following prompt with that exact 40-character SHA.

Start `copilot` from your own repository checkout and ask it:

> Install the personal nfv-local skill and its Docker runtime from
> microsoft/neuro-formal-verification at APPROVED_NFV_SHA. Download that exact
> revision's `.github/skills/nfv-local/SKILL.md` and `workflow/MAINTAINER.md`.
> Install the skill under `~/.copilot/skills/nfv-local`; stop if an installation
> already exists rather than overwriting it. Keep the matching guide and an
> isolated launcher virtualenv under `~/.local/share/nfv/APPROVED_NFV_SHA`.
> Install both NFV packages from that revision, using only the workflow's
> `[local]` extra on the host. Build the Docker image from the same pinned remote
> Git context, tagged `nfv-local:APPROVED_NFV_SHA`. Check host and container
> `local start --help`. Do not clone NFV into my checkout, install my repository's
> dependencies, change repository files, start inference or publish anything.

The setup agent can use GitHub's read-only contents API to download the skill
and guide at the selected SHA. The launcher installation is:

```bash
NFV_SHA=APPROVED_NFV_SHA
NFV_HOME="$HOME/.local/share/nfv/$NFV_SHA"
python3 -m venv "$NFV_HOME/venv"
"$NFV_HOME/venv/bin/python" -m pip install \
  "neuro-formal-verification @ git+https://github.com/microsoft/neuro-formal-verification.git@$NFV_SHA" \
  "neuro-formal-verification-workflow[local] @ git+https://github.com/microsoft/neuro-formal-verification.git@$NFV_SHA#subdirectory=workflow"
docker build --platform linux/amd64 -t "nfv-local:$NFV_SHA" \
  "https://github.com/microsoft/neuro-formal-verification.git#$NFV_SHA"
```

These package installs and the image build download trusted NFV source
temporarily; they do not require a user-maintained NFV checkout. No prebuilt
registry image is assumed. Installation and image building do not run inference.
Keep the SHA-pinned launcher, skill, guide and image together when upgrading.

Restart Copilot so it discovers the skill. Before launching the new session,
configure `COPILOT_GITHUB_TOKEN` securely in its terminal environment for the
approved inference account; use `GH_TOKEN` for authenticated source API access.
Never paste tokens into agent chat, shell command arguments or files. Copilot
CLI sign-in or `gh auth login` alone does not configure these container
environment variables. Do not let the agent print or retrieve token values.
The Docker worker receives environment credentials, not your home directory.

Now ask Copilot, replacing the PR number, SHA and model:

> Use nfv-local to review https://github.com/OWNER/REPO/pull/NUMBER.
> Use the launcher at ~/.local/share/nfv/APPROVED_NFV_SHA/venv/bin/nfv-workflow,
> the matching guide at ~/.local/share/nfv/APPROVED_NFV_SHA/MAINTAINER.md,
> Docker image nfv-local:APPROVED_NFV_SHA and model APPROVED_MODEL.
> Keep runs under ~/.local/share/nfv/runs. Confirm the PR scope and billing
> account and obtain my explicit authorization before starting inference.
> Return the asynchronous run ID and keep the generated Markdown report local.
> Do not execute PR code or publish anything.

A target clone is not required for PR capture; the URL identifies the source.
The PR description, discussion and immutable comparison commit
messages supply intent; `--intent-file` can add explicit intent.

After authorizing the chosen scope and model, the underlying launch command is:

```bash
"$NFV_HOME/venv/bin/nfv-workflow" local --runs-dir "$HOME/.local/share/nfv/runs" \
  start --pr https://github.com/OWNER/REPO/pull/NUMBER \
  --runtime docker --image "nfv-local:$NFV_SHA" \
  --model APPROVED_MODEL --authorize-inference
```

The worker is detached. Later ask Copilot to check the recorded run ID or
retrieve its report; it must reuse the same launcher and runs directory, not
restart inference. No report is posted to GitHub automatically. Local compute
avoids Actions minutes, not Copilot inference charges.

### Add the skill to a coding agent

Installing the Python CLI does not install the agent skill, and copying the
skill does not install its runtime dependencies. Set up both from the same
trusted NFV revision. Until a stable release includes this feature, use an
explicitly approved development checkout for testing.

For GitHub Copilot, copy the complete `.github\skills\nfv-local` folder into
the target repository's `.github\skills` directory (project scope), or into
`$HOME\.copilot\skills` (personal scope across repositories). For example,
from the trusted NFV checkout, install a personal skill without overwriting
an existing installation:

```powershell
$nfv = (Get-Location).Path
$skills = Join-Path $HOME '.copilot\skills'
$target = Join-Path $skills 'nfv-local'
if (Test-Path -LiteralPath $target) {
  throw 'nfv-local is already installed; review it before replacing it.'
}
New-Item -ItemType Directory -Force -Path $skills | Out-Null
Copy-Item -LiteralPath (Join-Path $nfv '.github\skills\nfv-local') `
  -Destination $target -Recurse
```

For a project installation, set `$skills` to the target repository's absolute
`.github\skills` path instead. Commit the copied skill only if you intend to
share it with that repository's contributors. Other coding agents supporting
the Agent Skills standard may use `.agents\skills` or `.claude\skills`; follow
the agent's documented discovery location rather than assuming all hosts
support the same directories.
See [Copilot's supported skill locations](https://docs.github.com/en/copilot/concepts/customizations/agent-skills).

Open or restart the coding-agent session in the target repository so it can
discover `nfv-local`. Ensure the agent's execution environment can run
`nfv-workflow local --help` and `git --version`. Activating a virtual environment
in a separate user terminal does not necessarily activate it for the agent.
If necessary, give the agent the absolute path to the trusted environment's
`Scripts\nfv-workflow.exe` on Windows, or `bin\nfv-workflow` on Linux.
For copied skills, also provide the trusted checkout's absolute
`workflow\MAINTAINER.md` path: the skill's repository-relative documentation
link no longer points to NFV after copying. Keep that checkout available or
retrieve the guide from the same pinned NFV revision.

Invoke it by name in an agent prompt, for example:

> Use nfv-local to review the committed change from dev to HEAD. Intent:
> retries must not duplicate writes. Use my approved model and Docker runtime.
> Show the scope and billing requirements before starting; keep the report local.

For a developer starting in their own repository rather than an NFV checkout,
use the [Dockerized setup prompt](#use-the-dockerized-skill-from-your-repository).

The agent should load the skill, check prerequisites and obtain authorization,
then return an asynchronous run ID. A later request such as "Check the status
of NFV run RUN_ID" retrieves progress without restarting inference. Skill
discovery is not authorization to spend credits or publish results. Personal
skills and local runtime installations are not automatically available to
cloud agents; a cloud session needs its own setup and is not this local
compute experience.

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
