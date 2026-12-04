# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import base64
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest
import uuid
from unittest.mock import patch


SOURCE = Path(__file__).parents[1] / "install.py"
SPEC = importlib.util.spec_from_file_location("nfv_installer", SOURCE)
INSTALL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(INSTALL)
RELEASE = "a" * 40


class FakeCLI:
    def __init__(self, root, phase, **case):
        self.root, self.phase, self.case = root, phase, case
        self.calls = []
        self.staged = []
        self.state = "disabled_manually" if phase == "enable" and not case.get("disable_ineffective") else "active"
        self.variables = {"NFV_MODEL": "approved-model"}
        if case.get("preconfigured_pin") or phase == "enable" and case.get("wrong_pin"):
            self.variables["NFV_RELEASE_SHA"] = "d" * 40 if case.get("wrong_pin") else RELEASE
        self.installed = False
        self.extension_installed = not case.get("missing_extension")

    def source(self, path, pin):
        source = (SOURCE.parents[1] / path).read_text(encoding="utf-8")
        if self.case.get("missing_gate"):
            source = source.replace(INSTALL.ACTIVATION_GATE, "true")
        if self.case.get("legacy_backend"):
            source = source.replace("vars.NFV_BACKEND", "vars.LEGACY_UNUSED")
        if path.endswith(".lock.yml"):
            return source
        if self.case.get("organization_billing"):
            source = INSTALL.configure_copilot_permissions(source, path, "organization")
        if self.case.get("mismatched_billing") and path.endswith("nfv-pr-review.md"):
            source = INSTALL.configure_copilot_permissions(source, path, "organization")
        if self.case.get("invalid_billing") and path.endswith("nfv-pr-review.md"):
            source = source.replace("      copilot-requests: none", "      copilot-requests: write")
        if self.case.get("legacy_billing"):
            source = "\n".join(line for line in source.split("\n") if "copilot-requests:" not in line)
        return source.replace("---\n", f"---\nsource: {INSTALL.PACKAGE}/workflow@{pin}\n", 1)

    def __call__(self, args, **kwargs):
        args = list(args)
        self.calls.append(args)
        if kwargs["cwd"] != self.root:
            raise AssertionError("Command escaped the target checkout")
        code, output = self.response(args)
        stderr = ""
        if args[:3] == ["gh", "aw", "version"] and self.case.get("version_stderr"):
            output, stderr = "", output
        return subprocess.CompletedProcess(args, code, stdout=output, stderr=stderr)

    def response(self, args):
        program, command, *rest = args
        if program == "git":
            if command == "rev-parse":
                if rest[0] == "--show-toplevel":
                    return 0, str(self.root)
                return 0, ("c" if self.case.get("behind") and rest[0] == "HEAD" else "b") * 40
            if command == "remote":
                wrong = self.case.get("wrong_remote") or self.case.get("wrong_push") and "--push" in rest
                return 0, f"https://github.com/{'upstream' if wrong else 'owner'}/project.git"
            if command == "status":
                return 0, " M personal.txt" if self.case.get("dirty") else ""
            if command == "branch":
                return 0, "feature" if self.case.get("wrong_branch") else "main"
            if command == "ls-files":
                files = list(INSTALL.WORKFLOW_FILES) + [".github/aw/actions-lock.json", ".gitattributes"]
                if self.case.get("ignored_workflow"):
                    files.remove(INSTALL.WORKFLOW_FILES[0])
                if self.case.get("unexpected_file"):
                    files.append("prompts.txt")
                return 0, "\n".join(files) if self.installed else ""
            if command == "add":
                self.staged = rest[1:]
                if self.case.get("unexpected_staged"):
                    self.staged.append(INSTALL.SHARED_FILES[1])
                return 0, ""
            if command == "diff" and rest == ["--cached", "--name-only"]:
                return 0, "\n".join(self.staged)
            if command in ("diff", "fetch", "switch", "add", "commit", "push"):
                return 0, ""
        if program != "gh":
            raise AssertionError(f"Unexpected program: {args}")
        if command == "auth":
            return 0, "Authenticated (fixture)"
        if command == "repo":
            return 0, json.dumps({"nameWithOwner": "owner/project", "defaultBranchRef": {"name": "main"}})
        if command == "secret":
            names = [] if self.case.get("missing_secret") else ["COPILOT_GITHUB_TOKEN"]
            return 0, json.dumps([{"name": name} for name in names])
        if command == "extension":
            if rest[0] == "install":
                self.extension_installed = True
                return 0, ""
            return 0, f"gh aw\tgithub/gh-aw\t{INSTALL.COMPILER}" if self.extension_installed else ""
        if command == "aw":
            if rest[0] == "version":
                return 0, "gh aw version " + ("v0.88.7" if self.case.get("wrong_compiler")
                                             else self.case.get("installed_compiler", INSTALL.COMPILER))
            if rest[0] == "add":
                self.installed = True
                for path in (*INSTALL.WORKFLOW_FILES, ".github/aw/actions-lock.json"):
                    if self.case.get("missing_workflow") and path == INSTALL.WORKFLOW_FILES[0]:
                        continue
                    file = self.root / path
                    file.parent.mkdir(parents=True, exist_ok=True)
                    pin = "d" * 40 if self.case.get("wrong_package") else RELEASE
                    text = self.source(path, pin) if path in INSTALL.WORKFLOW_FILES else json.dumps(
                        {"entries": {f"github/gh-aw-actions/setup@{INSTALL.COMPILER}": {"sha": "c" * 40}}})
                    file.write_text(text, encoding="utf-8")
                for path in INSTALL.SHARED_FILES:
                    file = self.root / path
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_bytes(b"Compiler-managed replacement\n")
                if self.case.get("conflicting_action"):
                    (self.root / INSTALL.ACTION_LOCK).write_text(
                        json.dumps({"entries": {"existing@v1": {"sha": "d" * 40}}}))
                rule = "* -text" if self.case.get("bad_attributes") else ".github/workflows/*.lock.yml linguist-generated=true"
                attributes = self.root / ".gitattributes"
                before = attributes.read_bytes() if attributes.exists() else b""
                if self.case.get("overwrite_attributes"):
                    before = b""
                attributes.write_bytes(before + (rule + "\n").encode())
                return 0, "Installed (fixture)"
            if rest[0] == "compile":
                if self.case.get("installed_compiler", INSTALL.COMPILER) == INSTALL.COMPILER:
                    for path in INSTALL.WORKFLOW_FILES:
                        if path.endswith(".lock.yml") and (self.root / path).exists():
                            file = self.root / path
                            lock = re.sub(
                                r"(?ms)(^  (?:activation|conclusion):\n.*?^    permissions:\n)",
                                r"\1      id-token: write\n", file.read_text(encoding="utf-8"))
                            file.write_text(lock, encoding="utf-8", newline="\n")
                if self.case.get("expected_billing"):
                    for path in INSTALL.BILLING_SCOPES:
                        source = (self.root / path).read_text(encoding="utf-8")
                        if INSTALL.workflow_billing(source, path) != self.case["expected_billing"]:
                            raise AssertionError("Compilation used the wrong billing mode")
                if self.case.get("missing_action_lock"):
                    (self.root / INSTALL.ACTION_LOCK).unlink()
                if self.case.get("invalid_action_lock"):
                    (self.root / INSTALL.ACTION_LOCK).write_text("[]", encoding="utf-8")
                return (1, "Compilation rejected") if self.case.get("compile_failure") else (0, "Compiled (fixture)")
        if command == "variable":
            if rest[0] == "list":
                values = dict(self.variables)
                if self.case.get("pin_readback_failure") and "NFV_RELEASE_SHA" in values:
                    values["NFV_RELEASE_SHA"] = "d" * 40
                return 0, json.dumps([{"name": name, "value": value} for name, value in values.items()])
            action, name = rest[:2]
            if action == "set":
                self.variables[name] = rest[-1]
                return 0, ""
            wrong = self.case.get("wrong_model_readback") or (
                name == "NFV_BACKEND" and self.case.get("wrong_backend_readback"))
            return 0, "wrong-value" if wrong else self.variables[name]
        if command == "workflow":
            if self.case.get("unregistered"):
                return 1, "HTTP 404: Not Found"
            if rest[0] == "disable":
                if not self.case.get("disable_ineffective"):
                    self.state = "disabled_manually"
            elif rest[0] == "enable":
                if not self.case.get("enable_ineffective"):
                    self.state = "active"
            else:
                raise AssertionError(f"Unexpected workflow operation: {args}")
            return 0, ""
        if command == "pr":
            if rest[0] == "create":
                return 0, "https://github.com/owner/project/pull/7"
            return 0, json.dumps({
                "number": 7, "isDraft": not self.case.get("not_draft"),
                "state": "MERGED" if self.phase == "enable" and not self.case.get("unmerged") else "OPEN",
                "baseRefName": "main", "headRefName": "nfv-install-" + RELEASE[:12],
                "headRefOid": "e" * 40,
                "mergeCommit": {"oid": "b" * 40}, "url": "https://github.com/owner/project/pull/7",
            })
        if command == "api":
            if "--paginate" in rest:
                if self.case.get("organization_variables_denied"):
                    return 1, "HTTP 403: organization variable access denied"
                return 0, RELEASE if self.case.get("inherited_pin") else ""
            endpoint = rest[-1]
            if endpoint == "repos/owner/project":
                return 0, json.dumps({"owner": {"type": "User" if self.case.get("personal_repo") else "Organization"}})
            if "/actions/variables/NFV_RELEASE_SHA" in endpoint:
                return 0, json.dumps({"value": "d" * 40 if self.case.get("wrong_pin") else RELEASE})
            if "/actions/workflows/" in endpoint:
                return 0, json.dumps({"state": self.state})
            if "/releases/" in endpoint:
                if self.case.get("missing_release"):
                    return 1, "HTTP 404: No published stable release"
                return 0, json.dumps({
                    "tag_name": self.case.get("release_tag", "v0.1.0"),
                    "draft": self.case.get("draft_release", False),
                    "prerelease": self.case.get("prerelease", False),
                    "target_commitish": "dev",
                })
            if "/git/ref/tags/" in endpoint:
                if self.case.get("missing_tag"):
                    return 1, "HTTP 404: Tag not found"
                annotated = self.case.get("annotated_tag") or self.case.get("tag_cycle")
                return 0, json.dumps({
                    "ref": "refs/tags/" + self.case.get("release_tag", "v0.1.0"),
                    "object": {"type": "tag" if annotated else "commit",
                               "sha": "c" * 40 if annotated else self.case.get("release_sha", RELEASE)},
                })
            if "/git/tags/" in endpoint:
                nested = self.case.get("nested_tag") and endpoint.endswith("c" * 40)
                cycle = self.case.get("tag_cycle")
                return 0, json.dumps({"object": {
                    "type": "tag" if nested or cycle else self.case.get("tag_type", "commit"),
                    "sha": "c" * 40 if cycle else "d" * 40 if nested else self.case.get("release_sha", RELEASE),
                }})
            if "/commits/" in endpoint:
                return 0, json.dumps({"sha": self.case.get("release_sha", RELEASE)})
            if "/compare/" in endpoint:
                return 0, json.dumps({"status": "diverged" if self.case.get("detached_merge") else "ahead"})
            if "/contents/" in endpoint:
                if self.case.get("missing_lock") and ".lock.yml" in endpoint:
                    return 1, "HTTP 404: Not Found"
                pin = "d" * 40 if self.case.get("wrong_package") else RELEASE
                path = endpoint.split("/contents/", 1)[1].split("?", 1)[0]
                text = (self.case.get("release_installer", f'COMPILER = "{INSTALL.COMPILER}"\n')
                        if path == "workflow/install.py" else self.source(path, pin))
                return 0, json.dumps({
                    "type": "file", "encoding": "base64",
                    "content": base64.b64encode(text.encode()).decode(),
                })
        raise AssertionError(f"Unexpected command: {args}")


class InstallerTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("NFV_GH_AW_RUNTIME") and shutil.which("node"),
                         "Requires Node.js and NFV_GH_AW_RUNTIME pointing to pinned gh-aw actions/setup/js")
    def test_pinned_runtime_accounts_for_skipped_and_unresolved_reusable_review(self):
        root = Path(__file__).parent / ".general-scratch" / uuid.uuid4().hex
        root.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, root)
        script = r"""
const assert = require("node:assert/strict");
const path = require("node:path");
const runtime = path.resolve(process.argv[2]);
const { getRunAIC } = require(path.join(runtime, "check_daily_aic_workflow_guardrail.cjs"));
const { scanDailyAIC } = require(path.join(runtime, "daily_aic_scan.cjs"));
global.core = { info() {}, warning() {}, debug() {} };
const now = Date.parse("2026-12-03T00:00:00Z");
const timestamp = new Date(now - 60000).toISOString();
const run = { id: 1, run_attempt: 1, status: "completed", conclusion: "success",
              workflow_id: 7, created_at: timestamp, updated_at: timestamp };
let listings = 0;
const artifactClient = {
  async listArtifacts() { listings++; return { artifacts: [] }; },
  async downloadArtifact() { assert.fail("No artifact should be downloaded"); },
};
async function scan(conclusion) {
  let id = 0;
  const jobs = ["", "repository_context / "].flatMap(prefix =>
    ["activation", "agent", "detection", "conclusion"].map(name => ({
      id: ++id, job_id: name, name: prefix + name, status: "completed", run_attempt: 1,
      conclusion: ["activation", "conclusion"].includes(name) ? "success" :
                  prefix ? "skipped" : name === "agent" ? conclusion : "skipped",
      started_at: timestamp, completed_at: timestamp,
    })));
  const github = { rest: { actions: {
    async getWorkflowRun() { return { data: { workflow_id: 7 } }; },
    async listJobsForWorkflowRun() { return { data: { jobs } }; },
  } } };
  const budget = { async request(operation) { return operation(); },
                   snapshot() { return { requests: 2 }; } };
  return scanDailyAIC({
    github, budget, artifactClient, getRunAIC,
    context: { repo: { owner: "example", repo: "project" }, runId: 99 },
    async listPage() { return { lookupMode: "workflow_id", sourceRunCount: 1,
                                response: { data: { workflow_runs: [run] } } }; },
    fallbackAIC: 1000, now, cachePath: path.join(process.argv[3], conclusion + ".jsonl"),
  });
}
(async () => {
  const skipped = (await scan("skipped")).countedRuns[0];
  assert.equal(skipped.aic, 0);
  assert.equal(skipped.accountingReason, "confirmed_zero");
  assert.equal(skipped.source, "recorded");
  assert.equal(listings, 0);
  const executed = (await scan("success")).countedRuns[0];
  assert.equal(executed.aic, 1000);
  assert.equal(executed.source, "estimated");
  assert.equal(listings, 1);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(
            ["node", "-", str(Path(os.environ["NFV_GH_AW_RUNTIME"]).resolve()), str(root.resolve())],
            input=script, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_lock_hardening_is_repeatable_and_only_removes_unused_grants(self):
        for path in INSTALL.BILLING_SCOPES:
            authored = (SOURCE.parents[1] / path).read_text(encoding="utf-8")
            lock_path = path.replace(".md", ".lock.yml")
            hardened = (SOURCE.parents[1] / lock_path).read_text(encoding="utf-8")
            generated = re.sub(
                r"(?ms)(^  (?:activation|conclusion):\n.*?^    permissions:\n)",
                r"\1      id-token: write # Request an OIDC token for authenticated services.\n",
                hardened,
            )
            self.assertEqual(generated.count("      id-token: write"), 2)
            self.assertEqual(INSTALL.harden_workflow_lock(generated, authored), hardened)
            self.assertEqual(INSTALL.harden_workflow_lock(hardened, authored), hardened)
            for feature in ("admission: true", "observability:", "connectors:", "id-token: write",
                            "experiments:", "github-app:", "workload-identity:"):
                with self.subTest(path=path, feature=feature), self.assertRaises(INSTALL.InstallError):
                    INSTALL.harden_workflow_lock(generated, authored.replace("---\n", f"---\n{feature}\n", 1))
            for unsafe in (
                generated.replace('"admission":false', '"admission":true'),
                generated.replace('"compiler_version":"v1.4.5"', '"compiler_version":"v1.4.6"'),
                generated + "\n  unexpected:\n    permissions:\n      id-token: write\n",
                generated + "\n        run: echo $ACTIONS_ID_TOKEN_REQUEST_TOKEN\n",
                generated + "\n        run: node connector_azure_oidc.cjs\n",
                generated + "\n        run: node conclusion_admission.cjs\n",
            ):
                with self.subTest(path=path), self.assertRaises(INSTALL.InstallError):
                    INSTALL.harden_workflow_lock(unsafe, authored)

    def test_hardening_validates_both_locks_before_writing_either(self):
        root = Path(__file__).parent / ".general-scratch" / uuid.uuid4().hex
        root.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, root)
        for path in INSTALL.WORKFLOW_FILES:
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((SOURCE.parents[1] / path).read_bytes())
        first = root / INSTALL.WORKFLOW_FILES[1]
        generated = first.read_text(encoding="utf-8").replace(
            "    permissions:\n", "    permissions:\n      id-token: write\n", 1)
        first.write_text(generated, encoding="utf-8", newline="\n")
        (root / INSTALL.WORKFLOW_FILES[3]).write_text("unexpected compiler output\n")
        with self.assertRaises(INSTALL.InstallError):
            INSTALL.harden_workflow_locks(root)
        self.assertEqual(first.read_text(encoding="utf-8"), generated)

    def run_case(self, phase="install", **case):
        trusted_ref = case.pop("trusted_ref", None)
        release_tag = case.pop("selected_release", None)
        model = case.pop("model", "approved-model")
        billing = case.pop("billing", None)
        backend = case.pop("backend", None)
        root = Path(__file__).parent / ".general-scratch" / uuid.uuid4().hex
        root.mkdir(parents=True)
        self.last_root = root
        self.addCleanup(shutil.rmtree, root)
        if case.get("existing_shared"):
            for path in INSTALL.SHARED_FILES:
                file = root / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"Existing asset with 2-hour schedule\r\n")
            file = root / INSTALL.ACTION_LOCK
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps({"entries": {"existing@v1": {"sha": "b" * 40}}}))
        if case.get("existing_attributes"):
            (root / ".gitattributes").write_bytes(b"* text=auto\n*.py text eol=lf\n")
        if case.get("existing_install"):
            installed = root / INSTALL.WORKFLOW_FILES[0]
            installed.parent.mkdir(parents=True)
            installed.write_text("Existing installation\n", encoding="utf-8")
        argv = ["--repository", "owner/project"]
        if phase == "install":
            if model is not None:
                argv += ["--model", model]
        else:
            argv += ["--verify-bootstrap" if phase == "guard" else "--enable-after-merge",
                     "--pull-request", "7"]
        if trusted_ref is not None:
            argv += ["--ref", trusted_ref]
        if release_tag is not None:
            argv += ["--release", release_tag]
        if billing is not None:
            argv += ["--billing", billing]
        if backend is not None:
            argv += ["--backend", backend]
        installer = INSTALL.Installer(INSTALL.options(argv))
        installer.root = root
        fake = FakeCLI(root, phase, **case)
        stdout, stderr = io.StringIO(), io.StringIO()
        error = None
        with patch.object(INSTALL.subprocess, "run", side_effect=fake), \
                patch.object(INSTALL.shutil, "which", return_value="/tools/fixture"), \
                patch.dict(os.environ, {"GH_HOST": "github.com"}), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                installer.execute()
            except INSTALL.InstallError as failure:
                error = str(failure)
        return error, fake.calls, stdout.getvalue()

    def test_install_pins_compiles_and_creates_only_a_guarded_draft(self):
        error, calls, output = self.run_case()
        self.assertIsNone(error)
        self.assertIn(["gh", "aw", "add", f"{INSTALL.PACKAGE}/workflow@{RELEASE}"], calls)
        self.assertIn(["gh", "aw", "compile", "nfv-source-context", "nfv-pr-review", "--approve"], calls)
        self.assertIn(f"NFV stable release: v0.1.0 -> {RELEASE}", output)
        self.assertEqual(sum("/releases/latest" in " ".join(call) for call in calls), 1)
        self.assertFalse(any(f"repos/{INSTALL.PACKAGE}/commits/" in call[-1] for call in calls))
        self.assertIn("--draft", next(call for call in calls if call[:3] == ["gh", "pr", "create"]))
        for name, value in (("NFV_MODEL", "approved-model"),):
            self.assertIn(["gh", "variable", "set", name, "--repo", "owner/project", "--body", value], calls)
        self.assertFalse(any(call[:4] == ["gh", "variable", "set", "NFV_RELEASE_SHA"] for call in calls))
        self.assertFalse(any(call[:2] == ["gh", "workflow"] for call in calls))
        self.assertFalse(any(call[:3] in (["gh", "workflow", "enable"], ["gh", "workflow", "run"],
                                         ["gh", "pr", "merge"]) for call in calls))
        staged = next(call for call in calls if call[:2] == ["git", "add"])
        self.assertEqual(set(staged[3:]), set(INSTALL.WORKFLOW_FILES) |
                         {".github/aw/actions-lock.json", ".gitattributes"})

    def test_omitted_model_installs_and_reads_back_default(self):
        error, calls, _ = self.run_case(model=None)
        self.assertIsNone(error)
        self.assertIn(["gh", "variable", "set", "NFV_MODEL", "--repo", "owner/project",
                       "--body", "claude-opus-5.5"], calls)
        self.assertIn(["gh", "variable", "get", "NFV_MODEL", "--repo", "owner/project"], calls)

    def test_selecting_backend_sets_and_reads_it_without_activating_or_starting_review(self):
        error, calls, _ = self.run_case(backend="lean")
        self.assertIsNone(error)
        self.assertIn(["gh", "variable", "set", "NFV_BACKEND", "--repo", "owner/project",
                       "--body", "lean"], calls)
        self.assertIn(["gh", "variable", "get", "NFV_BACKEND", "--repo", "owner/project"], calls)
        self.assertFalse(any(call[:2] == ["gh", "workflow"] for call in calls))
        error, calls, _ = self.run_case(backend="lean", wrong_backend_readback=True)
        self.assertIn("Variable read-back failed: NFV_BACKEND", error)
        self.assertFalse(any(call[:3] == ["gh", "pr", "create"] for call in calls))
        error, calls, _ = self.run_case(backend="lean", legacy_backend=True)
        self.assertIn("does not support --backend", error)
        self.assertFalse(any(call[:2] == ["git", "commit"] for call in calls))

    def test_explicit_model_preserves_override(self):
        error, calls, _ = self.run_case(model="gpt-5.6-sol")
        self.assertIsNone(error)
        self.assertIn(["gh", "variable", "set", "NFV_MODEL", "--repo", "owner/project",
                       "--body", "gpt-5.6-sol"], calls)
        self.assertNotIn(["gh", "variable", "set", "NFV_MODEL", "--repo", "owner/project",
                          "--body", "claude-opus-5.5"], calls)

    def test_explicit_organization_billing_needs_no_copilot_pat(self):
        error, calls, output = self.run_case(
            billing="organization", missing_secret=True, expected_billing="organization")
        self.assertIsNone(error)
        self.assertIn("organization billing", output)
        self.assertIn(["gh", "aw", "compile", "nfv-source-context", "nfv-pr-review", "--approve"], calls)

    def test_organization_billing_still_requires_org_owner(self):
        error, calls, _ = self.run_case(billing="organization", missing_secret=True, personal_repo=True)
        self.assertIn("organization-owned", error)
        self.assertFalse(any(call[:2] == ["git", "switch"] for call in calls))

    def test_public_installation_and_activation_need_only_billing_secrets(self):
        for phase in ("install", "enable"):
            for billing in ("pat", "organization"):
                with self.subTest(phase=phase, billing=billing):
                    error, calls, _ = self.run_case(
                        phase=phase, billing=billing if phase == "install" else None,
                        organization_billing=billing == "organization",
                        missing_secret=billing == "organization")
                    self.assertIsNone(error)
                    self.assertFalse(any(call[-1] == f"repos/{INSTALL.PACKAGE}" for call in calls))

    def test_legacy_releases_keep_pat_billing_but_cannot_select_organization(self):
        error, _, _ = self.run_case(legacy_billing=True)
        self.assertIsNone(error)
        error, _, _ = self.run_case(phase="enable", legacy_billing=True)
        self.assertIsNone(error)
        error, calls, _ = self.run_case(billing="organization", legacy_billing=True)
        self.assertIn("does not support selecting organization billing", error)
        self.assertFalse(any(call[:2] == ["git", "commit"] for call in calls))

    def test_invalid_checkout_or_missing_secret_does_not_mutate_repository(self):
        reasons = {
            "dirty": "checkout has local changes", "wrong_remote": "origin fetch and push URLs",
            "wrong_push": "origin fetch and push URLs", "wrong_branch": "Start from the target default branch",
            "missing_secret": "Missing COPILOT_GITHUB_TOKEN",
            "behind": "local default branch differs", "wrong_compiler": f"Use gh-aw {INSTALL.COMPILER}",
            "existing_install": "NFV files already exist",
        }
        for option, reason in reasons.items():
            with self.subTest(option=option):
                error, calls, _ = self.run_case(**{option: True})
                self.assertIn(reason, error)
                self.assertFalse(any(call[0] == "git" and call[1] in ("switch", "add", "commit", "push")
                                     or call[:3] == ["gh", "variable", "set"] for call in calls))

    def test_explicit_trusted_revision_bypasses_release_selection(self):
        for ref, encoded in (("release/candidate", "release%2Fcandidate"), ("b" * 40, "b" * 40)):
            with self.subTest(ref=ref):
                error, calls, _ = self.run_case(trusted_ref=ref)
                self.assertIsNone(error)
                resolutions = [call[-1] for call in calls if call[:2] == ["gh", "api"]
                               and f"repos/{INSTALL.PACKAGE}/commits/" in call[-1]]
                self.assertEqual([f"repos/{INSTALL.PACKAGE}/commits/{encoded}"], resolutions)
                self.assertIn(["gh", "aw", "add", f"{INSTALL.PACKAGE}/workflow@{RELEASE}"], calls)
                self.assertFalse(any("/releases/" in call[-1] for call in calls))

    def test_explicit_stable_release_uses_exact_tag_not_latest_or_target_branch(self):
        error, calls, output = self.run_case(selected_release="stable/1.0", release_tag="stable/1.0")
        self.assertIsNone(error)
        for endpoint in ("releases/tags/stable%2F1.0", "git/ref/tags/stable%2F1.0"):
            self.assertTrue(any(call[-1] == f"repos/{INSTALL.PACKAGE}/{endpoint}" for call in calls))
        self.assertIn(f"stable/1.0 -> {RELEASE}", output)
        self.assertFalse(any("/releases/latest" in call[-1] or "/commits/" in call[-1] for call in calls))

    def test_annotated_release_tags_are_peeled_to_commit(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                error, calls, output = self.run_case(annotated_tag=True, nested_tag=nested)
                self.assertIsNone(error)
                self.assertIn(f"v0.1.0 -> {RELEASE}", output)
                self.assertIn(["gh", "aw", "add", f"{INSTALL.PACKAGE}/workflow@{RELEASE}"], calls)
                self.assertEqual(sum("/git/tags/" in call[-1] for call in calls), 2 if nested else 1)

    def test_invalid_or_unavailable_stable_release_never_falls_back_or_installs(self):
        for case, reason in (
            ({"missing_release": True}, "No published stable release"),
            ({"draft_release": True}, "published stable"),
            ({"prerelease": True}, "published stable"),
            ({"release_tag": ""}, "exact tag"),
            ({"selected_release": "v9", "release_tag": "v0.1.0"}, "exact tag"),
            ({"missing_tag": True}, "Tag not found"),
            ({"release_sha": "abc"}, "full commit SHA"),
            ({"annotated_tag": True, "tag_type": "tree"}, "full commit SHA"),
            ({"tag_cycle": True}, "full commit SHA"),
            ({"trusted_ref": "bad", "release_sha": None}, "immutable NFV revision"),
        ):
            with self.subTest(case=case):
                error, calls, _ = self.run_case(**case)
                self.assertIn(reason, error)
                self.assertFalse(any(call[:2] == ["gh", "aw"] or call[:2] == ["git", "switch"]
                                     or call[:3] == ["gh", "variable", "set"] for call in calls))
                if "trusted_ref" not in case:
                    self.assertFalse(any(f"repos/{INSTALL.PACKAGE}/commits/" in call[-1] for call in calls))

    def test_malformed_release_and_tag_records_fail_explicitly(self):
        release = {"draft": False, "prerelease": False, "tag_name": "v1"}
        reference = {"ref": "refs/tags/v1", "object": {"type": "tag", "sha": RELEASE}}
        for records in ([None], [release, []], [release, {"ref": "refs/tags/v1"}],
                        [release, reference, None]):
            with self.subTest(records=records):
                installer = INSTALL.Installer(INSTALL.options(["--repository", "owner/project"]))
                with patch.object(installer, "api", side_effect=records), self.assertRaises(INSTALL.InstallError):
                    installer.resolve_release()

    def test_compiler_is_installed_only_when_absent(self):
        error, calls, _ = self.run_case(missing_extension=True)
        self.assertIsNone(error)
        self.assertIn(["gh", "extension", "install", "github/gh-aw", "--pin", INSTALL.COMPILER], calls)

    def test_selected_release_controls_compiler_not_running_installer(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                error, calls, _ = self.run_case(
                    release_tag="v0.1.1", release_installer='COMPILER = "v0.88.7"\n',
                    installed_compiler="v0.88.7", missing_extension=missing)
                self.assertIsNone(error)
                self.assertTrue(any(call[-1] == (
                    f"repos/{INSTALL.PACKAGE}/contents/workflow/install.py?ref={RELEASE}")
                    for call in calls))
                installs = [call for call in calls if call[:3] == ["gh", "extension", "install"]]
                self.assertEqual(installs, [
                    ["gh", "extension", "install", "github/gh-aw", "--pin", "v0.88.7"]
                ] if missing else [])
        error, calls, _ = self.run_case(release_installer='COMPILER = "v0.88.7"\n')
        self.assertIn("Use gh-aw v0.88.7", error)
        self.assertFalse(any(call[:2] == ["gh", "aw"] and call[2] != "version" for call in calls))

    def test_invalid_release_compiler_blocks_before_installation(self):
        for source in ("", 'COMPILER = "latest"\n', 'COMPILER = "v1.2.2"\n' * 2):
            with self.subTest(source=source):
                error, calls, _ = self.run_case(release_installer=source, missing_extension=True)
                self.assertIn("one exact gh-aw compiler pin", error)
                self.assertFalse(any(call[:2] in (["gh", "aw"], ["gh", "extension"])
                                     or call[:2] == ["git", "switch"] for call in calls))
        for record in (None, {}, {"type": "file", "encoding": "base64", "content": "!"},
                       {"type": "file", "encoding": "base64", "content": "/w=="}):
            with self.subTest(record=record):
                installer = INSTALL.Installer(INSTALL.options(["--repository", "owner/project"]))
                with patch.object(installer, "api", return_value=record), self.assertRaises(INSTALL.InstallError):
                    installer.release_compiler(RELEASE)

    def test_compiler_version_on_stderr_is_accepted_but_a_different_version_is_not(self):
        error, _, _ = self.run_case(version_stderr=True)
        self.assertIsNone(error)
        error, calls, _ = self.run_case(version_stderr=True, wrong_compiler=True)
        self.assertIn(f"Use gh-aw {INSTALL.COMPILER}", error)
        self.assertFalse(any(call[:2] == ["git", "switch"] for call in calls))

    def test_shared_assets_and_existing_action_pins_are_preserved(self):
        error, _, _ = self.run_case(existing_shared=True)
        self.assertIsNone(error)
        for path in INSTALL.SHARED_FILES:
            self.assertEqual((self.last_root / path).read_bytes(), b"Existing asset with 2-hour schedule\r\n")
        entries = json.loads((self.last_root / INSTALL.ACTION_LOCK).read_text())["entries"]
        self.assertEqual(entries["existing@v1"], {"sha": "b" * 40})
        self.assertIn(f"github/gh-aw-actions/setup@{INSTALL.COMPILER}", entries)

    def test_shared_assets_are_restored_on_compile_failure_or_pin_conflict(self):
        for case, reason in (({"compile_failure": True}, "Compilation rejected"),
                             ({"conflicting_action": True}, "Compiler changed an existing action pin")):
            with self.subTest(case=case):
                error, calls, _ = self.run_case(existing_shared=True, **case)
                self.assertIn(reason, error)
                for path in INSTALL.SHARED_FILES:
                    self.assertEqual((self.last_root / path).read_bytes(), b"Existing asset with 2-hour schedule\r\n")
                self.assertEqual(json.loads((self.last_root / INSTALL.ACTION_LOCK).read_text()),
                                 {"entries": {"existing@v1": {"sha": "b" * 40}}})
                self.assertFalse(any(call[:2] == ["git", "commit"] for call in calls))

    def test_preconfigured_runtime_or_missing_gate_cannot_bootstrap(self):
        for case, reason in (({"preconfigured_pin": True}, "NFV_RELEASE_SHA must be unset"),
                             ({"inherited_pin": True}, "applicable organization variables"),
                             ({"organization_variables_denied": True}, "HTTP 403"),
                             ({"missing_gate": True}, "activation gate")):
            with self.subTest(case=case):
                error, calls, _ = self.run_case(**case)
                self.assertIn(reason, error)
                self.assertFalse(any(call[:2] == ["git", "commit"] for call in calls))
                error, calls, _ = self.run_case(phase="guard", **case)
                self.assertIn(reason, error)
                self.assertFalse(any(call[:3] == ["gh", "workflow", "enable"] for call in calls))

    def test_admission_is_covered_by_source_and_compiled_bootstrap_gates(self):
        installer = INSTALL.Installer(INSTALL.options(["--repository", "owner/project"]))
        for path in (".github/workflows/nfv-pr-review.md",
                     ".github/workflows/nfv-pr-review.lock.yml"):
            for job in ("nfv_admission", "admission"):
                with self.subTest(path=path, job=job):
                    source = (SOURCE.parents[1] / path).read_text(encoding="utf-8")
                    source = source.replace("nfv_admission", job)
                    installer.check_activation_gate(source, path)
                    marker = f"\n  {job}:\n"
                    before, admission = source.split(marker, 1)
                    unsafe = before + marker + admission.replace(INSTALL.ACTIVATION_GATE, "true", 1)
                    with self.assertRaisesRegex(INSTALL.InstallError, "activation gate"):
                        installer.check_activation_gate(unsafe, path)

    def test_missing_or_invalid_compiled_action_lock_is_not_committed(self):
        for existing in (False, True):
            for case, reason in (({"missing_action_lock": True}, "did not produce the shared"),
                                 ({"invalid_action_lock": True}, "Invalid shared gh-aw action lock")):
                with self.subTest(existing=existing, case=case):
                    error, calls, _ = self.run_case(existing_shared=existing, **case)
                    self.assertIn(reason, error)
                    self.assertFalse(any(call[:2] == ["git", "commit"] for call in calls))
                    if existing:
                        self.assertEqual(json.loads((self.last_root / INSTALL.ACTION_LOCK).read_text()),
                                         {"entries": {"existing@v1": {"sha": "b" * 40}}})

    def test_activation_registration_disable_and_pin_readback_failures_do_not_enable(self):
        for case, reason in (({"unregistered": True}, "not confirmed disabled"),
                             ({"disable_ineffective": True}, "not confirmed disabled"),
                             ({"pin_readback_failure": True}, "Runtime pin read-back failed")):
            with self.subTest(case=case):
                error, calls, _ = self.run_case(phase="enable", **case)
                self.assertIn(reason, error)
                self.assertFalse(any(call[:3] == ["gh", "workflow", "enable"] for call in calls))

    def test_public_nfv_needs_only_copilot_secret(self):
        error, _, _ = self.run_case(public_nfv=True)
        self.assertIsNone(error)

    def test_bad_generated_files_or_compile_failure_are_not_committed(self):
        reasons = {
            "unexpected_file": "Unexpected installer change", "bad_attributes": "Unexpected .gitattributes rule",
            "unexpected_staged": "Unexpected staged installer changes",
            "compile_failure": "Compilation rejected", "wrong_package": "Installed package and runtime pin differ",
            "ignored_workflow": "Generated workflow is excluded from the Git changes",
            "missing_workflow": "Installation did not produce",
        }
        for option, reason in reasons.items():
            with self.subTest(option=option):
                error, calls, _ = self.run_case(**{option: True})
                self.assertIn(reason, error)
                self.assertFalse(any(call[0] == "git" and call[1] in ("commit", "push") for call in calls))

    def test_unregistered_reviewer_can_install_without_enabling_inference(self):
        error, calls, output = self.run_case(unregistered=True)
        self.assertIsNone(error)
        self.assertIn("gated off", output)
        self.assertIn("--draft", next(call for call in calls if call[:3] == ["gh", "pr", "create"]))
        self.assertFalse(any(call[:2] == ["gh", "workflow"] for call in calls))
        self.assertFalse(any(call[:4] == ["gh", "variable", "set", "NFV_RELEASE_SHA"] for call in calls))

    def test_bootstrap_guard_can_be_retried_without_reinstalling(self):
        error, calls, _ = self.run_case(phase="guard")
        self.assertIsNone(error)
        self.assertFalse(any(call[:2] == ["gh", "workflow"] for call in calls))
        self.assertFalse(any(call[:2] == ["gh", "aw"] or call[:3] == ["gh", "variable", "set"]
                             for call in calls))

    def test_enable_requires_merge_and_matching_package_and_pin(self):
        reasons = {
            "unmerged": "only after the installation PR is merged", "wrong_pin": "runtime pin does not match",
            "wrong_package": "installed package pin does not match", "detached_merge": "merge is not retained",
            "missing_secret": "Missing COPILOT_GITHUB_TOKEN", "missing_lock": "HTTP 404",
        }
        for option, reason in reasons.items():
            with self.subTest(option=option):
                error, calls, _ = self.run_case(phase="enable", **{option: True})
                self.assertIn(reason, error)
                self.assertFalse(any(call[:3] == ["gh", "workflow", "enable"] for call in calls))

    def test_enable_after_merge_never_dispatches_or_changes_checkout(self):
        error, calls, _ = self.run_case(phase="enable")
        self.assertIsNone(error)
        self.assertIn(["gh", "workflow", "enable", INSTALL.WORKFLOW, "--repo", "owner/project"], calls)
        pin_set = calls.index(["gh", "variable", "set", "NFV_RELEASE_SHA", "--repo", "owner/project", "--body", RELEASE])
        disabled = calls.index(["gh", "workflow", "disable", INSTALL.WORKFLOW, "--repo", "owner/project"])
        enabled = calls.index(["gh", "workflow", "enable", INSTALL.WORKFLOW, "--repo", "owner/project"])
        self.assertLess(disabled, pin_set)
        self.assertLess(pin_set, enabled)
        self.assertFalse(any(call[0] == "git" and call[1] in ("fetch", "switch", "commit", "push")
                             or call[:3] == ["gh", "workflow", "run"]
                             for call in calls))

    def test_activation_reads_organization_billing_from_merged_workflows_without_pat(self):
        error, calls, output = self.run_case(phase="enable", organization_billing=True, missing_secret=True)
        self.assertIsNone(error)
        self.assertIn("organization billing", output)
        self.assertIn(["gh", "workflow", "enable", INSTALL.WORKFLOW, "--repo", "owner/project"], calls)

    def test_activation_rejects_mixed_billing_without_falling_back_to_pat(self):
        for case, reason in (({"mismatched_billing": True}, "disagree on Copilot billing"),
                             ({"invalid_billing": True}, "inconsistent Copilot billing"),
                             ({"organization_billing": True, "personal_repo": True}, "organization-owned")):
            with self.subTest(case=case):
                error, calls, _ = self.run_case(phase="enable", **case)
                self.assertIn(reason, error)
                self.assertFalse(any(call[:3] == ["gh", "workflow", "enable"] for call in calls))

    def test_enable_reports_failed_state_readback(self):
        error, _, _ = self.run_case(phase="enable", enable_ineffective=True)
        self.assertIn("NFV enablement was not confirmed", error)

    def test_variable_readback_failure_does_not_publish_or_create_pr(self):
        error, calls, _ = self.run_case(wrong_model_readback=True)
        self.assertIn("Variable read-back failed: NFV_MODEL", error)
        self.assertFalse(any(call[:2] == ["git", "push"] or call[:3] == ["gh", "pr", "create"]
                             for call in calls))

    def test_existing_gitattributes_rules_are_preserved(self):
        error, _, _ = self.run_case(existing_attributes=True)
        self.assertIsNone(error)
        error, calls, _ = self.run_case(existing_attributes=True, overwrite_attributes=True)
        self.assertIn("Unexpected .gitattributes edits", error)
        self.assertFalse(any(call[:2] == ["git", "commit"] for call in calls))

    def test_non_draft_bootstrap_pr_is_rejected(self):
        error, calls, _ = self.run_case(phase="guard", not_draft=True)
        self.assertIn("requires an open draft installation PR", error)
        self.assertFalse(any(call[:3] == ["gh", "workflow", "enable"] for call in calls))

    def test_invalid_cli_combinations_fail_before_commands(self):
        for argv in (
            ["--repository", "owner/project", "--enable-after-merge"],
            ["--repository", "owner/project", "--verify-bootstrap", "--pull-request", "0"],
            ["--repository", "https://github.com/owner/project", "--model", "approved"],
            ["--repository", "owner/project", "--model", "not a model"],
            ["--repository", "owner/project", "--model", ""],
            ["--repository", "owner/project", "--enable-after-merge", "--pull-request", "7",
             "--model", "gpt-5.6-sol"],
            ["--repository", "owner/project", "--enable-after-merge", "--pull-request", "7",
             "--billing", "organization"],
            ["--repository", "owner/project", "--billing", "automatic"],
            ["--repository", "owner/project", "--release", "v0.1.0", "--ref", "HEAD"],
            ["--repository", "owner/project", "--release", ""],
            ["--repository", "owner/project", "--ref", ""],
        ):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                INSTALL.options(argv)

    def test_native_runner_preserves_arguments_and_surfaces_errors(self):
        installer = INSTALL.Installer(INSTALL.options(["--repository", "owner/project", "--model", "approved"]))
        values = ["argument with spaces", "$(not a command)", "a'b", 'a"b']
        result = installer.run(sys.executable, "-c", "import json,sys; print(json.dumps(sys.argv[1:]))", *values)
        self.assertEqual(json.loads(result), values)
        with self.assertRaisesRegex(INSTALL.InstallError, "explicit failure"):
            installer.run(sys.executable, "-c", "import sys; sys.stderr.write('explicit failure'); sys.exit(3)")

    def test_native_runner_combines_version_output_only_when_requested(self):
        installer = INSTALL.Installer(INSTALL.options(["--repository", "owner/project"]))
        script = "import sys; print('[]'); sys.stderr.write('gh aw version v1.2.2\\n')"
        with redirect_stderr(io.StringIO()):
            result = installer.run(sys.executable, "-c", script)
            combined = installer.run(sys.executable, "-c", script, combined_output=True)
        self.assertEqual(json.loads(result), [])
        self.assertIn("gh aw version v1.2.2", combined)


if __name__ == "__main__":
    unittest.main()
