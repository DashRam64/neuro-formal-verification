---
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
description: Bounded isolated replay of two saved Opus requests, never benchmark evidence
on:
  workflow_call:
    inputs:
      output_caps:
        type: string
        default: "[16000,32000]"
      model_timeout:
        type: string
        default: "600"
      protocol:
        type: string
        default: sdk
permissions:
  contents: read
  actions: read
  copilot-requests: none
engine:
  id: copilot
  model: claude-opus-5.5
  copilot-sdk: true
  driver: nfv-plugin/workflow/output_probe_driver.cjs
  env:
    GH_AW_HARNESS_MAX_RETRIES: "0"
max-turns: 8
max-turn-cache-misses: 8
timeout-minutes: 80
checkout: false
network:
  allowed: [defaults]
tools: {}
safe-outputs:
  github-token: ${{ secrets.GITHUB_TOKEN }}
  activation-comments: false
  report-failure-as-issue: false
  report-failed-jobs: false
  threat-detection:
    report-as-issue: false
  report-missing-data:
    create-issue: false
  report-missing-tool:
    create-issue: false
  report-incomplete:
    create-issue: false
  noop:
    report-as-issue: false
  jobs:
    probe-checkpoint:
      description: Check saved diagnostic evidence without changing benchmark outcomes
      runs-on: ubuntu-latest
      permissions:
        actions: read
      steps:
        - uses: actions/download-artifact@v8.0.1
          with:
            name: nfv-output-probe-${{ github.run_id }}-${{ github.run_attempt }}
            path: probe-evidence
        - run: jq -e '.diagnostic_only == true and .completed == true' probe-evidence/summary.json
steps:
  - name: Require explicit personal billing
    env:
      HAS_INFERENCE_TOKEN: ${{ secrets.COPILOT_GITHUB_TOKEN != '' }}
    run: test "$HAS_INFERENCE_TOKEN" = true
  - uses: actions/checkout@v7.0.1
    with:
      ref: ${{ github.sha }}
      path: nfv-plugin
      persist-credentials: false
  - uses: actions/setup-python@v7.0.0
    with:
      python-version: "3.12"
  - run: python -m pip install "./nfv-plugin[inference]" ./nfv-plugin/workflow
  - name: Install pinned Lean with bundled Std
    run: |
      set -euo pipefail
      tool_dir="$RUNNER_TEMP/gh-aw/nfv-tools"
      mkdir -p "$tool_dir"
      curl --fail --location --retry 3 \
        https://github.com/leanprover/lean4/releases/download/v4.19.0/lean-4.19.0-linux.tar.zst \
        --output "$tool_dir/lean.tar.zst"
      printf '%s  %s\n' \
        6fe3ce97a58f44e2b3567d455b994eacec5bfe9ae7774f2a573444480ba813fe \
        "$tool_dir/lean.tar.zst" | sha256sum --check -
      tar --zstd -xf "$tool_dir/lean.tar.zst" -C "$tool_dir"
      echo "NFV_LEAN_PATH=$tool_dir/lean-4.19.0-linux/bin/lean" >> "$GITHUB_ENV"
  - uses: actions/download-artifact@v8.0.1
    with:
      github-token: ${{ github.token }}
      run-id: 46814589545
      name: 8537ef7e-agent
      path: ${{ runner.temp }}/probe-first
  - uses: actions/download-artifact@v8.0.1
    with:
      github-token: ${{ github.token }}
      run-id: 46841437537
      name: e4f30e13-agent
      path: ${{ runner.temp }}/probe-second
  - uses: actions/download-artifact@v8.0.1
    if: inputs.protocol == 'completion-tokens' || inputs.protocol == 'anthropic'
    with:
      github-token: ${{ github.token }}
      run-id: 46849958112
      name: 7e6d2843-agent
      path: ${{ runner.temp }}/probe-wire
  - name: Freeze exact requests without source execution or model inference
    env:
      OUTPUT_CAPS: ${{ inputs.output_caps }}
      MODEL_TIMEOUT: ${{ inputs.model_timeout }}
      PROTOCOL: ${{ inputs.protocol }}
    run: |
      set -euo pipefail
      payload="$RUNNER_TEMP/gh-aw/nfv-probe/requests.json"
      wire=()
      case "$PROTOCOL" in
        sdk|anthropic-sdk) ;;
        completion-tokens|anthropic) wire=(--wire-from "$RUNNER_TEMP/probe-wire") ;;
        *) echo "::error::Unsupported diagnostic protocol"; exit 1 ;;
      esac
      caps="$(python -m nfv_workflow.output_probe prepare \
        --first "$RUNNER_TEMP/probe-first" --second "$RUNNER_TEMP/probe-second" --out "$payload" \
        --caps "$OUTPUT_CAPS" --timeout "$MODEL_TIMEOUT" "${wire[@]}")"
      git init -q "$GITHUB_WORKSPACE"
      git -C "$GITHUB_WORKSPACE" remote add origin "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY.git"
      {
        echo "NFV_PROBE_PAYLOAD=$payload"
        echo "NFV_PROBE_OUT=/tmp/gh-aw/sandbox/agent/logs/nfv-output-probe"
        echo "NFV_PROBE_CAPS=$caps"
        echo "NFV_PROBE_TIMEOUT=$MODEL_TIMEOUT"
        echo "NFV_PROBE_PROTOCOL=$PROTOCOL"
        echo "NFV_PYTHON=$(command -v python)"
      } >> "$GITHUB_ENV"
post-steps:
  - name: Retain diagnostic requests, responses and native proof checks
    if: always()
    uses: actions/upload-artifact@v7.0.1
    with:
      name: nfv-output-probe-${{ github.run_id }}-${{ github.run_attempt }}
      path: /tmp/gh-aw/sandbox/agent/logs/nfv-output-probe
      retention-days: 7
      if-no-files-found: error
---

# Isolated output-headroom probe

The deterministic SDK driver replays exactly two hash-bound saved requests,
once per explicitly selected output ceiling. It keeps prompts and medium
reasoning effort unchanged, uses fresh tool-free sessions sequentially, and
never retries an empty answer. Returned tactics are checked against the saved
whole goal with the existing Lean kernel/axiom checks.

These are diagnostic calls, not benchmark entries or accepted review outcomes.
They do not change saved reports, predictions, budgets or leaderboard data.
The completion-token variant replays the preceding first-turn wire bodies,
changing only `max_tokens` to `max_completion_tokens`, without SDK continuation.
The native Anthropic variant preserves the saved system and user content,
requesting adaptive thinking at medium effort through `/v1/messages`.
The native SDK variant selects the SDK's Anthropic provider with the same
explicit output cap and medium effort, rather than replaying raw HTTP bodies.
