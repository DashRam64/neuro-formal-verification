# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path
import hashlib
import importlib.util
import json
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
DATA_COLLECTION = (
    "Data Collection. The software may collect information about you and your use "
    "of the software and send it to Microsoft. Microsoft may use this information "
    "to provide services and improve our products and services. You may turn off "
    "the telemetry as described in the repository. There are also some features "
    "in the software that may enable you and Microsoft to collect data from users "
    "of your applications. If you use these features, you must comply with "
    "applicable law, including providing appropriate notices to users of your "
    "applications together with a copy of Microsoft's privacy statement. Our "
    "privacy statement is located at https://go.microsoft.com/fwlink/?LinkID=824704. "
    "You can learn more about data collection and use in the help documentation "
    "and our privacy statement. Your use of the software operates as your consent "
    "to these practices."
)


class ReleaseTests(unittest.TestCase):
    def test_readme_overview_contains_description_and_two_components(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        opening = readme.split("# Neuro-Formal Verification\n\n", 1)[1]
        introduction, components = opening.split("This repository provides two artefacts:\n\n", 1)
        self.assertTrue(any(
            paragraph.startswith("Neuro-Formal Verification (NFV) ")
            for paragraph in introduction.split("\n\n")
        ))
        bullets = [line for line in components.split("\n\n", 1)[0].splitlines()
                   if line.startswith("- ")]
        self.assertEqual(len(bullets), 2)
        self.assertIn("https://arxiv.org/abs/2608.21516", bullets[0])
        self.assertIn("reviewer", bullets[1])
        for link in ("paper/README.md", "workflow/README.md"):
            self.assertIn(f"]({link})", components.split("\n\n", 1)[0])
        self.assertIn("```bibtex\n", readme)

    def test_named_mit_license_and_compatibility_copy(self):
        license_text = (ROOT / "LICENSE.TXT").read_bytes()
        self.assertEqual((ROOT / "LICENSE").read_bytes(), license_text)
        text = license_text.decode("utf-8")
        self.assertLess(text.index("Neuro-Formal Verification"), text.index("Copyright"))
        self.assertIn("MIT License", text)
        self.assertIn("Copyright (c) Microsoft Corporation.", text)
        self.assertIn("Permission is hereby granted, free of charge", text)
        self.assertIn('THE SOFTWARE IS PROVIDED "AS IS"', text)

    def test_required_readme_and_contribution_notices(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for required in (
            "https://opensource.microsoft.com/codeofconduct/",
            "https://www.microsoft.com/legal/intellectualproperty/trademarks/usage/general",
            "[SECURITY.md](SECURITY.md)",
            "[PRIVACY](PRIVACY)",
            "[MIT license](LICENSE.TXT)",
        ):
            self.assertIn(required, readme)
        contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        self.assertIn("license/cla", contributing)
        self.assertIn("automatically determines", contributing)
        self.assertIn("Maintainers must not merge", contributing)
        self.assertIn("python -m unittest discover -s tests", contributing)
        self.assertIn("[AGENTS.md](AGENTS.md)", contributing)
        for required in (
            "naming clearance", "authoring-team permission", "legal/IP",
            "Microsoft organization", "not release approval",
        ):
            self.assertIn(required, contributing)

    def test_privacy_notice_and_opt_out_instructions(self):
        privacy = (ROOT / "PRIVACY").read_text(encoding="utf-8")
        self.assertIn(DATA_COLLECTION, " ".join(privacy.split()))
        for required in (
            "GH_AW_DEFAULT_OTLP_ENDPOINT",
            "--disable-client-telemetry",
            "DOTNET_CLI_TELEMETRY_OPTOUT=1",
            "service-side",
            "cancel active/queued runs",
        ):
            self.assertIn(required, privacy)
        onboarding = (ROOT / "workflow" / "ONBOARDING.md").read_text(encoding="utf-8")
        self.assertIn("../PRIVACY", onboarding)

    def test_core_package_includes_release_notices(self):
        config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(config["project"]["license"], "MIT")
        for name in (
            "LICENSE.TXT", "LICENSE", "NOTICE.txt", "PRIVACY",
            "paper/DATA_LICENSE.md", "paper/DATA_PROVENANCE.md",
        ):
            self.assertIn(name, config["project"]["license-files"])
            self.assertTrue((ROOT / name).is_file())
        workflow_config = tomllib.loads(
            (ROOT / "workflow" / "pyproject.toml").read_text(encoding="utf-8")
        )
        self.assertIn("licenses/*", workflow_config["project"]["license-files"])

    def test_incorporated_component_notices_are_retained(self):
        notice = (ROOT / "NOTICE.txt").read_text(encoding="utf-8")
        for name in (
            "paper/licenses/microsoft-intent-formalization-LICENSE",
            "paper/licenses/microsoft-intent-formalization-evalplus-LICENSE",
            "paper/licenses/openai-human-eval-LICENSE",
            "workflow/licenses/github-gh-aw-LICENSE",
        ):
            self.assertIn(name, notice)
            self.assertTrue(ROOT.joinpath(*name.split("/")).is_file())

    def test_dataset_license_is_scoped_separately_from_code(self):
        license_text = (ROOT / "paper" / "DATA_LICENSE.md").read_text(encoding="utf-8")
        self.assertTrue(license_text.startswith(
            "# Community Data License Agreement - Permissive - Version 2.0\n"
        ))
        self.assertIn("makes available the text of this agreement with the shared Data", license_text)
        for name in ("README.md", "paper/README.md", "paper/DATA_PROVENANCE.md",
                     "TRANSPARENCY.md", "NOTICE.txt"):
            with self.subTest(path=name):
                text = (ROOT / name).read_text(encoding="utf-8")
                self.assertIn("CDLA-Permissive-2.0", text)
                self.assertIn("DATA_LICENSE.md", text)
                self.assertIn("MIT", text)
        provenance = (ROOT / "paper" / "DATA_PROVENANCE.md").read_text(encoding="utf-8")
        self.assertIn("not a replacement", provenance)
        self.assertIn("retained experiment results are not relicensed", provenance)

    def test_documentation_uses_review_terminology(self):
        if not (ROOT / ".git").exists():
            self.skipTest("Documentation inventory requires Git metadata")
        paths = subprocess.check_output(
            ["git", "ls-files", "-z"], cwd=ROOT, text=True
        ).split("\0")
        for name in filter(None, paths):
            path = ROOT.joinpath(*name.split("/"))
            if path.suffix.lower() in {".md", ".rst"} or name in {"PRIVACY", "NOTICE.txt"}:
                with self.subTest(path=name):
                    text = path.read_text(encoding="utf-8")
                    self.assertNotRegex(text, r"(?i)audit")
                    self.assertNotRegex(text, r"(?i)(?<!neuro-)formal code review")

    def test_tracked_source_headers_and_no_prebuilt_runtime_binaries(self):
        if not (ROOT / ".git").exists():
            self.skipTest("Tracked-source audit requires Git metadata")
        paths = subprocess.check_output(
            ["git", "ls-files", "-z"], cwd=ROOT, text=True
        ).split("\0")
        manifest = json.loads((ROOT / "paper" / "manifest.json").read_text(encoding="utf-8"))
        frozen_tooling = {
            item["destination"]: item["release_sha256"]
            for item in manifest["files"]
            if item["destination"].startswith("paper/data/")
            and item["destination"].endswith(".py")
        }
        binary_extensions = {
            ".exe", ".dll", ".so", ".dylib", ".o", ".obj", ".a", ".lib",
            ".class", ".jar", ".war", ".pyc", ".whl", ".nupkg", ".pdb",
        }
        for name in filter(None, paths):
            path = ROOT.joinpath(*name.split("/"))
            with self.subTest(path=name):
                self.assertNotIn(path.suffix.lower(), binary_extensions)
                is_source = path.suffix in {
                    ".py", ".cjs", ".js", ".ts", ".sh", ".ps1",
                    ".yml", ".yaml", ".toml",
                } or name in {
                    ".github/skills/nfv-pr-review/SKILL.md",
                    ".github/aw/actions-lock.json",
                } or (name.startswith("workflow/src/") and path.suffix == ".txt")
                if is_source:
                    header = "\n".join(path.read_text(encoding="utf-8").splitlines()[:8])
                    sidecar = Path(str(path) + ".license")
                    if sidecar.is_file():
                        header += "\n" + sidecar.read_text(encoding="utf-8")
                    if name in frozen_tooling:
                        self.assertEqual(
                            hashlib.sha256(path.read_bytes()).hexdigest(),
                            frozen_tooling[name],
                        )
                    self.assertIn("Copyright (c) Microsoft Corporation.", header)
                    self.assertIn("Licensed under the MIT License.", header)


class DispatchReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("nfv_release", ROOT / "workflow" / "release.py")
        cls.release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.release)

    def stable(self, tag, **overrides):
        return {"tag_name": tag, "draft": False, "prerelease": False, **overrides}

    def test_numeric_version_bumps_ignore_unpublished_and_prerelease_versions(self):
        releases = [
            self.stable("v1.9.9"), self.stable("v1.10.3"), self.stable("v0.99.99"),
            self.stable("v9.0.0", draft=True), self.stable("v8.0.0", prerelease=True),
            self.stable("v7.0.0-rc.1"), self.stable("v01.0.0"),
        ]
        for bump, expected in (("patch", "v1.10.4"), ("minor", "v1.11.0"), ("major", "v2.0.0")):
            with self.subTest(bump=bump):
                self.assertEqual(self.release.next_tag(releases, bump), expected)
        with self.assertRaises(ValueError):
            self.release.next_tag([], "patch")
        with self.assertRaises(ValueError):
            self.release.next_tag(releases, "invalid")

    def environment(self):
        return {
            "GITHUB_REPOSITORY": self.release.REPOSITORY, "GITHUB_REF": "refs/heads/dev",
            "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_SHA": "a" * 40,
            "GITHUB_RUN_ATTEMPT": "1", "RELEASE_APPROVALS_COMPLETE": "true", "RELEASE_BUMP": "patch",
        }

    def test_only_approved_manual_dev_dispatches_reach_the_api(self):
        for key, value in (("GITHUB_REPOSITORY", "other/repo"), ("GITHUB_REF", "refs/heads/feature"),
                           ("GITHUB_EVENT_NAME", "push"), ("RELEASE_APPROVALS_COMPLETE", "false"),
                           ("GITHUB_SHA", "dev"), ("GITHUB_RUN_ATTEMPT", "2")):
            with self.subTest(key=key), patch.object(self.release, "api") as api:
                environment = self.environment()
                environment[key] = value
                with self.assertRaises(ValueError):
                    self.release.publish(environment)
                api.assert_not_called()

    def responses(self, **run_overrides):
        run = {"id": 10, "head_sha": "a" * 40, "head_branch": "dev", "event": "push",
               "status": "completed", "conclusion": "success", **run_overrides}
        return [
            {"object": {"sha": "a" * 40}},
            [{"workflow_runs": [run]}],
            [[self.stable("v0.1.2")]],
            [],
            {"object": {"sha": "a" * 40}},
            {"ref": "refs/tags/v0.1.3", "object": {"type": "commit", "sha": "a" * 40}},
            {"id": 13},
            {"object": {"type": "commit", "sha": "a" * 40}},
            {"html_url": "https://github.com/microsoft/neuro-formal-verification/releases/tag/v0.1.3"},
            {"object": {"type": "commit", "sha": "a" * 40}},
        ]

    def test_release_uses_frozen_sha_and_verifies_published_tag(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(self.release, "api", side_effect=self.responses()) as api:
            environment = {**self.environment(), "GITHUB_STEP_SUMMARY": str(Path(temporary) / "summary")}
            self.release.publish(environment)
            self.assertEqual(api.call_args_list[5].args[1],
                             {"ref": "refs/tags/v0.1.3", "sha": "a" * 40})
            payload = api.call_args_list[6].args[1]
            self.assertEqual(payload["tag_name"], "v0.1.3")
            self.assertEqual(payload["target_commitish"], "a" * 40)
            self.assertTrue(payload["generate_release_notes"])
            self.assertTrue(payload["draft"])
            self.assertEqual(api.call_args_list[8].args[1], {"draft": False, "make_latest": "true"})
            self.assertEqual(api.call_args_list[8].kwargs, {"method": "PATCH"})
            self.assertIn("v0.1.3", Path(environment["GITHUB_STEP_SUMMARY"]).read_text())

    def test_no_publication_without_successful_matching_ci_or_with_conflicting_tag(self):
        cases = []
        for overrides in ({"conclusion": "failure"}, {"status": "in_progress", "conclusion": None},
                          {"head_sha": "b" * 40}):
            cases.append(self.responses(**overrides))
        missing = self.responses()
        missing[1] = [{"workflow_runs": []}]
        cases.append(missing)
        rerun = self.responses()
        rerun[1][0]["workflow_runs"].append({
            **rerun[1][0]["workflow_runs"][0], "id": 11, "conclusion": "failure",
        })
        cases.append(rerun)
        collision = self.responses()
        collision[3] = [{"ref": "refs/tags/v0.1.3"}]
        cases.append(collision)
        for index in (0, 4):
            changed = self.responses()
            changed[index] = {"object": {"sha": "b" * 40}}
            cases.append(changed)
        for index, responses in enumerate(cases):
            with self.subTest(case=index), patch.object(self.release, "api", side_effect=responses) as api:
                with self.assertRaises(ValueError):
                    self.release.publish(self.environment())
                self.assertTrue(all(len(call.args) == 1 for call in api.call_args_list))

    def test_competing_tag_creation_fails_without_creating_a_release(self):
        responses = self.responses()[:5] + [RuntimeError("Reference already exists")]
        with patch.object(self.release, "api", side_effect=responses) as api:
            with self.assertRaisesRegex(RuntimeError, "Reference already exists"):
                self.release.publish(self.environment())
            self.assertEqual(api.call_count, 6)
            self.assertEqual(sum(len(call.args) == 2 for call in api.call_args_list), 1)

    def test_draft_tag_mismatch_never_promotes_the_release(self):
        responses = self.responses()
        responses[7]["object"]["sha"] = "b" * 40
        with patch.object(self.release, "api", side_effect=responses) as api:
            with self.assertRaisesRegex(ValueError, "does not resolve"):
                self.release.publish(self.environment())
            self.assertEqual(api.call_count, 8)
            self.assertFalse(any(call.kwargs.get("method") == "PATCH" for call in api.call_args_list))

    def test_published_tag_mismatch_fails_without_retrying_or_moving_it(self):
        responses = self.responses()
        responses[-1]["object"]["sha"] = "b" * 40
        with patch.object(self.release, "api", side_effect=responses) as api:
            with self.assertRaisesRegex(ValueError, "does not resolve"):
                self.release.publish(self.environment())
            self.assertEqual(sum(call.kwargs.get("method") == "PATCH" for call in api.call_args_list), 1)


if __name__ == "__main__":
    unittest.main()
