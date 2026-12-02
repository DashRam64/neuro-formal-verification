<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# nfv-micro-bench leaderboard

The [leaderboard](https://microsoft.github.io/neuro-formal-verification/)
compares results on the frozen **206 Python programs, docstrings and complete
postconditions** in [nfv-micro-bench](README.md). It refreshes from persistent
Actions-owned statistics whenever the nightly benchmark completes, including
failed runs with archived partial statistics. Publication does not run inference.

## Results and ranking

The current prototype implementation lists **model-conditional** results from
the native Dafny/Lean PR reviewer (`NFV`) and retained ordered Lean core runs
(`NFV-CORE`). Backend filters preserve global ranks; expandable evidence details
disclose the pipeline, commit, date and budgets. `verified` means an NFV proof of
the complete supplied model property, `refuted` an NFV refutation of that property,
and `abstain` neither. Internal `correct`/`incorrect` prediction identifiers are preserved.
Results concern translated models under stated assumptions, not confirmed source
bugs or proofs of source correctness. Source mappings are provenance, not proof
of semantic equivalence.

Only completed 206-entry runs enter the ranking. Each tool/backend/model uses
its **best historical completed full run**, selected by F1, then coverage and
recency (with newer successful attempts breaking otherwise identical ties).
Scores are never aggregated across runs or attempts. Partial runs, failed
attempts and pilots cannot displace that result. The selected date, NFV commit
and budgets remain visible; best historical scores do not measure only the
latest implementation.
The page and downloadable data retain only one selected result per
tool/backend/model configuration, with no run-history listing. Older runs,
pilots and failures remain in Actions and the persistent Discussion archives.
Raw verdict counts remain available in the downloadable data and linked
statistics rather than the leaderboard table.

Ranking uses **F1**, then decisive coverage and recency. For this benchmark,
**recall = agreement** with inherited labels over all 206 entries and
**precision = decisive accuracy** (agreement among non-abstentions).
F1 is their harmonic mean: `2 * precision * recall / (precision + recall)`.
F1 is zero when no results agree or none are decisive; precision is N/A when
none are decisive. These are benchmark-specific definitions, not per-class
precision/recall. Inherited labels are not independently proved
ground truth; disagreements need investigation. Different NFV commits, models
and budgets are disclosed, not controlled comparisons. Wall time includes worker
queueing. Estimated USD costs convert recorded credits at **100 AIC = $1**;
they are not an invoice, and missing costs are unavailable, not zero.
Download `leaderboard.json` for the same selected records, derived metrics,
estimated USD costs and original accounting.

The nightly Actions workflow runs `gpt-5.6-sol`, `gpt-6.2-sol` and
`claude-opus-5.5` at **08:17, 09:17 and 10:17 UTC**, respectively. Each run
resolves the latest trusted `dev` to one immutable NFV SHA. It evaluates all
206 entries with the shared repair/time budgets, without changing the PR
reviewer's `NFV_MODEL`. Dafny is the default backend; scheduled runs select
`NFV_BENCH_BACKEND` and manual runs select the `backend` input, independently of
the PR reviewer's `NFV_BACKEND`. GitHub may delay scheduled starts; non-cancelling
concurrency queues overlapping sweeps (up to 100 pending runs) without replacing
an earlier model's queued run. Three daily runs spend more credits
than one; see [maintainer operations](../workflow/MAINTAINER.md#nightly-nfv-micro-bench).

## Tool integrations

**New-tool submissions are not currently open.** There is no tool-proposal issue
form or public submission entry point. External-tool ingestion is not implemented.
Native reviewer rankings accept only NFV's Dafny/Lean PR-review evidence pipeline.
Native Lean proofs use kernel/axiom checks and separate input-domain or
concrete-witness evidence. Retained core Lean runs use a different protocol and
are explicitly labeled `NFV-CORE`, never relabeled as native reviewer results.
Only complete ordered verification-then-refutation runs on the same frozen model
are eligible, not combinations of independent verification/refutation sweeps.
Their extended budgets differ from the nightly reviewer budgets.
The importer checks pinned manifests, file hashes, full dataset membership,
frozen-model/proof bindings, saved kernel acceptance/axiom logs and recomputed
metrics and usage. It does **not** freshly replay Lean proofs or provide the
reviewer's separate input-domain/witness checks. These are historical
recorded-evidence results, not a budget-matched backend comparison.
Other backends need explicit admission/checker support; a new
backend string alone cannot enter the ranking. The site rejects unsupported
tool/backend records.

The proposed contract below is retained for maintainer integration work, not as
an invitation to submit a tool. Integrations require reviewed immutable releases,
label-blind inference, complete checksummed evidence including unsuccessful
attempts, and independent rechecking with pinned tools.

### Proposed adapter and evidence contract

Use a command with explicit input and output locations, for example:

```text
your-tool run --input cases.json --output results/
```

The tool receives label-blinded cases containing `case_id`, `source`,
`docstring`, `entry_point` and the complete `postcondition`. This is the
proposed adapter contract, not an installed NFV adapter CLI.
Retain the public dataset hash and the scorer's ID mapping outside inference.

```text
results/
  manifest.json
  results.jsonl
  cases/<case-id>/
    model.dfy or Model.lean
    source-map.json
    assumptions.json
    witness.json
    checker.log
```

`manifest.json` identifies the dataset hash, tool commit/image, backend and
verifier versions, model/configuration, limits, timestamps, usage and hashes
of evidence files. `results.jsonl` has exactly one record per entry with
`case_id`, `label` (`verified`, `refuted`, `abstain`), evidence paths and
abstention/failure reason where applicable. Paths must be relative to the bundle.
Distinguish infrastructure failures from an ordinary inability to prove a claim.

Every decisive result needs the translated program, exact formalization of the
**whole** supplied postcondition, and a reproducible proof-checking command.
Keep all conjuncts and quantifier grouping. A refutation must prove its negation
on an explicitly inhabited domain and include a checked concrete witness;
verification failure is not refutation. Record termination/exception semantics
and unsupported Python features. No `sorry`, arbitrary axioms, unchecked
assumptions, admitted obligations or proof-bypassing verifier options are allowed.

Additional preconditions are permitted only when disclosed and accompanied by
a checked input-domain witness. Identify **original-domain** and
**strengthened-domain** claims separately; restricting inputs must not be presented
as full-domain verification. Freeze computation, contracts and assumptions before
proof search. The current native track is model-conditional and does not certify
original-domain coverage; those stricter tracks require additional admission
checks before launch.

Every original source line must have an exact, hash-bound mapping to formal
computation/declarations/specifications or an explicit non-executable
classification for comments, docstrings and blank lines. Record synthetic
helpers and proof annotations separately, and map the postcondition to the
formal goal. Mappings cannot replace a semantic correspondence assessment.

Maintainer-run integrations require reviewed immutable releases on isolated,
disposable workers with bounded resources, controlled network access and no
repository secrets exposed to submitted tools. Proof checking and publication
remain separate. Never execute submitted PR code in a privileged workflow.
Authors can self-run without approval; maintainer-funded inference requires
explicit authorization.

## Evidence retention

Archived aggregate statistics persist in Discussions and are revalidated before
site generation. Native Actions evidence currently expires after seven days;
statistics artifacts expire after 30 days. Retained core Lean evidence is
versioned under `benchmarks/lean/runs/`, indexed by
`benchmarks/lean/leaderboard.json`, with immutable repository links.
Links to expired artifacts are not
claims of fresh proof replay. Download artifacts before expiry. Future external
integrations require durable evidence hosting; aggregate historical statistics alone
do not establish compliance with a new checker or stricter track.

Retain the [dataset license](DATA_LICENSE.md), [attribution](DATA_PROVENANCE.md)
and incorporated upstream notices when redistributing benchmark material.
