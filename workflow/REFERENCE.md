<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# NFV PR reviewer configuration

Start with [onboarding](ONBOARDING.md). See the [FAQ](FAQ.md) for operational
checks and the [reviewer guide](README.md) for results and limitations.

## Configure GitHub Agentic Workflows

### Repository variables

| Variable | Default / purpose |
|---|---|
| `NFV_RELEASE_SHA` | Full trusted 40-character NFV commit matching both installed package pins; unset until first-install post-merge activation |
| `NFV_MODEL` | Approved Copilot model ID; new-install default `claude-opus-5.5` |
| `NFV_BACKEND` | `dafny` (default) or `lean`; selected verifier is installed automatically |
| `NFV_REVIEW_BUDGETS` | Optional central JSON object of budget fields, shared by every reviewer backend and the nightly runner; overrides corresponding individual variables |
| `NFV_SYNTAX_ROUNDS` | 6 repairs, maximum 20 |
| `NFV_PROOF_ROUNDS_VERIF` | 5 positive-proof repairs (Dafny annotations or Lean tactics), range 0..30 |
| `NFV_PROOF_ROUNDS` | 10 total refutation-proof repairs across witness candidates, range 0..30 |
| `NFV_NUM_REFUT` | Up to 5 distinct witness candidates, range 1..30 |
| `NFV_VERIFIER_TIMEOUT` | 60 seconds per verifier call |
| `NFV_MODEL_TIMEOUT` | 240 seconds per translation/repair response |
| `NFV_PROPERTY_SECONDS` | 1800 seconds per property |
| `NFV_SIMPLIFY_REFUTATIONS` | `true`; shorter checked-property follow-up for either backend |
| `NFV_CHECK_FIXES` | `true`; model-checked candidate-fix follow-up for either backend |

Both backends resolve one shared `Limits` configuration. To control all reviewer
budgets with one repository variable, set `NFV_REVIEW_BUDGETS` to:

```json
{"syntax_rounds":6,"proof_rounds_verif":5,"proof_rounds":10,"num_refut":5,"verifier_timeout":60,"model_timeout":240,"entry_seconds":1800}
```

Only the seven fields above are allowed; values must be integers within the
documented ranges. Missing fields use individual variables, then shared defaults.
Central JSON takes precedence over individual variables; explicit local CLI
options override the resolved configuration for that invocation. Empty settings
retain defaults. Malformed configuration fails before inference. Each benchmark
freezes the resolved limits, so later variable changes do not change an active
run or its saved evidence. This configuration is for the PR reviewer and its
benchmark, not the paper/core-runner experiments.

Boolean flags accept `true` or `false`;
unset or empty enables them. Properties run sequentially within a 360-minute
job timeout. Model and budget changes require approval.

Verification repairs run before refutation, without changing frozen computation,
properties or contracts. Refutation repairs are divided evenly among the witness
slots; remainder rounds go to earlier slots. The defaults allow two repairs per
witness, in addition to its initial proof check. Each new witness starts with a
fresh proof plan and must pass the same proof and input-domain checks.
Repairs are annotation-only for Dafny and tactic-only for Lean. Lean's positive
proof and separate input-domain check share the verification repair allowance;
each witness proof and its whole-negation proof share that witness slot's
refutation repair allowance. Neither stage borrows another stage's budget.
Repeated or malformed witnesses consume a slot without proof repairs. Zero
repair rounds still permit initial checks. The nightly runner freezes and uses
these same budgets; its optional-assumption minimization and follow-ups stay off.

```text
gh variable set NFV_MODEL --repo OWNER/repo --body MODEL
gh variable get NFV_MODEL --repo OWNER/repo
```

For an installed release supporting the selected backend, set `NFV_BACKEND`
to `dafny` (default when unset) or `lean`:

```text
gh variable set NFV_BACKEND --repo OWNER/repo --body dafny
gh variable get NFV_BACKEND --repo OWNER/repo
```

Use either backend value with `--body`. Changes affect future admitted reviews;
they do not restart an existing PR's automatic attempt. Both use the same
model and billing configuration. Unknown backend values fail before inference.
Neither backend silently falls back to the other.

Set the runtime release only through [activation or upgrade](ONBOARDING.md).
`gh aw update` and `gh aw upgrade` do not update `NFV_RELEASE_SHA`.

### Backend constraints

Both backends freeze the complete validated model before proof search and retain
native models, diagnostics and proof evidence. Neither proof failure nor an
unsupported source construct authorizes changing the property or narrowing its
input domain.

| Constraint | Dafny | Lean |
|---|---|---|
| Model structure | Provenance-tagged computation and complete entry contracts | Provenance-tagged definitions and a mechanically quantified whole-property goal |
| Proof acceptance | Dafny/Z3 verification, input-domain checks and witnessed refutation | Kernel/axiom-checked whole-goal proof and separate nonempty-domain or feasible violating witness proof |
| Proof repairs | Annotation-only; computation and contracts cannot change | Tactic-only; all definitions and assumptions stay frozen |
| Modeling limits | Missing semantics or unjustified contracts fail model validation | Value interface: `Int`, `Nat`, `Bool` and lists of these; unsupported semantics fail model validation |
| Proof restrictions | No inserted assumptions or changes to frozen computation/contracts | Bundled Std only; no Mathlib, `sorry`, extra axioms, unsafe/partial definitions or native evaluation |

### Secrets and billing

| Secret | When needed |
|---|---|
| `COPILOT_GITHUB_TOKEN` | Default PAT billing: licensed account, model access and **Copilot Requests: Read**; not an OAuth (`gho_`) token |
| `GITHUB_TOKEN` | Supplied per job by Actions; do not create a repository secret |

Organization billing is opt-in and has no PAT fallback. For eligibility,
permission scopes and mode changes, see [billing](FAQ.md#which-billing-mode-should-i-use).
NFV releases are public; neither billing mode needs a release credential.
For restrictive CI policies, see [repository permission policies](FAQ.md#repository-permission-policies).

Workflow maintenance and local CLI commands are in the
[maintainer guide](MAINTAINER.md), not needed for ordinary installation.
