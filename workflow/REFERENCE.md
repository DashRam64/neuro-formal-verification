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
| `NFV_SYNTAX_ROUNDS` | 6 repairs, maximum 20 |
| `NFV_PROOF_ROUNDS` | 2 repairs, maximum 2; initial verifier attempt excluded |
| `NFV_VERIFIER_TIMEOUT` | 60 seconds per verifier call |
| `NFV_PROPERTY_SECONDS` | 1800 seconds per property |
| `NFV_SIMPLIFY_REFUTATIONS` | `true`; Dafny-only shorter checked-property follow-up |
| `NFV_CHECK_FIXES` | `true`; Dafny-only model-checked candidate-fix follow-up |

Unset budgets retain defaults. Boolean flags accept `true` or `false`;
unset or empty enables them. Properties run sequentially within a 360-minute
job timeout. Model and budget changes require approval.

```text
gh variable set NFV_MODEL --repo OWNER/repo --body MODEL
gh variable get NFV_MODEL --repo OWNER/repo
```

For an installed release supporting Lean, select one review backend:

```text
gh variable set NFV_BACKEND --repo OWNER/repo --body lean
gh variable get NFV_BACKEND --repo OWNER/repo
```

Use `--body dafny` to switch back. Changes affect future admitted reviews;
they do not restart an existing PR's automatic attempt. Both use the same
model and billing configuration. Unknown backend values fail before inference.
Lean has no Dafny fallback and does not run the optional Dafny-only follow-ups.
The nightly benchmark uses an independent `backend` dispatch input (default
`dafny`) or `NFV_BENCH_BACKEND` for scheduled runs (unset means `dafny`).
Changing the PR reviewer's `NFV_BACKEND` does not change benchmark selection.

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
