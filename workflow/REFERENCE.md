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
| `NFV_SYNTAX_ROUNDS` | 6 repairs, maximum 20 |
| `NFV_PROOF_ROUNDS_VERIF` | 5 annotation-only positive-proof repairs, range 0..30 |
| `NFV_PROOF_ROUNDS` | 10 total annotation-only refutation-proof repairs, range 0..30 |
| `NFV_NUM_REFUT` | Up to 5 distinct witness candidates, range 1..30 |
| `NFV_VERIFIER_TIMEOUT` | 60 seconds per Dafny call |
| `NFV_PROPERTY_SECONDS` | 1800 seconds per property |
| `NFV_SIMPLIFY_REFUTATIONS` | `true`; shorter checked-property follow-up |
| `NFV_CHECK_FIXES` | `true`; model-checked candidate-fix follow-up |

Unset budgets retain defaults. Boolean flags accept `true` or `false`;
unset or empty enables them. Properties run sequentially within a 360-minute
job timeout. Model and budget changes require approval.

Verification repairs run before refutation, without changing frozen computation,
properties or contracts. Refutation repairs are divided evenly among the witness
slots; remainder rounds go to earlier slots. The defaults allow two repairs per
witness, in addition to its initial proof check. Each new witness starts with a
fresh annotation plan and must pass the same proof and input-domain checks.
Repeated or malformed witnesses consume a slot without proof repairs. Zero
repair rounds still permit initial checks. The nightly runner freezes and uses
these same budgets; its optional-assumption minimization and follow-ups stay off.

```text
gh variable set NFV_MODEL --repo OWNER/repo --body MODEL
gh variable get NFV_MODEL --repo OWNER/repo
```

Set the runtime release only through [activation or upgrade](ONBOARDING.md).
`gh aw update` and `gh aw upgrade` do not update `NFV_RELEASE_SHA`.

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
