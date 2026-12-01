<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# Neuro-Formal Verification

[![nfv-micro-bench: latest completed full 206-entry run](https://microsoft.github.io/neuro-formal-verification/benchmark.svg)](https://github.com/microsoft/neuro-formal-verification/discussions/76)

Read the blog: [Neuro-Formal Code Review: Can Proofs Help Enforce Intent at Scale?](https://risemsr.github.io/blog/2026-11-18-neuro-formal-code-review/).

### 🏆 [nfv-micro-bench Leaderboard](https://microsoft.github.io/neuro-formal-verification/)

Neuro-Formal Verification (NFV) is a set of techniques to answer questions about code with high
empirical accuracy and proof-based verdicts (verification as well as refutation)
by combining neuro-symbolic agents that translate intent, code and environment
into formal models with program verifiers that reason over those models.
NFV's underlying principle is to use AI agents as translators rather than
arbiters of correctness, leaving proof-based reasoning to formal verifiers.

This repository provides two artefacts:

- **Paper and artifact:** [NFV paper](https://arxiv.org/abs/2608.21516)
  and [paper artifact](paper/README.md), including the nfv-micro-bench dataset,
  retained results and experiment instructions.
- **Neuro-formal code reviewer:** a research prototype that investigates whether
  a code change implements its intended behavior through (a)
  [intent formalization](https://arxiv.org/abs/2603.17150), turning informal intent
  into checkable properties, drawing on research that uses semantic quality
  metrics to assess formalizations, and (b) neuro-formal verification, seeking proofs or
  counterexamples in translated models. Built with GitHub Agentic Workflows.
  See the [neuro-formal code reviewer guide](workflow/README.md) and
  [setup](workflow/ONBOARDING.md).

As described in the [paper](https://arxiv.org/html/2608.21516#S1.SS1), the NFV
framework spans a spectrum from purely neural translation of intent, code and
environment to combinations with language-specific symbolic code translation
(such as [Verus for Rust](https://verus-lang.github.io/verus/guide/)) and can
target verification backends such as Dafny or Lean.
[Intent-formalization agents](https://arxiv.org/abs/2603.17150) can use tests
and specification-quality metrics to ground informal-to-formal intent translation.
In the limit, NFV reduces to formal verification: checking a formal assertion
about a closed program with no external environment in a language with a trusted
logical encoding.

The code and artifacts are intended for research reproduction, authorized
experimentation, and feedback on neuro-formal reasoning. The prototype
neuro-formal code reviewer is not a substitute for source review, testing, or a
security assessment.

See the [code and dataset transparency note](TRANSPARENCY.md) for intended
uses, dataset provenance, evaluation, and limitations.

A checked model refutation depends on its translation and assumptions; it is
not automatically a confirmed source-code bug. Failure to refute is not a proof
of correctness.
Verification likewise applies to the translated model under its assumptions,
not automatically to the source code.

## Lean backend

The core runner supports **Lean 4** alongside Dafny and CBMC. Install Lean
(4.19.0 is tested), put `lean` on `PATH`, or set `NFV_LEAN_PATH` to its executable.
Install the core inference dependency with `python -m pip install ".[inference]"`,
then materialize the benchmark sources with `python -m paper.prepare`.

These commands make billable model calls; use an approved model and fresh
output files:

```text
python -m nfv.run --backend lean --phase both --model MODEL --limit 1 --out paper/new-results/lean-review.jsonl --no-log
python -m nfv.run --backend lean --phase unbounded --model MODEL --limit 1 --out paper/new-results/lean-verify.jsonl --no-log
python -m nfv.run --backend lean --phase refute --model MODEL --limit 1 --out paper/new-results/lean-refute.jsonl --no-log
```

Translation produces provenance-tagged Lean definitions and a single whole
`nfv_goal : Prop`, without proof placeholders. Proof search appends a separate
theorem to the frozen model, proving either `nfv_goal` or `Not nfv_goal`.
The latter establishes a model refutation, not a source execution trace.
Lean kernel checking and proof-axiom inspection determine acceptance; `sorry`,
extra axioms, unsafe/partial definitions and `native_decide` are rejected.
Only bundled `Std` imports and its standard logical axioms are supported, not
Mathlib or custom elaborators. Models that cannot faithfully express source
semantics or termination remain unresolved; failed proofs abstain.

`--phase both` (the default) verifies the complete property first and refutes it
only if verification is inconclusive, using the same frozen model. Once a model
is validated, neither proof failure nor refutation failure redraws it. Each
stage receives the configured proof rounds and verifier budget; both transcripts
are retained. `unbounded` and `refute` run isolated diagnostic stages.

Lean has no bounded mode, precondition rescue, abduction or oracle-witness
ablation. `--attempts`, syntax/proof rounds and verifier budgets bound search.
Results retain the frozen model, final proof and diagnostics in `model_lean`,
`final_lean` and their transcripts. For PR code review, select Dafny (default)
or Lean using `NFV_BACKEND`; see the [reviewer guide](workflow/README.md#choose-a-review-backend).
The paper's retained results are unchanged. The nightly PR-reviewer benchmark
also supports Dafny (default) or Lean, independently of these core-runner experiments.

### Manual GitHub Actions benchmark

The **NFV manual Lean micro-benchmark** workflow runs only on manual dispatch.
It uses the selected NFV revision, checksum-pinned Lean 4.19.0, the repository's
selected model (`claude-opus-5.5` by default) and the repository's
`COPILOT_GITHUB_TOKEN` for personal-credit inference. Source
checkout uses the job-scoped Actions token. No inference runs on pushes or PRs.

After the workflow is merged to the repository's default branch (`dev`):

```text
gh workflow run nfv-lean-bench.yml --repo microsoft/neuro-formal-verification --ref dev -f entries=206 -f phase=both
```

Choose `entries=5` for a deterministic random pilot, `entries=10` for five
deterministically selected reference/mutant pairs, or `phase=unbounded` /
`phase=refute` for an isolated diagnostic stage. `both` runs the ordered
**verify-first, then refute** pipeline against one frozen model per entry.
The default `profile=standard` uses one translation attempt, three
syntax rounds, two proof-repair rounds and a 60-second cumulative verifier budget.
`profile=extended` uses two attempts, six syntax rounds, two proof-repair rounds and
a 300-second verifier budget. In ordered mode, rounds/budgets apply per stage,
and translation attempts stop after the first validated model. Both profiles default to concurrency four
(dispatch input `concurrency=1` through `24`) and a 120-second per-check timeout.
All budgets are frozen in the run configuration.
Proof repair is capped at two model rounds for Lean and Dafny; the initial
verifier attempt does not consume a repair round.
`llm_timeout` bounds each model response (600 seconds by default, up to 3600);
it is separate from Lean's cumulative verifier budget. A failed Lean entry
leaves the run unsuccessful without cancelling other entries. Saved, validated
JSONL evidence can be continued with `nfv.lean_benchmark evaluate --resume`;
completed entries are not re-evaluated.
Dispatching spends inference credits; there is no monetary cap.

Per-phase artifacts retain the selected inputs, model/revision and dataset
checksums, Lean version, dataset license notices, raw JSONL proof evidence,
usage logs, `summary.json` and `report.md` for 30 days. Scores also appear in the
Actions summary. Partial runs stay unsuccessful and count unevaluated
entries as abstentions in the full selected denominator. Nothing is published
to the Dafny benchmark dashboard, and no schedule or repository settings change.
Development measurements and full saved proof transcripts are retained under
[`benchmarks/lean`](benchmarks/lean).

## Citation

If you use this work, please cite the [NFV paper](https://arxiv.org/abs/2608.21516):

```bibtex
@misc{lahiri2026neuroformalverification,
  title         = {Neuro-Formal Verification: Agentic Language-Agnostic Formal Program Reasoning},
  author        = {Shuvendu K. Lahiri},
  year          = {2026},
  eprint        = {2608.21516},
  archivePrefix = {arXiv},
  primaryClass  = {cs.SE},
  doi           = {10.48550/arXiv.2608.21516},
  url           = {https://arxiv.org/abs/2608.21516}
}
```

## Contributing and support

Contributions and research feedback are welcome. See
[CONTRIBUTING.md](CONTRIBUTING.md) for the Microsoft Contributor License
Agreement, development setup, tests, and pull request guidance, and
[SUPPORT.md](SUPPORT.md) for questions and issue reporting.

This project has adopted the
[Microsoft Open Source Code of Conduct](https://opensource.microsoft.com/codeofconduct/).
See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for resources and contact information.
Report security vulnerabilities privately using [SECURITY.md](SECURITY.md),
not through public GitHub issues.

See [PRIVACY](PRIVACY) for data handling and telemetry opt-out instructions.

## License and third-party content

Project code, including dataset reconstruction tooling, is available under the
[MIT license](LICENSE.TXT). The **nfv-micro-bench dataset** in `paper/data` is
released under the [CDLA-Permissive-2.0 license](paper/DATA_LICENSE.md).
Include that license when sharing the dataset. Incorporated upstream material
retains its applicable licenses and attribution; CDLA does not replace them.
The paper benchmark includes programs and derived data from
[microsoft/intent-formalization](https://github.com/microsoft/intent-formalization/tree/main/nl2postcondition-fse2024),
including HumanEval problems via EvalPlus. See [NOTICE.txt](NOTICE.txt),
[dataset attribution](paper/DATA_PROVENANCE.md), and the retained
[upstream license notices](paper/licenses) for attribution and licensing
information for that content.

## Trademarks

This project may contain trademarks or logos for projects, products, or services.
Authorized use of Microsoft trademarks or logos is subject to and must follow
[Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general).
Use of Microsoft trademarks or logos in modified versions of this project must
not cause confusion or imply Microsoft sponsorship. Any use of third-party
trademarks or logos are subject to those third-party's policies.
