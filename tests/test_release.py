# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path
import hashlib
import io
import json
import subprocess
import tempfile
import textwrap
import tomllib
import types
import unittest
import urllib.error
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
        path = ROOT / ".github" / "workflows" / "release.yml"
        block = path.read_text(encoding="utf-8").split("        run: &release-code |\n", 1)[1]
        shell = textwrap.dedent(block.split("\n  release:\n", 1)[0])
        command, code = shell.split("\n", 1)
        if command != "python3 - <<'PY'":
            raise AssertionError("Unexpected inline release interpreter")
        code = code.rsplit("\nPY", 1)[0]
        cls.release = types.ModuleType("nfv_release")
        exec(compile(code, str(path), "exec"), cls.release.__dict__)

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
            "GITHUB_REPOSITORY_ID": str(self.release.REPOSITORY_ID),
            "GITHUB_ACTOR": "maintainer", "GITHUB_TRIGGERING_ACTOR": "maintainer",
            "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_SHA": "a" * 40,
            "GITHUB_RUN_ATTEMPT": "1", "RELEASE_BUMP": "patch",
        }

    def test_only_manual_dev_dispatches_reach_the_api(self):
        for key, value in (("GITHUB_REPOSITORY", "other/repo"), ("GITHUB_REF", "refs/heads/feature"),
                           ("GITHUB_REPOSITORY_ID", "999"),
                           ("GITHUB_EVENT_NAME", "push"),
                           ("GITHUB_SHA", "dev"), ("GITHUB_RUN_ATTEMPT", "2")):
            with self.subTest(key=key), patch.object(self.release, "api") as api:
                environment = self.environment()
                environment[key] = value
                with self.assertRaises(ValueError):
                    self.release.publish(environment)
                api.assert_not_called()

    def test_only_admin_and_maintain_roles_are_authorized(self):
        repository = {"id": self.release.REPOSITORY_ID, "fork": False}
        for role, permission in (("admin", "admin"), ("maintain", "write")):
            with self.subTest(role=role), patch.object(
                self.release, "api", side_effect=[repository, {"role_name": role, "permission": permission}],
            ) as api:
                self.release.authorize(self.environment())
                self.assertEqual(api.call_count, 2)
        for result in ({"role_name": "write", "permission": "write"}, {"role_name": "triage"},
                       {"role_name": "read"}, {"role_name": "custom"}, {"permission": "admin"}, {}):
            with self.subTest(result=result), patch.object(
                self.release, "api", side_effect=[repository, result],
            ):
                with self.assertRaisesRegex(ValueError, "admin or maintain"):
                    self.release.authorize(self.environment())

    def test_forks_and_each_actor_are_checked_fail_closed(self):
        for repository in ({"id": self.release.REPOSITORY_ID, "fork": True},
                           {"id": 999, "fork": False}):
            with self.subTest(repository=repository), patch.object(
                self.release, "api", return_value=repository,
            ) as api:
                with self.assertRaisesRegex(ValueError, "disabled in forks"):
                    self.release.authorize(self.environment())
                self.assertEqual(api.call_count, 1)
        responses = [{"id": self.release.REPOSITORY_ID, "fork": False},
                     {"role_name": "maintain"}, {"role_name": "write"}]
        for key in ("GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR"):
            environment = {**self.environment(), key: "other"}
            with self.subTest(key=key), patch.object(self.release, "api", side_effect=responses) as api:
                with self.assertRaisesRegex(ValueError, "other must have"):
                    self.release.publish(environment)
                self.assertTrue(all(len(call.args) == 1 for call in api.call_args_list))
        with patch.object(self.release, "api", side_effect=RuntimeError("Permission lookup denied")):
            with self.assertRaisesRegex(RuntimeError, "Permission lookup denied"):
                self.release.publish(self.environment())

    def test_publication_rechecks_roles_after_read_only_authorization(self):
        repository = {"id": self.release.REPOSITORY_ID, "fork": False}
        responses = [repository, {"role_name": "maintain"}, repository, {"role_name": "write"}]
        with patch.object(self.release, "api", side_effect=responses) as api:
            self.release.authorize(self.environment())
            with self.assertRaisesRegex(ValueError, "admin or maintain"):
                self.release.publish(self.environment())
            self.assertTrue(all(len(call.args) == 1 for call in api.call_args_list))

    def responses(self, **run_overrides):
        run = {"id": 10, "head_sha": "a" * 40, "head_branch": "dev", "event": "push",
               "status": "completed", "conclusion": "success", **run_overrides}
        return [
            {"id": self.release.REPOSITORY_ID, "fork": False},
            {"role_name": "maintain", "permission": "write"},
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
            self.assertEqual(api.call_args_list[7].args[1],
                             {"ref": "refs/tags/v0.1.3", "sha": "a" * 40})
            payload = api.call_args_list[8].args[1]
            self.assertEqual(payload["tag_name"], "v0.1.3")
            self.assertEqual(payload["target_commitish"], "a" * 40)
            self.assertTrue(payload["generate_release_notes"])
            self.assertTrue(payload["draft"])
            self.assertEqual(api.call_args_list[10].args[1], {"draft": False, "make_latest": "true"})
            self.assertEqual(api.call_args_list[10].kwargs, {"method": "PATCH"})
            self.assertIn("v0.1.3", Path(environment["GITHUB_STEP_SUMMARY"]).read_text())

    def test_no_publication_without_successful_matching_ci_or_with_conflicting_tag(self):
        cases = []
        for overrides in ({"conclusion": "failure"}, {"status": "in_progress", "conclusion": None},
                          {"head_sha": "b" * 40}):
            cases.append(self.responses(**overrides))
        missing = self.responses()
        missing[3] = [{"workflow_runs": []}]
        cases.append(missing)
        rerun = self.responses()
        rerun[3][0]["workflow_runs"].append({
            **rerun[3][0]["workflow_runs"][0], "id": 11, "conclusion": "failure",
        })
        cases.append(rerun)
        collision = self.responses()
        collision[5] = [{"ref": "refs/tags/v0.1.3"}]
        cases.append(collision)
        for index in (2, 6):
            changed = self.responses()
            changed[index] = {"object": {"sha": "b" * 40}}
            cases.append(changed)
        for index, responses in enumerate(cases):
            with self.subTest(case=index), patch.object(self.release, "api", side_effect=responses) as api:
                with self.assertRaises(ValueError):
                    self.release.publish(self.environment())
                self.assertTrue(all(len(call.args) == 1 for call in api.call_args_list))

    def test_competing_tag_creation_fails_without_creating_a_release(self):
        responses = self.responses()[:7] + [RuntimeError("Reference already exists")]
        with patch.object(self.release, "api", side_effect=responses) as api:
            with self.assertRaisesRegex(RuntimeError, "Reference already exists"):
                self.release.publish(self.environment())
            self.assertEqual(api.call_count, 8)
            self.assertEqual(sum(len(call.args) == 2 for call in api.call_args_list), 1)

    def test_draft_tag_mismatch_never_promotes_the_release(self):
        responses = self.responses()
        responses[9]["object"]["sha"] = "b" * 40
        with patch.object(self.release, "api", side_effect=responses) as api:
            with self.assertRaisesRegex(ValueError, "does not resolve"):
                self.release.publish(self.environment())
            self.assertEqual(api.call_count, 10)
            self.assertFalse(any(call.kwargs.get("method") == "PATCH" for call in api.call_args_list))

    def test_published_tag_mismatch_fails_without_retrying_or_moving_it(self):
        responses = self.responses()
        responses[-1]["object"]["sha"] = "b" * 40
        with patch.object(self.release, "api", side_effect=responses) as api:
            with self.assertRaisesRegex(ValueError, "does not resolve"):
                self.release.publish(self.environment())
            self.assertEqual(sum(call.kwargs.get("method") == "PATCH" for call in api.call_args_list), 1)


class ContainerPublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ROOT / ".github" / "workflows" / "publish-container.yml"
        source = path.read_text(encoding="utf-8")
        block = source.split("        run: &check-release |\n", 1)[1]
        shell = textwrap.dedent(block.split("\n  build:\n", 1)[0])
        code = shell.split("\n", 1)[1].rsplit("\nPY", 1)[0]
        cls.publisher = types.ModuleType("nfv_container")
        exec(compile(code, str(path), "exec"), cls.publisher.__dict__)

    def environment(self):
        return {
            "GITHUB_REPOSITORY": "microsoft/neuro-formal-verification",
            "GITHUB_REPOSITORY_ID": "1361070317", "GITHUB_REF": "refs/heads/dev",
            "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_ACTOR": "maintainer", "GITHUB_TRIGGERING_ACTOR": "maintainer",
            "RELEASE_TAG": "v0.2.0",
        }

    def responses(self):
        return [
            {"id": 1361070317, "fork": False},
            {"role_name": "maintain", "permission": "write"},
            {"draft": False, "prerelease": False, "tag_name": "v0.2.0"},
            {"object": {"type": "commit", "sha": "a" * 40}},
            {"status": "ahead"},
            {"workflow_runs": [{"id": 10, "head_sha": "a" * 40, "head_branch": "dev",
                                "event": "push", "status": "completed", "conclusion": "success"}]},
        ]

    def test_publication_resolves_stable_release_once_and_binds_later_checks(self):
        for role in ("admin", "maintain"):
            responses = self.responses()
            responses[1]["role_name"] = role
            with self.subTest(role=role), patch.object(self.publisher, "api", side_effect=responses):
                self.assertEqual(self.publisher.check(self.environment()), ("a" * 40, "v0.2.0"))
        with patch.object(self.publisher, "api", side_effect=self.responses()):
            with self.assertRaisesRegex(ValueError, "changed after authorization"):
                self.publisher.check({**self.environment(), "EXPECTED_SHA": "b" * 40})

    def test_untrusted_dispatches_and_tags_fail_before_api_access(self):
        for key, value in (
            ("GITHUB_REPOSITORY", "fork/nfv"), ("GITHUB_REPOSITORY_ID", "999"),
            ("GITHUB_REF", "refs/tags/v0.2.0"), ("GITHUB_EVENT_NAME", "release"),
            ("GITHUB_RUN_ATTEMPT", "2"), ("RELEASE_TAG", "dev"),
            ("RELEASE_TAG", "v0.2.0-rc.1"), ("RELEASE_TAG", "v0.2.0\ninjected=value"),
        ):
            with self.subTest(key=key, value=value), patch.object(self.publisher, "api") as api:
                with self.assertRaises(ValueError):
                    self.publisher.check({**self.environment(), key: value})
                api.assert_not_called()

    def test_unauthorized_roles_forks_unpublished_releases_and_invalid_ci_fail_closed(self):
        cases = []
        for index, field, value in (
            (0, "fork", True), (0, "id", 999), (1, "role_name", "write"),
            (1, "role_name", "custom"), (2, "draft", True), (2, "prerelease", True),
            (3, "object", {"type": "tree", "sha": "a" * 40}),
            (4, "status", "diverged"),
        ):
            responses = self.responses()
            responses[index][field] = value
            cases.append(responses)
        for field, value in (("status", "in_progress"), ("conclusion", "failure"),
                             ("head_sha", "b" * 40), ("event", "pull_request")):
            responses = self.responses()
            responses[-1]["workflow_runs"][0][field] = value
            cases.append(responses)
        responses = self.responses()
        responses[-1]["workflow_runs"].append({
            **responses[-1]["workflow_runs"][0], "id": 11, "conclusion": "failure",
        })
        cases.append(responses)
        for index, responses in enumerate(cases):
            with self.subTest(case=index), patch.object(self.publisher, "api", side_effect=responses):
                with self.assertRaises(ValueError):
                    self.publisher.check(self.environment())
        with patch.object(self.publisher, "api", side_effect=RuntimeError("API denied")):
            with self.assertRaisesRegex(RuntimeError, "API denied"):
                self.publisher.check(self.environment())

    def test_triggering_actor_and_annotated_tags_are_validated(self):
        responses = self.responses()
        responses.insert(2, {"role_name": "write"})
        with patch.object(self.publisher, "api", side_effect=responses):
            with self.assertRaisesRegex(ValueError, "other must have"):
                self.publisher.check({**self.environment(), "GITHUB_TRIGGERING_ACTOR": "other"})
        responses = self.responses()
        responses.insert(3, {"object": {"type": "tag", "sha": "b" * 40}})
        with patch.object(self.publisher, "api", side_effect=responses):
            self.assertEqual(self.publisher.check(self.environment()), ("a" * 40, "v0.2.0"))

    def test_registry_preflight_only_accepts_missing_tags_not_access_errors(self):
        path = ROOT / ".github" / "workflows" / "publish-container.yml"
        source = path.read_text(encoding="utf-8")
        block = source.split("          import base64\n", 1)[1]
        code = "import base64\n" + textwrap.dedent(block.split("\n          PY\n", 1)[0])
        missing = lambda: urllib.error.HTTPError("https://ghcr.io", 404, "Not found", {}, None)
        for result in ("missing", "existing", "denied"):
            replies = [io.BytesIO(b'{"token":"test-token"}')]
            if result == "missing":
                replies += [missing(), missing()]
            elif result == "existing":
                replies += [io.BytesIO()]
            else:
                replies += [urllib.error.HTTPError("https://ghcr.io", 403, "Denied", {}, None)]
            environment = {"GH_TOKEN": "test-token", "GITHUB_ACTOR": "maintainer",
                           "RELEASE_TAG": "v0.2.0", "RELEASE_SHA": "a" * 40}
            with self.subTest(result=result), patch.dict("os.environ", environment), \
                    patch("urllib.request.urlopen", side_effect=replies):
                if result == "missing":
                    exec(compile(code, str(path), "exec"), {})
                elif result == "existing":
                    with self.assertRaisesRegex(SystemExit, "instead of overwriting"):
                        exec(compile(code, str(path), "exec"), {})
                else:
                    with self.assertRaises(urllib.error.HTTPError):
                        exec(compile(code, str(path), "exec"), {})
            for response in replies:
                response.close()


if __name__ == "__main__":
    unittest.main()
