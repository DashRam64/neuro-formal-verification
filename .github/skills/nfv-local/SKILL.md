---
name: nfv-local
description: Run NFV locally on a committed change with explicit intent, a PR snapshot, or the nfv-micro-bench benchmark. Start asynchronous native or container workers, inspect status, retrieve local Markdown reports and cancel runs without GitHub Actions or automatic publication.
---

<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# Local NFV

Use the trusted `nfv-workflow local` CLI, not an agent-authored proof pipeline.
The local runtime uses the PR review engine: whole-property intent extraction,
model-validation, native Dafny or Lean verification followed by witnessed model refutation.
Results are conditional MODEL refutations or model-conditional proofs, never
confirmed source bugs or source-correctness claims.

User-facing commands and dependency setup are in
[the Docker-based review guide](../../../workflow/README.md#docker-based-review).
If this skill is copied into another repository, read that guide from the same
trusted NFV revision as the installed runtime. Never install dependencies from
the repository being inspected.

## Before starting

1. Confirm the requested mode: committed base/head change plus explicit intent,
   a GitHub PR URL or existing PR event snapshot, or the frozen benchmark. Committed changes
   exclude staged, unstaged and untracked files; do not claim otherwise.
2. Use a trusted NFV release containing this CLI. Follow NFV's stable-release
   selection policy, pinning the exact release SHA. A development checkout is
   only for explicitly authorized maintainer testing; never silently substitute
   a branch tip for a published release.
3. Recommend `gpt-5.6-sol` unless the user selects another model, and confirm the
   model and billing account. The local CLI requires an explicit `--model`.
   Local compute avoids Actions minutes,
   not Copilot inference credits. Do not switch from personal to organization
   billing or invent a credential fallback. Never receive, print, store in
   command arguments, or commit token values. Container inference uses runtime
   environment credentials, not a mount of the user's entire home directory.
4. Obtain explicit authorization for the scope, model and billable run before
   passing `--authorize-inference`. A prior user delegation covering those
   limits is sufficient for agent use; skill invocation alone is not.
5. Confirm the native or Docker runtime and wall-clock/repair limits.
   Containers are optional dependency packaging, not permission to execute
   inspected code. Native execution requires Dafny 4.11.0, bundled Z3 4.12.1
   and the release's Copilot SDK. Failures must remain visible.
6. Confirm the verifier backend. `--backend dafny` is the default unless
   trusted `NFV_BACKEND` selects another backend; the resolved choice is frozen
   in the local run configuration. The image also packages Lean 4.19.0 with
   bundled Std, without Mathlib. Both reviews and benchmarks use the selected
   backend's native pipeline and evidence validation; Lean never falls back to
   Dafny. Native Lean reviews
   require `NFV_LEAN_PATH` or `lean` on PATH instead of Dafny/Z3.

## Start and return immediately

From the inspected repository, using the separately installed trusted CLI:

```powershell
nfv-workflow local start --base dev --head HEAD `
  --intent-file .\intent.md --model APPROVED_MODEL --authorize-inference
```

Add `--runtime docker --image TRUSTED_IMAGE` for the dependency container.
`start` resolves base/head to immutable commits and captures Git blobs as data.
It never checks out, imports, builds or executes the inspected source.
Optional `--context-manifest` is a bounded JSON `files` list, each item containing
only `path` and `symbols`; the runtime binds and recaptures those hints.
Never use agent-authored context prose as a contract.

For a PR, use its GitHub URL instead of base/head:

```powershell
nfv-workflow local start --pr https://github.com/OWNER/REPO/pull/NUMBER `
  --runtime docker --image TRUSTED_IMAGE `
  --model APPROVED_MODEL --authorize-inference
```

The read-only API captures the PR's base/head commits and description before
collecting immutable comparison commits and source blobs. Later pushes, closure
or merge do not replace that snapshot. No target checkout or webhook file is
needed. Open (including draft) and merged PRs are supported; closed-unmerged PRs
and hosts other than `github.com` fail explicitly. Manual local reviews can
inspect fork PRs as data; this does not change the Actions workflow's fork
exclusion or its automatic-review admission records.

`--event .\event.json` remains available for an actual saved GitHub PR event.
Choose only one of `--pr`, `--event`, or base/head. An optional `--intent-file`
supplies additional explicit intent. Never fabricate PR identities or check out
PR-head code. A local manual review is separate from the installed Actions workflow.

`start` returns JSON with the run ID, output directory and log path. Record
those exact values and return control to the user; do not keep an outer model
session polling or restart inference just to retrieve results.
Workers survive closing the conversation while the machine/runtime stays
running. Native jobs are separate processes; Docker jobs are detached containers.
There is no automatic notification integration.

## Inspect, retrieve and cancel

```powershell
nfv-workflow local status RUN_ID
nfv-workflow local result RUN_ID
nfv-workflow local cancel RUN_ID
```

Use the same working directory, or the same explicit `--runs-dir` before the
subcommand, on every invocation. Status is running, completed, failed or
cancelled, with the phase and diagnostic when available. Logs contain
per-property progress; saved native evidence is retained incrementally.
Cancellation targets only the run's owned worker/container, preserving evidence.
Machine loss or termination without a final checkpoint is not successful.

For completed reviews, `result` returns `evidence\comment.md`: the same
whole-property renderer as the PR comment, with local snapshot/evidence
references instead of nonexistent public links. Display or attach that file
verbatim; never manually edit generated reports or infer acceptance from the
worker's exit code alone. Incomplete/error reports cannot be returned as final.
Do not publish, open a PR, or upload evidence unless the user separately asks.

## Local benchmark

Benchmarks require separate explicit authorization: a five-entry random pilot
or the complete 206-entry nfv-micro-bench dataset. The default is five, not a
full sweep. Use the unchanged checksum-pinned dataset from the trusted NFV
revision and supply its exact release SHA. Without an NFV checkout, retrieve
`paper/data/nl2post_safe.json` through the read-only GitHub API at that same
approved SHA, keeping it unchanged in the personal NFV installation directory.

```powershell
nfv-workflow local start --benchmark --backend dafny `
  --dataset TRUSTED_NFV_CHECKOUT\paper\data\nl2post_safe.json `
  --release-sha TRUSTED_NFV_SHA --entries 5 `
  --model APPROVED_MODEL --authorize-inference
```

This reuses the nightly benchmark's label-blinded supplied properties, native
acceptance checks and scoring, not the paper runner or PR-intent extraction.
Shards run sequentially locally by default. With explicit concurrency approval,
add `--concurrency N` (1 through 8) for isolated simultaneous shard processes
inside one container or native worker; each shard's cases remain sequential.
Status records active shards, and each shard has its own
`benchmark-evidence\SHARD\worker.log`. Fatal shard failures stop the other
active shards; cancellation and the deadline cover all child processes.
Concurrency can reduce elapsed time, not inference credits, and increases
memory/CPU demand and the risk of inference rate limits.
Repository-context collection, minimization
and candidate-fix follow-ups remain disabled. Do not expose dataset labels or
the scoring manifest to model requests.
Use `--backend lean` for native Lean verification and witnessed refutation on
the same benchmark. The frozen manifest binds the backend, budgets and inference
settings; each worker and the final summary reject mismatched evidence.
These are the two supported PR-review backends; paper-only CBMC is not a local
review or micro-benchmark backend.

`result` returns `summary\report.md` and the native benchmark evidence directory.
Failed benchmarks retain a partial summary when evidence can be validated;
partial/cancelled runs never become completed reports. Missing AI-credit
accounting is unavailable, not zero. Local runs do not update the nightly
dashboard. Never start a full sweep, raise limits, or retry failed inference
without authorization; a wall-clock limit is not a monetary cap.
