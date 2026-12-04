# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import base64
import copy
from contextlib import redirect_stderr, redirect_stdout
import fnmatch
import hashlib
import html
import io
import json
import os
import re
import shlex
from pathlib import Path
import shutil
import subprocess
import sys
from string import Template
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch
from urllib.error import HTTPError

from nfv_workflow.check import Dafny, accepted, check
from nfv_workflow import cli
from nfv_workflow import admission
from nfv_workflow.cli import audit, audit_limits, awf_provider, submission, write_sources
from nfv_workflow.github import (Abstain, GitHub, Superseded, added_lines, change_blocks, collect, identity,
                                 collect_pull_request, reanchor, removed_lines, sha, source_path)
from nfv_workflow.model import expression, render_model, select_candidates
from nfv_workflow.publish import comment, marker, publication_allowed, publish, render
from nfv_workflow.source_binding import bind_source, Parser


def event(merged=True):
    return {"action": "closed", "repository": {"full_name": "owner/project"},
            "pull_request": {"number": 7, "state": "closed", "merged": merged,
                             "merge_commit_sha": "c" * 40 if merged else None,
                             "closed_at": "2026-01-01T00:00:00Z",
                             "head": {"sha": "a" * 40, "repo": {"full_name": "fork/project"}},
                             "base": {"sha": "b" * 40, "repo": {"full_name": "owner/project"}}}}


def bundle():
    return {"identity": identity(event()), "signals": [
        {"id": "comment:1", "text": "The return value equals the input.", "url": ""}],
        "changed": {"src/f.cpp": [1, 2]},
        "sources": {"src/f.cpp": {"text": "int f(int x) {\n  return x + 1;\n}\n"}}}


def candidate():
    return {"path": "src/f.cpp", "lines": [2], "signal_id": "comment:1",
            "quote": "return value equals the input",
            "property": "The return value equals the input.",
            "explanation": "For input zero the model returns one, rather than zero.",
            "correspondence": "This applies only if mathematical integers model the source arithmetic.",
            "model": {"parameters": [{"name": "x", "type": "int"}], "result_type": "int",
                      "body": {"+": ["x", 1]}, "property": {"==": ["result", "x"]},
                      "witness": {"x": 0}, "preconditions": [], "assumptions": [], "environment": []}}


def success():
    return {"outcome": "verified", "exit_code": 0, "mode": "unbounded",
            "stdout": "Dafny program verifier finished with 2 verified, 0 errors", "stderr": ""}


def cross_file_fixture():
    obj, data = candidate(), bundle()
    obj["lines"] = [3]
    obj["model"]["body"] = {"call": ["helper", "x"]}
    obj["model"]["environment"] = [{
        "name": "helper", "parameters": [{"name": "x", "type": "int"}],
        "result_type": "int", "body": {"+": ["x", 1]},
        "source": {"path": "src/helper.cpp", "lines": [2, 3, 4]},
        "description": "Source-defined scalar increment."}]
    data["changed"]["src/f.cpp"] = [3]
    data["sources"] = {
        "src/f.cpp": {"text": '#include "helper.h"\nint f(int x) {\n  return helper(x);\n}\n'},
        "src/helper.h": {"text": "#pragma once\nint helper(int x);\n"},
        "src/helper.cpp": {"text": '#include "helper.h"\nint helper(int x) {\n  return x+1;\n}\n'}}
    data["source_inventory"] = sorted(data["sources"])
    data["source_inventory_complete"] = True
    return data, obj


class ScratchTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).parent / ".scratch" / uuid.uuid4().hex
        self.directory.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.directory)
        try:
            self.directory.parent.rmdir()
        except OSError:
            pass


class GitHubRequestTests(unittest.TestCase):
    def test_graphql_failure_reports_bounded_redacted_reason_without_claiming_no_writes(self):
        token = "diagnostic-test-token"
        response = {"data": {"updateDiscussion": None}, "errors": [
            {"message": "Resource not accessible\nBearer " + token},
            {"message": "x" * 2000},
            {"message": "y" * 2000},
        ]}
        with patch.object(GitHub, "request", return_value=response), \
                self.assertRaises(Abstain) as raised:
            GitHub(token=token).graphql("private-query", {"body": "private-request-body"})
        diagnostic = str(raised.exception)
        self.assertIn("earlier mutations may have succeeded", diagnostic)
        self.assertIn("Resource not accessible Bearer [REDACTED]", diagnostic)
        self.assertLessEqual(len(diagnostic), 1200)
        for secret in (token, "private-query", "private-request-body", "\n"):
            self.assertNotIn(secret, diagnostic)

    def test_denied_comment_identifies_request_and_rate_limit_without_credentials_or_body(self):
        token = "diagnostic-test-token"
        error = HTTPError("https://api.github.com/repos/owner/project/issues/7/comments", 403,
                          "Forbidden", {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "123"},
                          io.BytesIO(json.dumps({"message": "Denied\nBearer " + token}).encode()))
        with patch("nfv_workflow.github.urllib.request.urlopen", side_effect=error), \
                self.assertRaises(Abstain) as raised:
            GitHub(token=token).request("repos/owner/project/issues/7/comments?access_token=query-secret",
                                       {"body": "private-request-body"})
        diagnostic = str(raised.exception)
        self.assertIn("POST /repos/owner/project/issues/7/comments: HTTP 403", diagnostic)
        self.assertIn("Denied Bearer [REDACTED]", diagnostic)
        self.assertIn("X-RateLimit-Remaining=0", diagnostic)
        self.assertIn("X-RateLimit-Reset=123", diagnostic)
        for secret in (token, "query-secret", "private-request-body"):
            self.assertNotIn(secret, diagnostic)
        self.assertNotIn("\n", diagnostic)

    def test_denied_read_handles_invalid_or_unexpected_response_bodies_and_bounds_diagnostics(self):
        for body in (b"<html>private-server-body</html>", b"[]",
                     json.dumps({"message": "x" * 2000}).encode()):
            with self.subTest(body=body[:20]):
                error = HTTPError("https://api.github.com/repos/owner/project/contents/workflow", 403,
                                  "Forbidden", {"Retry-After": "60"}, io.BytesIO(body))
                with patch("nfv_workflow.github.urllib.request.urlopen", side_effect=error), \
                        self.assertRaises(Abstain) as raised:
                    GitHub(token="").request("repos/owner/project/contents/workflow?ref=saved")
                diagnostic = str(raised.exception)
                self.assertIn("GET /repos/owner/project/contents/workflow: HTTP 403", diagnostic)
                self.assertLessEqual(len(diagnostic), 1200)
                self.assertNotIn("private-server-body", diagnostic)
                self.assertNotIn("?ref=", diagnostic)
                self.assertIn("Retry-After=60", diagnostic)


class SourceFilesTests(ScratchTest):
    def test_writes_sources_with_repository_line_numbers(self):
        write_sources({"sources": {"src/a.c": {"text": "x\ny", "line_start": 3}}}, self.directory)
        self.assertEqual((self.directory / "src" / "a.c").read_text(encoding="utf-8").splitlines(),
                         ["", "", "x", "y"])

    def test_rejects_paths_outside_directory(self):
        with self.assertRaises(Abstain):
            write_sources({"sources": {"../a.c": {"text": "x"}}}, self.directory)


class IdentityTests(unittest.TestCase):
    def test_closed_unmerged_rejected(self):
        with self.assertRaises(Abstain):
            identity(event(False))

    def test_merged_without_merge_sha_rejected(self):
        data = event()
        data["pull_request"]["merge_commit_sha"] = None
        with self.assertRaises(Abstain):
            identity(data)

    def test_merged_head_not_merge_result(self):
        ident = identity(event(True))
        self.assertEqual(ident["source_sha"], "a" * 40)
        self.assertEqual(ident["merge_sha"], "c" * 40)

    def test_deleted_fork_keeps_base_commit_lookup(self):
        data = event()
        data["pull_request"]["head"]["repo"] = None
        self.assertEqual(identity(data)["source_repository"], "owner/project")

    def test_nonclosed_event_rejected(self):
        data = event()
        data["action"] = "synchronize"
        with self.assertRaises(Abstain):
            identity(data)

    def test_open_pr_is_reviewed_at_its_head(self):
        data = event(False)
        data["action"] = "synchronize"
        data["pull_request"]["state"] = "open"
        ident = identity(data)
        self.assertEqual((ident["merged"], ident["merge_sha"], ident["source_sha"]),
                         (False, None, "a" * 40))

    def test_mutable_ref_rejected(self):
        with self.assertRaises(Abstain):
            sha("main")

    def test_paths_not_executable_or_traversing(self):
        for value in ["../x", "/a", "a\\b", "a/../b", "a\nb"]:
            with self.subTest(value=value), self.assertRaises(Abstain):
                source_path(value)

    def test_hunk_anchors(self):
        self.assertEqual(added_lines("@@ -1,2 +1,3 @@\n x\n-y\n+z\n+w"), [2, 3])


class GrammarTests(unittest.TestCase):
    def test_inferred_conditions_cannot_claim_source_certification(self):
        obj = candidate()
        obj["model"]["preconditions"] = [
            {"origin": "source", "description": "invented contract", "expression": True}]
        with self.assertRaises(Abstain):
            render_model(obj)

    def test_mechanical_negation_only(self):
        source = render_model(candidate())
        self.assertIn("assert !((result == x));", source)
        self.assertNotIn("ensures", source)
        self.assertNotIn("assume", source)
        self.assertIn("method NfvRefutation()\n{", source)

    def test_arbitrary_code_rejected(self):
        for node in ["x; assume false;", {"raw": "assume false;"}, {"include": "evil.dfy"}]:
            with self.subTest(node=node), self.assertRaises(Abstain):
                expression(node, ["x"])

    def test_unknown_callee_rejected(self):
        with self.assertRaises(Abstain):
            expression({"call": ["unknown", 1]}, [])

    def test_witness_must_be_concrete(self):
        obj = candidate()
        obj["model"]["witness"]["x"] = {"+": [1, 2]}
        with self.assertRaises(Abstain):
            render_model(obj)

    def test_witness_must_be_complete(self):
        obj = candidate()
        obj["model"]["witness"] = {}
        with self.assertRaises(Abstain):
            render_model(obj)

    def test_bad_boolean_witness_for_integer_rejected(self):
        obj = candidate()
        obj["model"]["witness"]["x"] = True
        with self.assertRaises(Abstain):
            render_model(obj)

    def test_depth_bounded(self):
        node = True
        for _ in range(30):
            node = {"not": node}
        with self.assertRaises(Abstain):
            expression(node, [])

    def test_duplicate_and_maximum_ten(self):
        items = [candidate(), candidate()]
        for index in range(12):
            obj = candidate()
            obj["property"] += str(index)
            obj["model"]["body"] = {"+": ["x", index]}
            items.append(obj)
        result = select_candidates(items, bundle())
        self.assertEqual(len(result), 10)
        self.assertEqual(len({x["id"] for x in result}), 10)

    def test_same_property_different_witness_is_deduplicated(self):
        obj = candidate()
        obj["property"] = "An equivalent paraphrase"
        obj["model"]["witness"]["x"] = 42
        self.assertEqual(len(select_candidates([candidate(), obj], bundle())), 1)

    def test_unrelated_anchor_rejected(self):
        obj = candidate()
        obj["lines"] = [3]
        with self.assertRaises(Abstain):
            select_candidates([obj], bundle())


class SourceBindingTests(unittest.TestCase):
    def test_cross_file_overload_abstains(self):
        data, obj = cross_file_fixture()
        data["sources"]["src/helper.h"]["text"] += "bool helper(bool x);\n"
        with self.assertRaises(Abstain):
            bind_source(obj, data)

    def test_cross_file_multiple_implementations_abstain(self):
        data, obj = cross_file_fixture()
        data["source_inventory"].append("src/helper.c")
        with self.assertRaises(Abstain):
            bind_source(obj, data)

    def test_cross_file_incomplete_inventory_abstains(self):
        data, obj = cross_file_fixture()
        data["source_inventory_complete"] = False
        with self.assertRaises(Abstain):
            bind_source(obj, data)

    def test_cross_file_invented_callee_body_abstains(self):
        data, obj = cross_file_fixture()
        obj["model"]["environment"][0]["body"] = {"+": ["x", 999]}
        with self.assertRaises(Abstain):
            bind_source(obj, data)

    def test_cross_file_mismatched_prototype_abstains(self):
        data, obj = cross_file_fixture()
        data["sources"]["src/helper.h"]["text"] = "bool helper(int x);\n"
        with self.assertRaises(Abstain):
            bind_source(obj, data)

    def test_arbitrary_wrong_body_is_rejected(self):
        obj = candidate()
        obj["model"]["body"] = {"+": ["x", 999]}
        with self.assertRaises(Abstain):
            bind_source(obj, bundle())

    def test_matching_source_has_concrete_result(self):
        self.assertEqual(bind_source(candidate(), bundle())["result"], 1)

    def test_overflow_is_not_a_source_finding(self):
        obj = candidate()
        obj["model"]["witness"]["x"] = 2**31 - 1
        with self.assertRaises(Abstain):
            bind_source(obj, bundle())

    def test_unsupported_control_flow_abstains(self):
        data = bundle()
        data["sources"]["src/f.cpp"]["text"] = "int f(int x) {\n if (x) return x; return x+1;\n}\n"
        with self.assertRaises(Abstain):
            bind_source(candidate(), data)

    def test_macros_and_unsigned_types_abstain(self):
        for source in ["#define x 0\nint f(int x) {\nreturn x+1;\n}",
                       "unsigned int f(int x) {\nreturn x+1;\n}"]:
            data = bundle()
            data["sources"]["src/f.cpp"]["text"] = source
            with self.subTest(source=source), self.assertRaises(Abstain):
                bind_source(candidate(), data)

    def test_literal_and_precedence_parsing(self):
        self.assertEqual(Parser("x + 1 * 2").parse(), {"+": ["x", {"*": [1, 2]}]})
        with self.assertRaises(Abstain):
            Parser("012").parse()

    def test_source_comments_cannot_create_a_function(self):
        data = bundle()
        data["sources"]["src/f.cpp"]["text"] = "/*\nint f(int x) {return x+1;}\n"
        with self.assertRaises(Abstain):
            bind_source(candidate(), data)

    def test_invented_quote_rejected(self):
        obj = candidate()
        obj["quote"] = "not in the real comment"
        with self.assertRaises(Abstain):
            select_candidates([obj], bundle())

    def test_line_wrapped_quote_accepted(self):
        data = bundle()
        data["signals"][0]["text"] = "The return value\nequals the input."
        self.assertEqual(len(select_candidates([candidate()], data)), 1)

    def test_environment_needs_captured_source(self):
        obj = candidate()
        obj["model"]["environment"] = [{"source": {"path": "missing.cpp", "lines": [1]}}]
        with self.assertRaises(Abstain):
            select_candidates([obj], bundle())


class VerifierTests(ScratchTest):
    def test_no_findings_on_no_candidates(self):
        report = check(bundle(), [], self.directory, lambda *_: self.fail("verifier called"))
        self.assertEqual(report["findings"], [])

    def test_positive_exit_not_enough(self):
        result = success()
        result["stdout"] = "0 verified, 0 errors"
        self.assertFalse(accepted(result))

    def test_all_nonrefutation_outcomes_abstain(self):
        for outcome in ["failed", "type_error", "timeout", "tool_error"]:
            result = success()
            result["outcome"] = outcome
            report = check(bundle(), [candidate()], self.directory, lambda *_: result)
            self.assertFalse(report["findings"])

    def test_minimization_is_rechecked(self):
        obj = candidate()
        obj["model"]["assumptions"] = [
            {"description": "x is nonnegative", "expression": {">=": ["x", 0]}}]
        calls = []
        def verifier(source, directory):
            calls.append(source)
            return success()
        report = check(bundle(), [obj], self.directory, verifier)
        self.assertEqual(len(calls), 3)
        self.assertEqual(report["findings"][0]["retained_assumptions"], [])
        self.assertIn("assert (x >= 0);", calls[-1])
        self.assertNotIn("requires (x >= 0)", calls[-1])

    def test_final_recheck_required(self):
        count = 0
        def verifier(*_):
            nonlocal count
            count += 1
            return success() if count == 1 else {"outcome": "timeout"}
        self.assertFalse(check(bundle(), [candidate()], self.directory, verifier)["findings"])

    def test_worker_strips_credentials(self):
        def invoke(cmd, **kwargs):
            self.assertNotIn("GH_TOKEN", kwargs["env"])
            self.assertNotIn("COPILOT_GITHUB_TOKEN", kwargs["env"])
            self.assertNotIn("AZURE_SECRET", kwargs["env"])
            self.assertEqual(kwargs["env"]["NFV_Z3_PATH"], "trusted-bundled-z3")
            self.assertIn("nfv_workflow.worker", cmd)
            return subprocess.CompletedProcess(cmd, 1, "", "intentional mock")
        with patch.dict(os.environ, {"GH_TOKEN": "sentinel", "COPILOT_GITHUB_TOKEN": "sentinel",
                                     "AZURE_SECRET": "sentinel",
                                     "NFV_Z3_PATH": "trusted-bundled-z3"}), patch(
                                         "nfv_workflow.check.subprocess.run", side_effect=invoke):
            self.assertEqual(Dafny()("", self.directory)["outcome"], "tool_error")

    def test_run_budget_abstains(self):
        report = check(bundle(), [candidate()], self.directory,
                       lambda *_: self.fail("verifier called"), budget_seconds=0)
        self.assertFalse(report["findings"])

    def test_invalid_proposal_is_error_not_finding(self):
        report = check(bundle(), [{"path": "../evil"}], self.directory)
        self.assertTrue(report["errors"])
        self.assertFalse(report["findings"])

    def test_submission_is_data_not_a_file_path(self):
        path = self.directory / "submission.json"
        path.write_text(json.dumps({"items": [{"type": "nfv_submit", "proposals": "[]"}]}))
        self.assertEqual(submission(path), [])
        path.write_text(json.dumps({"items": [{"type": "nfv_submit", "proposals": "/etc/passwd"}]}))
        with self.assertRaises(ValueError):
            submission(path)


class PublicationTests(ScratchTest):
    url = "https://github.com/owner/project/actions/runs/123/artifacts/456"

    def report(self):
        return check(bundle(), [candidate()], self.directory, lambda *_: success())

    def test_empty_does_not_call_api(self):
        class NoAPI:
            def graphql(self, *_):
                raise AssertionError("API called")
        report = check(bundle(), [], self.directory)
        self.assertEqual(publish(NoAPI(), report, bundle(), self.url, "General", True),
                         {"status": "no-findings"})

    def test_errors_suppress_discussion(self):
        report = self.report()
        report["errors"] = ["collection incomplete"]
        self.assertIsNone(render(report, bundle(), self.url))

    def test_open_pr_identity_publishes_without_merge_note(self):
        report, data = self.report(), bundle()
        data["identity"].update(merged=False, merge_sha=None)
        report["identity"] = data["identity"]
        body = render(report, data, self.url)
        self.assertIn("# NFV: 1 potential issue in PR #", body)
        self.assertNotIn("merged as", body)

    def test_merged_identity_without_merge_sha_cannot_publish(self):
        report, data = self.report(), bundle()
        data["identity"]["merge_sha"] = None
        report["identity"] = data["identity"]
        with self.assertRaises(Abstain):
            render(report, data, self.url)

    def test_clear_conditional_explanation(self):
        body = render(self.report(), bundle(), self.url)
        self.assertIn("# NFV: 1 potential issue in PR #", body)
        self.assertIn("[Neuro-formal verification (NFV)](https://arxiv.org/abs/2608.21516)", body)
        self.assertIn("Source overlay", body)
        self.assertIn("merged as `" + "c" * 40 + "`", body)
        self.assertIn(self.url, body)
        self.assertIn("a" * 40, body)

    def test_untrusted_prose_is_not_active_markdown(self):
        obj = candidate()
        obj["explanation"] = "<script> @everyone [click](https://evil.example) ```"
        report = check(bundle(), [obj], self.directory, lambda *_: success())
        body = render(report, bundle(), self.url)
        self.assertNotIn("<script>", body)
        self.assertNotIn("@everyone", body)
        self.assertNotIn("[click](https://evil.example)", body)

    def test_non_github_evidence_rejected(self):
        with self.assertRaises(Abstain):
            render(self.report(), bundle(), "https://evil.example")

    def test_deduplication_survives_rerun(self):
        report = self.report()
        class API:
            def graphql(self, query, variables):
                if "mutation" in query:
                    raise AssertionError("duplicate was published")
                return {"repository": {"id": "R", "discussionCategories": {
                    "nodes": [{"id": "C", "name": "General"}], "pageInfo": {"hasNextPage": False}},
                    "discussions": {"nodes": [{"body": marker(report["identity"]), "url": "existing"}],
                                    "pageInfo": {"hasNextPage": False}}}}
        result = publish(API(), report, bundle(), self.url, "General", True)
        self.assertEqual(result, {"status": "duplicate", "url": "existing"})

    def creating_api(self, label=True, label_error=False):
        calls = {"create": [], "label": [], "queries": []}
        class API:
            def graphql(self, query, variables):
                if "createDiscussion" in query:
                    calls["create"].append(variables)
                    return {"createDiscussion": {"discussion": {"id": "D", "url": "created"}}}
                if "addLabelsToLabelable" in query:
                    calls["label"].append(variables)
                    if label_error:
                        raise Abstain("GitHub GraphQL failed; no publication attempted")
                    return {"addLabelsToLabelable": {"clientMutationId": None}}
                calls["queries"].append(variables)
                return {"repository": {"id": "R", "label": {"id": "L"} if label else None,
                    "discussionCategories": {
                    "nodes": [{"id": "C", "name": "General"}], "pageInfo": {"hasNextPage": False}},
                    "discussions": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}
        return API(), calls

    def test_exactly_one_creation_for_multiple_findings(self):
        report = self.report()
        report["findings"].append(copy.deepcopy(report["findings"][0]))
        api, calls = self.creating_api()
        self.assertEqual(publish(api, report, bundle(), self.url, "General", True)["status"], "created")
        self.assertEqual(len(calls["create"]), 1)
        self.assertTrue(calls["create"][0]["input"]["title"].startswith("NFV:"))

    def test_created_discussion_gets_nfv_formal_review_label(self):
        api, calls = self.creating_api()
        result = publish(api, self.report(), bundle(), self.url, "General", True)
        self.assertEqual(calls["queries"][0]["label"], "NFV-formal-review")
        self.assertEqual(calls["label"], [{"input": {"labelableId": "D", "labelIds": ["L"]}}])
        self.assertEqual(result["label"], "NFV-formal-review")
        self.assertNotIn("label_warning", result)

    def test_missing_label_still_publishes_with_warning(self):
        api, calls = self.creating_api(label=False)
        result = publish(api, self.report(), bundle(), self.url, "General", True)
        self.assertEqual(result["status"], "created")
        self.assertEqual(calls["label"], [])
        self.assertIn("does not exist", result["label_warning"])

    def test_label_failure_does_not_discard_created_discussion(self):
        api, calls = self.creating_api(label_error=True)
        result = publish(api, self.report(), bundle(), self.url, "General", True)
        self.assertEqual((result["status"], result["url"]), ("created", "created"))
        self.assertIn("Could not apply label", result["label_warning"])

    def test_immutable_commit_evidence_url_accepted_moving_branch_rejected(self):
        commit = "https://github.com/o/bench/tree/" + "a" * 40 + "/nfv/run-1"
        self.assertIn(commit, render(self.report(), bundle(), commit))
        with self.assertRaises(Abstain):
            render(self.report(), bundle(), "https://github.com/o/bench/tree/main/nfv/run-1")

    def test_discussion_target_repository_override(self):
        api, calls = self.creating_api()
        report = self.report()
        result = publish(api, report, bundle(), self.url, "General", True, target="other/bench")
        self.assertEqual(result["status"], "created")
        self.assertEqual((calls["queries"][0]["owner"], calls["queries"][0]["repo"]), ("other", "bench"))
        source_repo = report["identity"]["repository"]
        self.assertIn(f"https://github.com/{source_repo}/blob/", calls["create"][0]["input"]["body"])

    def test_preview_does_not_create_or_label(self):
        api, calls = self.creating_api()
        self.assertEqual(publish(api, self.report(), bundle(), self.url, "General", False)["status"], "preview")
        self.assertEqual((calls["create"], calls["label"]), ([], []))

    def test_staged_flag_prevents_publication(self):
        with patch.dict(os.environ, {"GH_AW_SAFE_OUTPUTS_STAGED": "true"}):
            self.assertFalse(publication_allowed(None))

    def test_actions_staged_mode_comes_from_immutable_workflow(self):
        class API:
            def request(self, path):
                self.path = path
                return {"encoding": "base64", "content": base64.b64encode(
                    b'          GH_AW_INFO_STAGED: "true"\n').decode()}
        api = API()
        with patch.dict(os.environ, {
                "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "owner/project",
                "GITHUB_WORKFLOW_SHA": "d" * 40,
                "GITHUB_WORKFLOW_REF": "owner/project/.github/workflows/nfv.lock.yml@refs/heads/main",
                "GH_AW_SAFE_OUTPUTS_STAGED": ""}):
            self.assertFalse(publication_allowed(api))
            self.assertIn("?ref=" + "d" * 40, api.path)

    def test_unknown_actions_staged_mode_fails_closed(self):
        class API:
            def request(self, _):
                return {"encoding": "base64", "content": base64.b64encode(b"name: x").decode()}
        with patch.dict(os.environ, {
                "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "owner/project",
                "GITHUB_WORKFLOW_SHA": "d" * 40,
                "GITHUB_WORKFLOW_REF": "owner/project/.github/workflows/nfv.lock.yml@refs/heads/main",
                "GH_AW_SAFE_OUTPUTS_STAGED": ""}), self.assertRaises(Abstain):
            publication_allowed(API())

    def test_tampered_source_binding_cannot_publish(self):
        report = self.report()
        report["findings"][0]["candidate"]["model"]["body"] = {"+": ["x", 999]}
        with self.assertRaises(Abstain):
            render(report, bundle(), self.url)

    def test_tampered_dafny_evidence_cannot_publish(self):
        report = self.report()
        report["findings"][0]["dafny"] = "method Fake() {}"
        with self.assertRaises(Abstain):
            render(report, bundle(), self.url)

    def test_synthetic_source_identity_cannot_publish(self):
        data = bundle()
        data["identity"]["source_kind"] = "synthetic"
        report = check(data, [candidate()], self.directory, lambda *_: success())
        with self.assertRaises(Abstain):
            render(report, data, self.url)

class CollectionTests(unittest.TestCase):
    def test_collects_python_module_context_without_importing_it(self):
        api = self.api()
        original = api.request
        def request(path):
            result = original(path)
            if "/compare/" in path:
                result["files"][0]["filename"] = "pkg/main.py"
            if "/git/trees/" in path:
                result["tree"] = [
                    {"path": "pkg/main.py", "type": "blob", "mode": "100644", "sha": "d" * 40},
                    {"path": "pkg/helper.py", "type": "blob", "mode": "100644", "sha": "e" * 40}]
            return result
        api.request = request
        api.blob = lambda repo, oid: (
            "from helper import inc\ndef f(x): return inc(x)\n" if oid == "d" * 40
            else "def inc(x): return x+1\n")
        result = collect(event(), api)
        self.assertIn("pkg/helper.py", result["sources"])
        self.assertIn("def inc", result["sources"]["pkg/helper.py"]["text"])

    def test_collects_rust_module_and_crate_use_context(self):
        api = self.api()
        original = api.request
        def request(path):
            result = original(path)
            if "/compare/" in path:
                result["files"][0]["filename"] = "src/lib.rs"
            if "/git/trees/" in path:
                result["tree"] = [
                    {"path": "src/lib.rs", "type": "blob", "mode": "100644", "sha": "d" * 40},
                    {"path": "src/math/mod.rs", "type": "blob", "mode": "100644", "sha": "e" * 40},
                    {"path": "src/math/ops.rs", "type": "blob", "mode": "100644", "sha": "f" * 40},
                    {"path": "vendor/unrelated.rs", "type": "blob", "mode": "100644", "sha": "1" * 40}]
            return result
        texts = {"d" * 40: "mod math;\nuse crate::math::ops::inc;\npub fn f(x: u32) -> u32 { inc(x) }\n",
                 "e" * 40: "pub mod ops;\n", "f" * 40: "pub fn inc(x: u32) -> u32 { x + 1 }\n",
                 "1" * 40: "pub fn other() {}\n"}
        api.request, api.blob = request, lambda repo, oid: texts[oid]
        result = collect(event(), api)
        self.assertIn("src/math/mod.rs", result["sources"])
        self.assertIn("src/math/ops.rs", result["sources"])
        self.assertNotIn("vendor/unrelated.rs", result["sources"])

    def test_collects_quoted_header_companion_implementation(self):
        api = self.api()
        original_request, original_blob = api.request, api.blob
        def request(path):
            result = original_request(path)
            if "/git/trees/" in path:
                result["tree"].extend([
                    {"path": "src/helper.h", "type": "blob", "mode": "100644", "sha": "1" * 40},
                    {"path": "src/helper.cpp", "type": "blob", "mode": "100644", "sha": "2" * 40}])
            return result
        def blob(repo, oid):
            if oid == "d" * 40:
                return '#include "helper.h"\nint f(int x) { return helper(x); }\n'
            if oid == "1" * 40:
                return "int helper(int x);\n"
            if oid == "2" * 40:
                return "int helper(int x) { return x+1; }\n"
            return original_blob(repo, oid)
        api.request, api.blob = request, blob
        result = collect(event(), api)
        self.assertIn("src/helper.cpp", result["sources"])
        self.assertIn("src/helper.h", result["sources"])
        self.assertTrue(result["source_inventory_complete"])

    def test_base_side_snapshot_anchors_removed_lines_and_reanchors(self):
        api = self.api()
        trees = []
        original = api.request
        def request(path):
            if "/git/trees/" in path:
                trees.append(path)
            return original(path)
        api.request = request
        base = collect(event(), api, side="base")
        ident = base["identity"]
        self.assertEqual((ident["source_kind"], ident["source_sha"]),
                         ("pull-request-base", ident["base_sha"]))
        self.assertIn(ident["base_sha"], trees[-1])
        self.assertEqual(base["changed"], {"src/f.cpp": [1]})
        props = [{"path": "src/f.cpp", "lines": [1], "property": "p"}]
        moved = reanchor(props, base)
        self.assertEqual(moved["properties"][0]["lines"], [1])
        self.assertEqual(moved["properties"][0]["head_lines"], [1])
        with self.assertRaises(Abstain):
            reanchor(props, collect(event(), self.api()))
        from nfv_workflow.publish import render
        with self.assertRaises(Abstain):
            render({"identity": ident, "findings": [{}]}, {"identity": ident},
                   "https://github.com/owner/project/actions/runs/1")

    def test_change_blocks_pair_removed_and_added_runs(self):
        patch = "@@ -10,4 +10,5 @@\n a\n-b\n+B\n+B2\n c\n+new\n d"
        self.assertEqual(change_blocks(patch), [([11], [11, 12]), ([], [14])])
        self.assertEqual(removed_lines(patch), [11])
        base = {"identity": {"source_kind": "pull-request-base"},
                "head_to_base": {"f.c": {"path": "f.c", "lines": {"11": [11], "12": [11]}}}}
        result = reanchor([{"path": "f.c", "lines": [12]}, {"path": "f.c", "lines": [14]}], base)
        self.assertEqual([x["lines"] for x in result["properties"]], [[11]])
        self.assertEqual(len(result["dropped"]), 1)

    def test_context_prefers_direct_includes_over_alphabetical_neighbours(self):
        api = self.api()
        original_request, original_blob = api.request, api.blob
        def request(path):
            result = original_request(path)
            if "/git/trees/" in path:
                result["tree"].extend(
                    [{"path": f"src/a{i:02}.h", "type": "blob", "mode": "100644", "sha": f"{i:040x}"}
                     for i in range(1, 60)]
                    + [{"path": "src/z/near.h", "type": "blob", "mode": "100644", "sha": "9" * 40}])
            return result
        def blob(repo, oid):
            if oid == "d" * 40:
                return '#include "z/near.h"\nint f() { return near(); }\n'
            return "int x;\n"
        api.request, api.blob = request, blob
        result = collect(event(), api)
        self.assertIn("src/z/near.h", result["sources"])

    def api(self):
        data = event()["pull_request"]
        data["changed_files"] = 1
        data["body"] = "return input"
        class API:
            def request(self, path):
                if "/compare/" in path:
                    return {"files": self.pages("fixture/files")}
                if "/git/trees/" in path:
                    return {"truncated": False, "tree": [
                        {"path": "src/f.cpp", "type": "blob", "mode": "100644", "sha": "d" * 40},
                        {"path": "src/f.h", "type": "blob", "mode": "100644", "sha": "e" * 40}]}
                return data
            def pages(self, path):
                if path.endswith("/files"):
                    return [{"filename": "src/f.cpp", "status": "modified",
                             "patch": "@@ -1 +1 @@\n-old\n+int f() { return 1; }"}]
                if path.endswith("/commits"):
                    return [{"sha": "a" * 40, "commit": {"message": "return input"}, "html_url": ""}]
                return [{"id": 1, "body": "return input", "html_url": ""}]
            def blob(self, repo, oid):
                return '#include "f.h"\nint f() { SASSERT(true); return 1; }\n'
        return API()

    def test_collects_description_comments_and_commits_without_reviews(self):
        result = collect(event(), self.api())
        self.assertEqual({x["kind"] for x in result["signals"]}, {"description", "comment", "commit"})
        self.assertIn("src/f.h", result["sources"])
        self.assertTrue(result["declarations_and_preconditions"])
        self.assertIn("SASSERT", result["callee_names"])

    def test_previous_nfv_bot_reports_are_not_developer_intent(self):
        api = self.api()
        original = api.pages
        marker = "<!-- gh-aw-workflow-id: nfv-pr-review -->"
        def pages(path):
            if path.endswith("/comments"):
                return [
                    {"id": 1, "body": "Old generated report\n" + marker,
                     "user": {"login": "github-actions[bot]"}},
                    {"id": 2, "body": "Human discussion\n" + marker, "user": {"login": "contributor"}},
                    {"id": 3, "body": "Other bot guidance", "user": {"login": "github-actions[bot]"}},
                    {"id": 4, "body": "Legacy report\n<!-- gh-aw-agentic-workflow: NFV PR reviewer, run: x -->",
                     "user": {"login": "github-actions[bot]"}},
                ]
            return original(path)
        api.pages = pages
        signals = collect(event(), api)["signals"]
        self.assertNotIn("comment:1", [item["id"] for item in signals])
        self.assertIn("comment:2", [item["id"] for item in signals])
        self.assertIn("comment:3", [item["id"] for item in signals])
        self.assertNotIn("comment:4", [item["id"] for item in signals])

    def test_mutated_pr_snapshot_rejected(self):
        api = self.api()
        original = api.request
        def request(path):
            result = original(path)
            if "head" in result:
                result["head"]["sha"] = "f" * 40
            return result
        api.request = request
        with self.assertRaises(Superseded) as raised:
            collect(event(), api)
        self.assertEqual(raised.exception.identity, identity(event()))

    def test_pr_changed_during_collection_is_explicitly_superseded(self):
        api = self.api()
        original = api.request
        calls = 0
        def request(path):
            nonlocal calls
            result = original(path)
            if path.endswith("/pulls/7"):
                calls += 1
                if calls == 2:
                    result = copy.deepcopy(result)
                    result["head"]["sha"] = "f" * 40
            return result
        api.request = request
        with self.assertRaisesRegex(Superseded, "during collection"):
            collect(event(), api)

    def test_event_snapshot_survives_push_merge_and_closure_before_or_during_collection(self):
        for state, merged, head in (("open", False, "f" * 40), ("closed", True, "a" * 40),
                                    ("closed", False, "a" * 40)):
            for change_on_read in (1, 2):
                with self.subTest(state=state, merged=merged, change_on_read=change_on_read):
                    captured = event(False)
                    captured["action"] = "ready_for_review"
                    captured["pull_request"].update(state="open", changed_files=1, body="Event intent")
                    api = self.api()
                    request, pages = api.request, api.pages
                    calls = []
                    def immutable_request(path):
                        calls.append(path)
                        result = request(path)
                        if "/compare/" in path:
                            return {**result, "commits": pages("fixture/commits"), "total_commits": 1}
                        if path.endswith("/pulls/7"):
                            if calls.count(path) >= change_on_read:
                                return {**result, "state": state, "merged": merged,
                                        "head": {"sha": head}, "base": {"sha": "e" * 40},
                                        "changed_files": 999}
                            return {**captured["pull_request"], "merged": False}
                        return result
                    def immutable_pages(path):
                        self.assertFalse(path.endswith("/pulls/7/commits"))
                        return pages(path)
                    api.request, api.pages = immutable_request, immutable_pages
                    result = collect(captured, api, event_snapshot=True)
                    self.assertEqual(result["identity"], identity(captured))
                    self.assertEqual(result["changed"], {"src/f.cpp": [1]})
                    self.assertEqual(result["signals"][0]["text"], "Event intent")
                    self.assertIn("repos/owner/project/compare/" + "b" * 40 + "..." + "a" * 40, calls)
                    self.assertIn("repos/owner/project/git/trees/" + "a" * 40 + "?recursive=1", calls)

    def test_event_snapshot_still_rejects_incomplete_immutable_inventory(self):
        for files, commits, total in ((2, 1, 1), (1, 1, 2)):
            with self.subTest(files=files, commits=commits, total=total):
                captured = event()
                captured["pull_request"]["changed_files"] = files
                api = self.api()
                original = api.request
                def request(path):
                    result = original(path)
                    if "/compare/" in path:
                        result.update(commits=[{}] * commits, total_commits=total)
                    return result
                api.request = request
                with self.assertRaisesRegex(Abstain, "inventory"):
                    collect(captured, api, event_snapshot=True)

    def test_pr_url_freezes_open_or_merged_metadata_before_later_changes(self):
        for merged in (False, True):
            with self.subTest(merged=merged):
                captured = event()
                captured["pull_request"].update(changed_files=1, body="Captured intent")
                if not merged:
                    captured["action"] = "opened"
                    captured["pull_request"].update(state="open", merged=False, merge_commit_sha=None)
                else:
                    captured["pull_request"]["head"]["repo"] = None
                api = self.api()
                request, pages = api.request, api.pages
                calls = []
                def frozen_request(path):
                    calls.append(path)
                    if path.lower().endswith("/pulls/7"):
                        if len(calls) == 1:
                            return copy.deepcopy(captured["pull_request"])
                        return {**captured["pull_request"], "state": "closed", "merged": False,
                                "body": "Later intent", "changed_files": 999,
                                "head": {"sha": "f" * 40}, "base": {"sha": "e" * 40}}
                    result = request(path)
                    if "/compare/" in path:
                        return {**result, "commits": pages("fixture/commits"), "total_commits": 1}
                    return result
                def frozen_pages(path):
                    self.assertFalse(path.endswith("/pulls/7/commits"))
                    return pages(path)
                api.request, api.pages = frozen_request, frozen_pages
                result = collect_pull_request("https://github.com/Owner/Project/pull/7/?tab=files#discussion", api)
                self.assertEqual(result["identity"], identity(captured))
                self.assertEqual(result["signals"][0]["text"], "Captured intent")
                self.assertEqual({x["kind"] for x in result["signals"]}, {"description", "comment", "commit"})
                self.assertEqual(result["changed"], {"src/f.cpp": [1]})
                self.assertIn("src/f.h", result["sources"])
                self.assertIn("repos/owner/project/compare/" + "b" * 40 + "..." + "a" * 40, calls)
                self.assertIn("repos/owner/project/git/trees/" + "a" * 40 + "?recursive=1", calls)

    def test_pr_url_rejects_unsupported_urls_before_api_access(self):
        urls = ("http://github.com/owner/project/pull/7", "https://example.com/owner/project/pull/7",
                "https://github.com.example.com/owner/project/pull/7",
                "https://user@github.com/owner/project/pull/7", "https://github.com:443/owner/project/pull/7",
                "https://github.com/owner/project/issues/7", "https://github.com/owner/project/pull/0",
                "https://github.com/owner/project/pull/7/files", "https://github.com/../project/pull/7",
                "https://github.com/owner/%2e%2e/pull/7", " https://github.com/owner/project/pull/7",
                "https://github.com/owner/project/pull/7\n")
        api = self.api()
        with patch.object(api, "request") as request:
            for url in urls:
                with self.subTest(url=url), self.assertRaisesRegex(Abstain, "PR URL|pull/NUMBER"):
                    collect_pull_request(url, api)
        request.assert_not_called()

    def test_pr_url_rejects_wrong_identity_closed_unmerged_and_incomplete_inventory(self):
        for change, diagnostic in (
                ({"number": 8}, "PR number"),
                ({"base": {"sha": "b" * 40, "repo": {"full_name": "other/project"}}}, "PR base"),
                ({"head": {"sha": "main"}}, "immutable"),
                ({"merged": False}, "closed without merging"),
                ({"changed_files": None}, "invalid PR snapshot"),
                ({"changed_files": 2}, "inventory")):
            with self.subTest(change=change):
                api = self.api()
                request, pages = api.request, api.pages
                def invalid_request(path):
                    result = request(path)
                    if path.endswith("/pulls/7"):
                        return {**result, **change}
                    if "/compare/" in path:
                        return {**result, "commits": pages("fixture/commits"), "total_commits": 1}
                    return result
                api.request = invalid_request
                with self.assertRaisesRegex(Abstain, diagnostic):
                    collect_pull_request("https://github.com/owner/project/pull/7", api)

    def test_malformed_current_identity_is_not_a_successful_superseded_skip(self):
        for field, value in (("head", {"sha": "moving-ref"}), ("state", "unknown"), ("merged", None)):
            with self.subTest(field=field):
                api = self.api()
                original = api.request
                def request(path):
                    result = original(path)
                    return {**result, field: value} if path.endswith("/pulls/7") else result
                api.request = request
                with self.assertRaises(Abstain) as raised:
                    collect(event(), api)
                self.assertNotIsInstance(raised.exception, Superseded)

    def test_blob_hash_is_verified(self):
        raw = b"int x;"
        digest = hashlib.sha1(b"blob 6\0" + raw).hexdigest()
        api = GitHub(token="")
        api.request = lambda _: {"size": 6, "encoding": "base64",
                                 "content": base64.b64encode(raw).decode()}
        self.assertEqual(api.blob("owner/project", digest), "int x;")
        with self.assertRaises(Abstain):
            api.blob("owner/project", "a" * 40)

    def test_pagination_exhaustion_is_not_partial_success(self):
        api = GitHub(token="")
        api.request = lambda _: [{}] * 100
        with self.assertRaises(Abstain):
            api.pages("repos/owner/project/issues", max_pages=2)

    def test_truncated_source_inventory_abstains(self):
        api = self.api()
        original = api.request
        def request(path):
            result = original(path)
            if "/git/trees/" in path:
                result["truncated"] = True
            return result
        api.request = request
        with self.assertRaises(Abstain):
            collect(event(), api)


class CollectionStatusTests(ScratchTest):
    def test_explicit_skip_records_identity_without_a_bundle_or_sources(self):
        captured = self.directory / "event.json"
        output = self.directory / "bundle.json"
        status = self.directory / "status.json"
        captured.write_text(json.dumps(event()))
        args = ["collect", "--event", str(captured), "--out", str(output),
                "--sources-dir", str(self.directory / "src")]
        error = Superseded("PR changed", identity(event()))
        with patch.object(cli, "collect", side_effect=error), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(args), 1)
            self.assertEqual(cli.main(args + ["--status-out", str(status)]), 0)
        record = cli.collection_status(status)
        self.assertEqual(record["status"], "superseded")
        self.assertEqual(record["identity"], error.identity)
        self.assertFalse(output.exists())
        self.assertFalse((self.directory / "src").exists())

    def test_genuine_collection_failures_are_not_superseded_successes(self):
        captured = self.directory / "event.json"
        output = self.directory / "bundle.json"
        status = self.directory / "status.json"
        captured.write_text(json.dumps(event()))
        for error in (Abstain("Inventory incomplete"), OSError("GitHub unavailable")):
            with self.subTest(error=error), patch.object(cli, "collect", side_effect=error), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["collect", "--event", str(captured), "--out", str(output),
                                           "--status-out", str(status)]), 1)
            self.assertFalse(status.exists())
            self.assertFalse(output.exists())

    def test_event_snapshot_mode_is_explicit_and_default_stays_strict(self):
        captured, output = self.directory / "event.json", self.directory / "bundle.json"
        cli.save(captured, event())
        for flag in ([], ["--event-snapshot"]):
            with self.subTest(flag=flag), patch.object(cli, "collect", return_value=bundle()) as collect_mock, \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["collect", "--event", str(captured),
                                           "--out", str(output)] + flag), 0)
                self.assertEqual(collect_mock.call_args.kwargs["event_snapshot"], bool(flag))


class AdmissionTests(ScratchTest):
    def setUp(self):
        super().setUp()
        self.event = event(False)
        self.event.update(action="opened", repository={"full_name": "owner/project", "default_branch": "master"})
        self.event["pull_request"].update(state="open", draft=False)
        self.event["pull_request"]["base"]["ref"] = "master"
        self.comments, self.writes = [], []
        test = self
        class API:
            def pages(self, path):
                test.assertEqual(path, "repos/owner/project/issues/7/comments")
                return test.comments
            def request(self, path, data):
                test.assertEqual(path, "repos/owner/project/issues/7/comments")
                test.writes.append(data)
                comment = {**data, "id": 123, "user": {"login": "github-actions[bot]"}}
                test.comments.append(comment)
                return comment
        self.api = API()

    def test_first_ready_attempt_is_reserved_and_later_events_do_not_retry_failures(self):
        self.assertTrue(admission.admit(self.event, self.api, "42"))
        self.event["action"] = "ready_for_review"
        self.event["pull_request"]["head"]["sha"] = "d" * 40
        self.assertFalse(admission.admit(self.event, self.api, "43"))
        self.assertFalse(admission.admit(self.event, self.api, "43", 2))
        self.assertEqual(len(self.writes), 1)
        self.assertIn("<!-- nfv-pr-attempt:owner/project:7:42 -->", self.writes[0]["body"])
        self.assertIn("a" * 40, self.writes[0]["body"])

    def test_explicit_rerun_reuses_reservation_without_another_start_comment(self):
        self.assertTrue(admission.admit(self.event, self.api, "42"))
        self.assertTrue(admission.admit(self.event, self.api, "42", 2))
        self.assertEqual(len(self.writes), 1)

    def test_existing_completed_report_blocks_new_attempts_and_explicit_duplicate_publication(self):
        report = {"body": marker(identity(self.event)) + "\n<!-- gh-aw-workflow-id: nfv-pr-review -->",
                  "user": {"login": "github-actions[bot]"}}
        self.assertTrue(admission.admit(self.event, self.api, "42"))
        self.comments.append(report)
        self.assertFalse(admission.admit(self.event, self.api, "42", 2))
        self.assertFalse(admission.admit(self.event, self.api, "43"))
        self.assertEqual(len(self.writes), 1)

    def test_untrusted_marker_does_not_suppress_review(self):
        self.comments.append({"body": "<!-- nfv-pr-attempt:owner/project:7:41 -->",
                              "user": {"login": "contributor"}})
        original = self.api.request
        def request(path, data=None):
            return {"permission": "read"} if path.endswith("/permission") else original(path, data)
        with patch.object(self.api, "request", side_effect=request):
            self.assertTrue(admission.admit(self.event, self.api, "42"))

    def test_write_authorized_legacy_attempt_reservation_prevents_automatic_reanalysis(self):
        self.comments.append({"body": "<!-- nfv-pr-attempt:owner/project:7:41 -->\nLegacy audit failed.",
                              "user": {"login": "maintainer"}})
        with patch.object(self.api, "request", return_value={"permission": "write"}) as request:
            self.assertFalse(admission.admit(self.event, self.api, "42"))
        request.assert_called_once_with("repos/owner/project/collaborators/maintainer/permission")
        self.assertEqual(self.writes, [])

    def test_ineligible_events_do_not_reserve_or_run(self):
        for field, value in (("draft", True), ("action", "synchronize"), ("action", "reopened")):
            with self.subTest(field=field):
                captured = copy.deepcopy(self.event)
                if field == "action":
                    captured[field] = value
                else:
                    captured["pull_request"][field] = value
                self.assertFalse(admission.admit(captured, self.api, "42"))
        self.assertEqual(self.writes, [])

    def test_non_default_targets_share_the_pr_reservation_and_explicit_retry(self):
        for action in ("opened", "ready_for_review"):
            for base in ("release", "feature/nested"):
                with self.subTest(action=action, base=base):
                    self.comments.clear()
                    self.writes.clear()
                    self.event["action"] = action
                    self.event["pull_request"]["base"]["ref"] = base
                    self.assertTrue(admission.admit(self.event, self.api, "42"))
                    self.assertFalse(admission.admit(self.event, self.api, "43"))
                    self.assertTrue(admission.admit(self.event, self.api, "42", 2))
                    self.event["pull_request"]["base"]["ref"] = "master"
                    self.assertFalse(admission.admit(self.event, self.api, "44"))
                    self.assertEqual(len(self.writes), 1)

    def test_legacy_or_unrelated_event_types_fail_before_api_access(self):
        for name in ("pull_request_target", "workflow_dispatch", "push"):
            with self.subTest(name=name), patch.dict(os.environ, {"GITHUB_EVENT_NAME": name}), \
                    patch.object(admission, "GitHub") as api, redirect_stderr(io.StringIO()):
                self.assertEqual(admission.main(), 1)
                api.assert_not_called()

    def test_history_or_reservation_failures_never_admit_inference(self):
        with patch.object(self.api, "pages", side_effect=OSError("unavailable")), self.assertRaises(OSError):
            admission.admit(self.event, self.api, "42")
        with patch.object(self.api, "request", return_value={}), self.assertRaises(Abstain):
            admission.admit(self.event, self.api, "42")
        self.assertEqual(self.writes, [])

    def test_staged_admission_does_not_reserve_or_start_inference(self):
        captured, output = self.directory / "event.json", self.directory / "outputs"
        cli.save(captured, self.event)
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request",
                                    "GITHUB_EVENT_PATH": str(captured), "GITHUB_OUTPUT": str(output)}), \
                patch.object(admission, "publication_allowed", return_value=False), \
                patch.object(admission, "admit") as admit_mock:
            self.assertEqual(admission.main(), 0)
        admit_mock.assert_not_called()
        self.assertEqual(output.read_text(), "admitted=false\n")

    def test_api_denial_is_actionable_and_does_not_admit_inference(self):
        captured, output = self.directory / "event.json", self.directory / "outputs"
        cli.save(captured, self.event)
        api, stderr = GitHub(token="test-token"), io.StringIO()
        error = HTTPError("https://api.github.com/repos/owner/project/issues/7/comments", 403,
                          "Forbidden", {}, io.BytesIO(b'{"message":"Resource not accessible by integration"}'))
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request",
                                    "GITHUB_EVENT_PATH": str(captured), "GITHUB_OUTPUT": str(output),
                                    "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1"}), \
                patch.object(admission, "publication_allowed", return_value=True), \
                patch.object(admission, "GitHub", return_value=api), \
                patch.object(api, "pages", return_value=[]), \
                patch("nfv_workflow.github.urllib.request.urlopen", side_effect=error), \
                redirect_stderr(stderr):
            self.assertEqual(admission.main(), 1)
        self.assertIn("POST /repos/owner/project/issues/7/comments: HTTP 403", stderr.getvalue())
        self.assertIn("Resource not accessible by integration", stderr.getvalue())
        self.assertFalse(output.exists())


class TemplateTests(unittest.TestCase):
    template = Path(__file__).parents[2] / ".github" / "workflows"
    package = Path(__file__).parents[1]

    def source(self):
        return (self.template / "nfv-pr-review.md").read_text(encoding="utf-8")

    def lock(self):
        return (self.template / "nfv-pr-review.lock.yml").read_text(encoding="utf-8")

    def test_manual_lean_benchmark_never_runs_on_prs_or_nightly_events(self):
        source = (self.template / "nfv-lean-bench.yml").read_text(encoding="utf-8")
        triggers = source.split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]
        self.assertEqual(re.findall(r"(?m)^  (\w+):$", triggers), ["workflow_dispatch"])
        self.assertIn("contents: read", source)
        self.assertIn("copilot-requests: none", source)
        self.assertNotRegex(source, r"(?m)^\s+[\w-]+:\s*write\s*$")
        self.assertIn("ref: ${{ github.sha }}", source)
        self.assertIn("persist-credentials: false", source)
        self.assertIn("nfv.lean_benchmark evaluate", source)
        self.assertIn('default: "claude-opus-5.5"', source)
        self.assertIn("NFV_MODEL: ${{ inputs.model }}", source)
        self.assertIn('--profile "$NFV_PROFILE"', source)
        self.assertIn("Both verifies first, then refutes using the same frozen model", source)
        self.assertIn("NFV_PHASE: ${{ inputs.phase }}", source)
        self.assertNotIn('["unbounded","refute"]', source)
        self.assertIn("COPILOT_GITHUB_TOKEN is required", source)
        self.assertIn("NFV_EXPECTED_LOGIN", source)
        self.assertIn("2>&1 | tee", source)
        self.assertIn("set -euo pipefail", source)
        self.assertIn("--succeeded \"$EVALUATION_SUCCEEDED\"", source)
        self.assertIn("if: always() && steps.prepare.outcome == 'success'", source)
        self.assertIn("include-hidden-files: true", source)
        self.assertNotIn("continue-on-error", source)

    def test_public_release_checkout_needs_no_release_secret(self):
        for name, count in (("nfv-pr-review", 2), ("nfv-source-context", 1)):
            for suffix in (".md", ".lock.yml"):
                with self.subTest(name=name, suffix=suffix):
                    source = (self.template / (name + suffix)).read_text(encoding="utf-8")
                    checkouts = []
                    block = None
                    for line in source.splitlines():
                        stripped = line.lstrip()
                        if stripped.startswith(("- uses: actions/checkout@", "uses: actions/checkout@")):
                            block = []
                            checkouts.append(block)
                        elif stripped.startswith("- "):
                            block = None
                        elif block is not None:
                            block.append(stripped)
                    plugin = [block for block in checkouts
                              if "repository: microsoft/neuro-formal-verification" in block]
                    self.assertEqual(len(plugin), count)
                    for block in plugin:
                        self.assertIn("ref: ${{ vars.NFV_RELEASE_SHA }}", block)
                        self.assertIn("persist-credentials: false", block)
                        self.assertFalse(any(line.startswith("token:") for line in block))

    def test_prototype_maturity_preserves_nfv_identifiers(self):
        self.assertIn("a prototype implementation", self.source())
        self.assertIn('name: "NFV PR reviewer"\n', self.lock())
        source = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
        self.assertIn("prototype", source)
        self.assertNotIn("Prototyp:", source)

    def test_readme_is_a_short_overview_with_installation_and_reference_links(self):
        source = (self.package / "README.md").read_text(encoding="utf-8")
        overview = source.split("\n## ", 1)[0]
        self.assertLessEqual(len(overview.split()), 150)
        self.assertIn("https://arxiv.org/abs/2608.21516", source)
        self.assertIn("](ONBOARDING.md)", source)
        self.assertIn("](REFERENCE.md)", source)
        self.assertIn("](FAQ.md)", source)
        self.assertTrue((self.package / "FAQ.md").is_file())
        self.assertIn("](ONBOARDING.md#upgrade-an-existing-installation)", source)
        self.assertIn('<a id="upgrade-an-existing-installation"></a>', source)
        for image in ("nfv-report-refutation.png", "nfv-report-refutation-dafny.png",
                      "nfv-report-verification.png"):
            self.assertIn(f"](images/{image})", source)
            self.assertTrue((self.package / "images" / image).is_file())
        example = (self.package / "images" / "report-examples.html").read_text(encoding="utf-8")
        self.assertIn("NFV: 1 refuted, 5 verified", example)
        self.assertLess(example.index("</span>P4"), example.index("</span>P1"))
        self.assertIn("Not every refutation includes a model-checked candidate fix.", source)
        self.assertIn("Verification details</summary>", example)
        self.assertIn("Minimized Dafny</summary>", example)
        self.assertIn("<strong>Postcondition</strong>", example)
        self.assertIn("<strong>Formal Dafny code</strong>", example)
        self.assertIn("while i &lt; |layerOrder|", example)
        self.assertNotRegex(example, r"https?://|[a-f0-9]{40}|actions/runs/|/model\.dfy")
        self.assertIn(
            "ensures success ==> (format == 7 && exportPresent && "
            "((!hasExportPlan ==> exportIsNull) && (hasExportPlan ==> "
            "(!exportIsNull && serializedExportPlan == convertedExportPlan))))",
            html.unescape(example),
        )
        reference = (self.package / "REFERENCE.md").read_text(encoding="utf-8")
        self.assertIn("FAQ.md#repository-permission-policies", reference)
        self.assertIn("](MAINTAINER.md)", reference)
        maintainer = (self.package / "MAINTAINER.md").read_text(encoding="utf-8")
        for heading in ("Installer and workflow maintenance",
                        "Local commands and model configuration"):
            self.assertNotIn(f"## {heading}", reference)
            self.assertIn(f"## {heading}", maintainer)
        self.assertIn("For developers and maintainers", maintainer)
        self.assertIn("](REFERENCE.md)", maintainer)
        faq = (self.package / "FAQ.md").read_text(encoding="utf-8")
        self.assertIn("## Repository permission policies", faq)
        self.assertNotIn("### Upgrade an existing installation", reference)
        onboarding = (self.package / "ONBOARDING.md").read_text(encoding="utf-8")
        self.assertIn("](FAQ.md)", onboarding)
        self.assertNotIn("README.md#", onboarding)
        self.assertIn("FAQ.md#what-must-the-installation-preserve-and-check", onboarding)
        self.assertIn("## Upgrade an existing installation", onboarding)
        self.assertIn("](#upgrade-an-existing-installation)", onboarding)
        self.assertNotIn("REFERENCE.md#upgrade-an-existing-installation", onboarding)
        self.assertIn("REFERENCE.md#configure-github-agentic-workflows", onboarding)

    def test_onboarding_and_copied_skill_keep_release_selection_immutable(self):
        onboarding = (self.package / "ONBOARDING.md").read_text(encoding="utf-8")
        skill = (self.package.parent / ".github" / "skills" / "nfv-pr-review" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("NFV release: latest stable", onboarding)
        for value in ("releases/latest", "releases/tags/<TAG>", "git/ref/tags/<TAG>",
                      "git/tags/<OBJECT_SHA>", "`draft: false`", "`prerelease: false`",
                      "`target_commitish`", "`--ref <SHA>`", "version tag and resolved SHA"):
            self.assertIn(value, onboarding)
        for source in (onboarding, skill):
            self.assertNotIn("latest commit on NFV's", source)
            self.assertIn("older", source)
            self.assertIn("--ref <SHA>", source)
        self.assertIn("ONBOARDING.md#select-a-release", skill)
        self.assertIn("NFV v0.1.1 uses gh-aw v0.88.7", onboarding)
        for source in (onboarding, skill):
            self.assertIn("`COMPILER` pin", source)

    def test_aw_package_installs_the_template(self):
        manifest = (self.package / "aw.yml").read_text(encoding="utf-8")
        self.assertIn('manifest-version: "1"', manifest)
        self.assertIn("  - .github/workflows/nfv-pr-review.md\n", manifest)
        self.assertIn("  - .github/workflows/nfv-source-context.md\n", manifest)
        self.assertTrue((self.package / "README.md").exists())

    def test_reviewer_triggers_on_ready_non_draft_prs_only(self):
        source, lock = self.source(), self.lock()
        self.assertIn("types: [opened, ready_for_review]", source)
        gate = ("vars.NFV_RELEASE_SHA != '' && "
                "github.event.pull_request.draft == false && "
                "(github.event.action == 'opened' || github.event.action == 'ready_for_review')")
        self.assertEqual(source.count("if: " + gate), 3)
        self.assertIn("github.event.action == 'ready_for_review'", lock)
        self.assertIn("cancel-in-progress: false", source)
        self.assertIn("noop:\n    report-as-issue: false", source)
        self.assertNotIn("slash_command", source)
        self.assertIn("  pull_request:\n", source)
        self.assertIn("  pull_request:\n", lock)
        self.assertNotIn("pull_request_target", source)
        self.assertNotIn('"has_pull_request_target":true', lock)
        self.assertIn("  roles: all\n", source)
        self.assertIn("github.event.pull_request.head.repo.id == github.repository_id", lock)
        for template in (source, lock):
            self.assertNotIn("github.event.pull_request.base.ref", template)
            self.assertNotRegex(template, r"(?m)^\s+branches(?:-ignore)?:")
        self.assertFalse((self.template / "agentic_commands.yml").exists())

    def test_admission_precedes_both_sessions_and_has_only_scoped_reservation_writes(self):
        source, lock = self.source(), self.lock()
        self.assertIn("needs: [nfv_admission]\n", source)
        self.assertIn("&& needs.nfv_admission.outputs.admitted == 'true'", source)
        self.assertIn("needs: [nfv_admission, repository_context]", source)
        self.assertIn("run: python -m nfv_workflow.admission", source)
        gate = lock.split("\n  nfv_admission:", 1)[1].split("\n  repository_context:", 1)[0]
        self.assertIn("pull-requests: write", gate)
        self.assertNotIn("issues: write", gate)
        source_gate = source.split("\n  nfv_admission:", 1)[1].split("\n  repository_context:", 1)[0]
        self.assertIn("pull-requests: write", source_gate)
        self.assertNotIn("issues: write", source_gate)
        self.assertIn("needs.nfv_admission.outputs.admitted == 'true'", lock)
        self.assertNotIn("  synchronize", lock)
        for name in ("nfv-pr-review", "nfv-source-context"):
            template = (self.template / f"{name}.md").read_text(encoding="utf-8")
            self.assertIn('--event "$GITHUB_EVENT_PATH" --event-snapshot', template)

    def test_budget_failure_precedes_admission_and_keeps_eligible_context_runnable(self):
        for name, job in (("nfv-pr-review", "nfv_admission"),
                          ("nfv-source-context", "nfv_budget_status")):
            for suffix in (".md", ".lock.yml"):
                with self.subTest(name=name, suffix=suffix):
                    source = (self.template / (name + suffix)).read_text(encoding="utf-8")
                    block = re.search(rf"(?ms)^  {job}:\n(.*?)(?=^  \w|\Z)", source)[1]
                    condition = re.search(r"(?m)^    if: (.*(?:\n      [^\n]*)*)", block)[1]
                    self.assertTrue(condition.startswith(("vars.NFV_RELEASE_SHA", ">\n")))
                    # The gate job must succeed under budget, not be skipped and
                    # consequently skip the agent that depends on every custom job.
                    self.assertNotIn("daily_ai_credits", condition)
                    self.assertRegex(block, r"needs: (?:\[activation\]|activation)\n")
                    first = block.split("    steps:\n", 1)[1]
                    if suffix == ".lock.yml":
                        before_guard, first = first.split("      - name: Fail if", 1)
                        self.assertIn("name: Configure GH_HOST for enterprise compatibility", before_guard)
                        self.assertNotIn("uses:", before_guard)
                        first = "      - name: Fail if" + first
                    self.assertRegex(first, r"^\s+- name: Fail if the daily AI-credit guard blocked")
                    self.assertIn("if: needs.activation.outputs.daily_ai_credits_exceeded == 'true'", first)
                    self.assertIn("NFV review was not performed", first)
                    self.assertIn("conservative estimates included in total", first)
                    self.assertNotIn("continue-on-error", block)
                    if job == "nfv_admission":
                        self.assertLess(block.index("exit 1"), block.index("Reserve the PR"))
            compiled = (self.template / (name + ".lock.yml")).read_text(encoding="utf-8")
            agent = re.search(r"(?ms)^  agent:\n(.*?)(?=^  \w|\Z)", compiled)[1]
            self.assertIn(f"- {job}", agent)
            self.assertIn("needs.activation.outputs.daily_ai_credits_exceeded != 'true'", agent)

    @unittest.skipUnless(shutil.which("bash"), "Requires bash for the Actions guard step")
    def test_budget_block_scripts_fail_with_accounting_and_no_reservation(self):
        import textwrap
        for name in ("nfv-pr-review", "nfv-source-context"):
            source = (self.template / (name + ".md")).read_text(encoding="utf-8")
            step = source.split("- name: Fail if the daily AI-credit guard blocked", 1)[1]
            script = re.search(r"run: \|\n((?:          [^\n]*\n)+)", step)[1]
            directory = Path(__file__).parent / ".general-scratch" / uuid.uuid4().hex
            directory.mkdir(parents=True)
            self.addCleanup(shutil.rmtree, directory)
            summary = directory.resolve() / "summary.txt"
            repository = Path(__file__).parents[2]
            environment = {**os.environ, "NFV_AIC_TOTAL": "5000", "NFV_AIC_ESTIMATED": "4000",
                           "NFV_AIC_THRESHOLD": "5000",
                           "GITHUB_STEP_SUMMARY": (directory.relative_to(repository) / "summary.txt").as_posix()}
            if os.name == "nt":
                environment["WSLENV"] = ":".join(filter(None, [
                    environment.get("WSLENV", ""), "NFV_AIC_TOTAL", "NFV_AIC_ESTIMATED",
                    "NFV_AIC_THRESHOLD", "GITHUB_STEP_SUMMARY",
                ]))
            result = subprocess.run(
                ["bash", "-e"], input=textwrap.dedent(script).encode(), capture_output=True,
                cwd=repository, env=environment,
                timeout=15,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("::error::NFV review was not performed", result.stdout.decode())
            self.assertTrue(summary.is_file(), result.stderr.decode())
            self.assertIn("5000 AIC", summary.read_text())
            self.assertIn("4000 AIC", summary.read_text())
            self.assertIn("not provider billing", summary.read_text())
            self.assertEqual([path.name for path in directory.iterdir()], ["summary.txt"])

    def test_reviewer_runtime_has_fixed_accounting_and_no_oidc_escalation(self):
        pin = "github/gh-aw-actions/setup@a83eaf07e756a15e65f669eb32d00787cf5a2569"
        for name in ("nfv-pr-review", "nfv-source-context"):
            lock = (self.template / (name + ".lock.yml")).read_text(encoding="utf-8")
            self.assertIn(pin, lock)
            self.assertNotIn("id-token:", lock)
            self.assertNotIn("conclusion_admission.cjs", lock)
        worker = (self.template / "nfv-source-context.lock.yml").read_text(encoding="utf-8")
        self.assertIn("GH_AW_ACTIVATION_CHECK_RUN_ID: ${{ job.check_run_id }}", worker)
        self.assertNotIn("INPUTS_JSON: ${{ toJSON(inputs) }}", worker)
        caller = self.source().split("\n  repository_context:", 1)[1].split("\n  agent:", 1)[0]
        self.assertNotIn("secrets: inherit", caller)
        self.assertIn("COPILOT_GITHUB_TOKEN: ${{ secrets.COPILOT_GITHUB_TOKEN }}", caller)

    def test_all_target_branches_activation_rejects_forks_without_auditing_pushes(self):
        gate = re.search(r"\n  activation:\n    name: activation\n    if: >\n(.*?)\n    runs-on:",
                         self.lock(), re.DOTALL).group(1)
        condition = (" ".join(gate.split()).replace("&&", "and").replace("||", "or")
                     .replace("false", "False").replace("null", "None"))
        for base, default, draft, action, head_id, expected in (
            ("master", "master", False, "opened", 1, True),
            ("main", "main", False, "ready_for_review", 1, True),
            ("dev", "dev", False, "opened", 1, True),
            ("release", "main", False, "opened", 1, True),
            ("feature/nested", "main", False, "ready_for_review", 1, True),
            ("main", "main", False, "opened", 2, False),
            ("main", "main", False, "ready_for_review", 2, False),
            ("main", "main", False, "opened", None, False),
            ("release", "main", False, "opened", 2, False),
            ("release", "main", True, "opened", 1, False),
            ("release", "main", False, "synchronize", 1, False),
            ("release", "main", False, "reopened", 1, False),
            ("main", "main", True, "opened", 2, False),
            ("main", "main", False, "synchronize", 2, False),
            ("main", "main", False, "reopened", 2, False),
        ):
            with self.subTest(base=base, default=default, draft=draft, action=action, head_id=head_id):
                github = SimpleNamespace(
                    event_name="pull_request",
                    repository_id=1,
                    event=SimpleNamespace(
                        action=action, repository=SimpleNamespace(default_branch=default),
                        pull_request=SimpleNamespace(
                            draft=draft, stack=None, base=SimpleNamespace(ref=base),
                            head=SimpleNamespace(repo=SimpleNamespace(id=head_id)),
                        ),
                    ),
                )
                for release in ("", "a" * 40):
                    with self.subTest(release=release):
                        scope = {"github": github, "vars": SimpleNamespace(NFV_RELEASE_SHA=release)}
                        self.assertEqual(expected and bool(release),
                                         eval(condition, {"__builtins__": {}}, scope))
        worker = (self.template / "nfv-source-context.lock.yml").read_text(encoding="utf-8")
        for compiled in (self.lock(), worker):
            self.assertNotIn("check_membership", compiled)
        self.assertIn("daily-ai-credits-workflow-guardrail", self.lock())

    def test_bootstrap_release_gate_precedes_both_inference_sessions(self):
        worker = (self.template / "nfv-source-context.md").read_text(encoding="utf-8")
        worker_lock = (self.template / "nfv-source-context.lock.yml").read_text(encoding="utf-8")
        self.assertIn("if: vars.NFV_RELEASE_SHA != ''\n", worker)
        self.assertIn("  activation:\n    name: activation\n    if: vars.NFV_RELEASE_SHA != ''\n", worker_lock)
        reviewer = self.lock().split("\n  activation:", 1)[1]
        self.assertRegex(reviewer, r"if: >\s+vars\.NFV_RELEASE_SHA != '' &&")

    def test_path_filters_skip_the_documentation_and_submodule_failure_cases(self):
        from nfv_workflow.repository_context import SUFFIXES
        source, lock = self.source(), self.lock()
        patterns = re.findall(r'^\s+- "(\*\*\.[^"]+)"$', source, re.MULTILINE)
        expected = {"**." + "".join(f"[{char}{char.upper()}]" for char in suffix[1:])
                    for suffix in SUFFIXES}
        self.assertEqual(set(patterns), expected)
        for pattern in patterns:
            self.assertIn('      - "' + pattern + '"', lock)
        for paths in (["doc/openvmm-upstream-roadmap.md", "openvmm"],
                      [".github/skills/project-maintenance/SKILL.md",
                       ".github/copilot-instructions.md", ".gitmodules"]):
            self.assertFalse(any(fnmatch.fnmatchcase(path, pattern)
                                 for path in paths for pattern in patterns))
        for path in ("main.py", "src/lib.rs", "include/header.hpp", "web/view.tsx",
                     "src/MAIN.C", "src/mixed.CpP", "pkg/HELPER.PY"):
            self.assertTrue(any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns), path)

    def test_source_context_binds_files_only_hints_and_guards_artifact_handoff(self):
        source = (self.template / "nfv-source-context.md").read_text(encoding="utf-8")
        lock = (self.template / "nfv-source-context.lock.yml").read_text(encoding="utf-8")
        self.assertIn("index = context_input(captured)", source)
        self.assertIn('"nfv-context.json",', source)
        self.assertIn("hints_only=True", source)
        self.assertIn('{"files": [{"path":', source)
        self.assertNotIn('"copy":', source)
        handoff = source.split("    handoff-context:", 1)[1].split("\nsteps:", 1)[0]
        self.assertEqual(handoff.count("if: ${{ needs.agent.result == 'success' }}"), 2)
        compiled_handoff = lock.split("\n  handoff_context:", 1)[1].split("\n  pre_activation:", 1)[0]
        self.assertEqual(compiled_handoff.count("if: ${{ needs.agent.result == 'success' }}"), 2)
        post = source.split("post-steps:", 1)[1].split("\n---\n", 1)[0]
        self.assertIn("name: nfv-source-context-validated\n", post)
        self.assertNotIn("download-artifact", post)
        self.assertLess(post.index("sanitize_manifest("), post.index("upload-artifact"))
        self.assertIn('root / "collection-status.json"', post)
        self.assertNotIn('load("nfv-context-input.json")', post)

    def test_billing_defaults_preserve_pat_auth_and_allow_an_org_billed_caller(self):
        source, lock = self.source(), self.lock()
        worker = (self.template / "nfv-source-context.md").read_text(encoding="utf-8")
        self.assertIn("  copilot-requests: none\n", source)
        self.assertIn("      copilot-requests: none\n", source)
        self.assertIn("  copilot-requests: none\n", worker)
        self.assertIn("      COPILOT_GITHUB_TOKEN:\n        required: false\n", worker)
        for compiled in (lock, (self.template / "nfv-source-context.lock.yml").read_text(encoding="utf-8")):
            self.assertNotRegex(compiled, r"(?m)^\s+copilot-requests: write$")
            self.assertIn("secrets.COPILOT_GITHUB_TOKEN", compiled)

    def test_evaluation_is_owned_by_a_deterministic_sandboxed_sdk_driver(self):
        source, lock = self.source(), self.lock()
        self.assertNotIn("  nfv_submit:", lock)
        self.assertNotIn("discussions: write", source)
        frontmatter, prompt = source.split("\n---\n", 1)
        setup = frontmatter.split("post-steps:", 1)[0]
        self.assertIn("copilot-sdk: true", setup)
        self.assertIn("driver: nfv-plugin/workflow/sandbox_driver.py", setup)
        self.assertIn('version: "1.0.103"', setup)
        self.assertIn("github-copilot-sdk==1.0.16", lock)
        self.assertNotIn("install_copilot_sdk.sh", lock)
        self.assertIn("GH_AW_COPILOT_SDK_DRIVER: 1", lock)
        self.assertIn('GH_AW_HARNESS_MAX_RETRIES: "0"', source)
        self.assertIn("GH_AW_HARNESS_MAX_RETRIES: 0", lock)
        self.assertIn("sandbox_driver.py", lock)
        self.assertNotIn("nfv-workflow extract", setup)
        self.assertNotIn("nfv-workflow audit", setup)
        self.assertIn("supervised foreground process", prompt)
        self.assertIn("There is no outer model session", prompt)
        self.assertIn('"./nfv-plugin[inference]"', source)
        self.assertNotIn("COPILOT_GITHUB_TOKEN:", setup.split("\nsteps:", 1)[1])
        self.assertNotIn('GITHUB_AW: "false"', source)
        self.assertNotIn("  bash:", source)
        self.assertNotIn("  edit:", source)
        self.assertIn("COPILOT_SDK_URI: http://127.0.0.1:3002", lock)
        self.assertNotIn("COPILOT_CLI_PATH=", source)
        self.assertIn('echo "NFV_PYTHON=$(command -v python)"', source)

    def test_report_is_posted_as_a_single_pr_comment(self):
        source = self.source()
        self.assertIn("add-comment:\n    max: 1\n    hide-older-comments: true\n", source)
        self.assertNotIn("pull-request-review", source)
        self.assertNotIn("APPROVE", source)
        self.assertIn("allowed: [defaults, arxiv.org]", source)

    def test_independent_sessions_have_a_bounded_cache_miss_allowance(self):
        source, lock = self.source(), self.lock()
        reviewer = lock.split("\n  detection:", 1)[0]
        self.assertIn("max-turns: 500\n", source)
        self.assertIn("max-turn-cache-misses: 500\n", source)
        self.assertIn(r'\"maxRuns\":500', reviewer)
        self.assertIn(r'\"maxCacheMisses\":500', reviewer)
        self.assertNotIn(r'\"maxCacheMisses\":5,', reviewer)
        self.assertIn(r'\"maxAiCredits\":${GH_AW_MAX_AI_CREDITS}', reviewer)

    def test_publication_uses_job_scoped_token_without_shared_override(self):
        for name in ("nfv-pr-review", "nfv-source-context"):
            with self.subTest(workflow=name):
                source = (self.template / f"{name}.md").read_text(encoding="utf-8")
                lock = (self.template / f"{name}.lock.yml").read_text(encoding="utf-8")
                self.assertIn("  github-token: ${{ secrets.GITHUB_TOKEN }}\n", source)
                outputs = lock.split("\n  safe_outputs:", 1)[1]
                process = outputs.split("      - name: Process Safe Outputs\n", 1)[1].split("\n      - ", 1)[0]
                self.assertIn("github-token: ${{ secrets.GITHUB_TOKEN }}", process)
                self.assertNotIn("secrets.GH_AW_GITHUB_TOKEN", process)
                self.assertIn('GH_AW_GITHUB_TOKEN_SOURCE: "github_actions"', process)
                self.assertNotIn("continue-on-error:", process)
                if name == "nfv-pr-review":
                    self.assertRegex(outputs, r"(?m)^      issues: write(?: #.*)?$")
                    self.assertRegex(outputs, r"(?m)^      pull-requests: write(?: #.*)?$")

    def test_reusable_workers_fit_the_callers_permission_ceiling(self):
        callers = {
            "nfv-source-context": (self.source(), "repository_context"),
            "nfv-micro-bench-worker": (
                (self.template / "nfv-micro-bench.yml").read_text(encoding="utf-8"), "evaluate"),
        }
        levels = {"none": 0, "read": 1, "write": 2}
        for name, (caller, job) in callers.items():
            with self.subTest(workflow=name):
                source = (self.template / f"{name}.md").read_text(encoding="utf-8")
                lock = (self.template / f"{name}.lock.yml").read_text(encoding="utf-8")
                block = re.search(rf"(?ms)^  {job}:\n(.*?)(?=^  \S|\Z)", caller)[1]
                permissions = re.search(r"(?ms)^    permissions:\n(.*?)(?=^    \S|\Z)", block)[1]
                ceiling = dict(re.findall(r"(?m)^      ([\w-]+): (none|read|write)(?:\s|$)", permissions))
                for scope, level in re.findall(
                        r"(?m)^      ([\w-]+): (none|read|write)(?:\s|$)", lock):
                    self.assertLessEqual(levels[level], levels[ceiling.get(scope, "none")], scope)
                self.assertIn("threat-detection:\n    report-as-issue: false", source)
                self.assertIn("\n  detection:\n", lock)
                handoff = "handoff_context" if name == "nfv-source-context" else "benchmark_checkpoint"
                compiled_handoff = re.search(
                    rf"(?ms)^  {handoff}:\n(.*?)(?=^  \S|\Z)", lock)[1]
                self.assertIn("needs.detection.result == 'success'", compiled_handoff)
                self.assertNotRegex(lock, r"(?m)^      issues: write(?:\s|$)")

    def test_safe_output_timeout_does_not_inherit_the_new_slim_default(self):
        for name in ("nfv-pr-review", "nfv-source-context", "nfv-micro-bench-worker"):
            with self.subTest(workflow=name):
                lock = (self.template / f"{name}.lock.yml").read_text(encoding="utf-8")
                outputs = lock.split("\n  safe_outputs:", 1)[1]
                self.assertRegex(outputs, r"(?m)^    timeout-minutes: 45$")

    def test_trusted_inputs_are_read_only_in_the_sandbox(self):
        source, lock = self.source(), self.lock()
        self.assertIn('bundle="$RUNNER_TEMP/gh-aw/nfv/bundle.json"', source)
        self.assertIn('tool_dir="$RUNNER_TEMP/gh-aw/nfv-tools"', source)
        self.assertIn('--mount "${RUNNER_TEMP}/gh-aw:${RUNNER_TEMP}/gh-aw:ro"', lock)
        self.assertIn("ref: ${{ vars.NFV_RELEASE_SHA }}", lock)
        self.assertIn("persist-credentials: false", source)
        self.assertNotIn("ref: ${{ github.event.pull_request.head.sha }}", lock)
        self.assertIn("path: ${{ runner.temp }}/nfv-context\n", source)
        self.assertIn('NFV_CONTEXT_MANIFEST: ${{ runner.temp }}/nfv-context/context.json', source)
        self.assertIn('--manifest "$NFV_CONTEXT_MANIFEST"', source)

    def test_driver_uses_writable_evidence_separate_from_read_only_inputs(self):
        source, lock = self.source(), self.lock()
        self.assertIn('Path("nfv-input.json").write_text', source)
        self.assertIn('Path("nfv-input.json").write_text', lock.replace(r'\"', '"'))
        self.assertNotIn("nfv-comment.md", source)
        self.assertIn('echo "NFV_OUT=/tmp/gh-aw/sandbox/agent/logs/nfv"', source)
        prompt = source.split("\n---\n", 1)[1]
        self.assertIn("Only the deterministic driver submits", prompt)
        self.assertIn("Never edit, summarize, add to", prompt)
        self.assertIn("Incomplete extraction", prompt)

    def test_post_steps_only_retain_evidence_and_never_run_analysis(self):
        source = self.source()
        block = source.split("post-steps:", 1)[1].split("\n---\n", 1)[0]
        self.assertNotIn("run:", block)
        self.assertNotIn("nfv-workflow", block)
        self.assertIn("if: always()\n    uses: actions/upload-artifact@", source)
        self.assertIn("name: nfv-evidence", source)
        self.assertIn("name: nfv-summary-${{ github.run_attempt }}", block)
        self.assertIn("path: /tmp/gh-aw/sandbox/agent/logs/nfv/summary.json", block)
        self.assertIn("path: /tmp/gh-aw/sandbox/agent/logs/nfv", block)
        prompt = source.split("\n---\n", 1)[1]
        self.assertIn("never fabricate a", prompt)
        self.assertIn("report or publish incremental evidence", prompt)

    def test_attempt_status_is_separate_from_completed_property_outcomes(self):
        prompt = self.source().split("\n---\n", 1)[1]
        self.assertIn("Completed analyses submit all four property outcomes", prompt)
        self.assertIn("property type-check/model-validation failures", prompt)
        self.assertIn("review-status.json", prompt)
        self.assertIn("never fabricates a completed", prompt)

    def test_extraction_targets_implementation_not_invented_solver_responses(self):
        intent = (Path(__file__).parents[1] / "src/nfv_workflow/intent_prompt.txt").read_text(encoding="utf-8")
        self.assertIn("Prefer changed implementation functions", intent)
        self.assertIn("Do not select a test/caller expectation", intent)
        self.assertIn("treating that callee's result as an unconstrained input", intent)
        self.assertIn("caller's own logic", intent)
        self.assertIn("Do not decompose an intention into atomic", intent)
        self.assertIn("There is NO later property-splitting stage", intent)
        prompt = (Path(__file__).parents[1] / "src/nfv_workflow/general_prompt.txt").read_text(encoding="utf-8")
        self.assertIn("Conjunctions and multiple ensures are permitted", " ".join(prompt.split()))
        self.assertIn("negates their complete conjunction", " ".join(prompt.split()))

    def test_verifier_uses_hash_pinned_archive_and_explicit_bundled_z3(self):
        source = self.source()
        self.assertIn("a46a9ff7cdd720f7955854c78e95df13f4cfe6b80691b05f8654fe19e8267179", source)
        self.assertIn("-name 'z3-4.12.1'", source)
        self.assertIn('echo "NFV_Z3_PATH=${solvers[0]}" >> "$GITHUB_ENV"', source)
        self.assertIn('echo "NFV_DAFNY_PATH=$dafny_dir/dafny" >> "$GITHUB_ENV"', source)
        self.assertNotIn("setup-dafny-action", source)

    def test_review_backend_selects_pinned_toolchain_before_inference(self):
        source, lock = self.source(), self.lock()
        for value in (source, lock.replace('\\"', '"')):
            self.assertIn("vars.NFV_BACKEND", value)
            self.assertIn("NFV_BACKEND must be dafny or lean", value)
            self.assertIn("lean-4.19.0-linux.tar.zst", value)
            self.assertIn("6fe3ce97a58f44e2b3567d455b994eacec5bfe9ae7774f2a573444480ba813fe", value)
            self.assertIn('echo "NFV_LEAN_PATH=$lean_dir/bin/lean" >> "$GITHUB_ENV"', value)
            self.assertIn('echo "NFV_BACKEND=$NFV_BACKEND" >> "$GITHUB_ENV"', value)
        self.assertIn("if: vars.NFV_BACKEND == '' || vars.NFV_BACKEND == 'dafny'", source)
        self.assertIn("if: vars.NFV_BACKEND == 'lean'", source)
        self.assertLess(source.index("Validate backend before admission"), source.index("Reserve the PR's"))
        self.assertLess(source.index("Install pinned Lean"), source.index("Install trusted plugin"))
        self.assertNotIn("vars.NFV_BACKEND", (self.template / "nfv-micro-bench-worker.md").read_text(
            encoding="utf-8"))

    def test_separate_source_only_session_precedes_analysis(self):
        source, lock = self.source(), self.lock()
        worker = (self.template / "nfv-source-context.md").read_text(encoding="utf-8")
        self.assertIn("uses: ./.github/workflows/nfv-source-context.lock.yml", source)
        self.assertIn("needs: [nfv_admission, repository_context]", source)
        self.assertIn("repository_context", lock.split("  agent:", 1)[1].split("steps:", 1)[0])
        self.assertIn("name: nfv-source-context", source)
        self.assertIn("nfv-workflow enrich", source)
        self.assertIn("--sources-dir nfv-src", source)
        self.assertIn("workflow_call:", worker)
        self.assertIn("fetch-depth: 1", worker)
        self.assertIn("ref: ${{ github.event.pull_request.base.sha }}", worker)
        self.assertNotIn("head.sha }}", worker)
        self.assertNotIn("  bash:", worker)
        self.assertIn("report-failure-as-issue: false", worker)
        worker_lock = (self.template / "nfv-source-context.lock.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"(?m)^\s+(?:contents|issues|pull-requests): write$", worker_lock), [])
        self.assertNotIn('"create_issue"', worker_lock)
        self.assertIn("Do not execute repository code, build, test", worker)
        self.assertIn("submodules: false", worker)
        self.assertIn("lfs: false", worker)
        self.assertTrue((self.template / "nfv-source-context.lock.yml").exists())

    def test_source_context_initializes_workspace_before_generated_git_setup(self):
        source = (self.template / "nfv-source-context.md").read_text(encoding="utf-8")
        lock = (self.template / "nfv-source-context.lock.yml").read_text(encoding="utf-8")
        marker = "Initialize empty workspace repository (no PR code is checked out)"
        self.assertLess(source.index(marker), source.index("Capture immutable PR changes as data"))
        self.assertLess(lock.index(marker), lock.index("Configure Git credentials"))


class WorkspaceBootstrapTests(ScratchTest):
    def test_source_context_bootstrap_supports_local_git_without_checking_out_source(self):
        source = (TemplateTests.template / "nfv-source-context.md").read_text(encoding="utf-8")
        block = source.split("  - name: Initialize empty workspace repository", 1)[1]
        script = block.split("    run: |\n", 1)[1].split("  - name:", 1)[0]
        variables = {"GITHUB_WORKSPACE": str(self.directory.resolve()),
                     "GITHUB_SERVER_URL": "https://github.invalid", "GITHUB_REPOSITORY": "test/source"}
        for line in script.strip().splitlines():
            command = [Template(arg).substitute(variables) for arg in shlex.split(line.strip())]
            subprocess.run(command, check=True, capture_output=True, text=True)
        subprocess.run(["git", "-C", str(self.directory), "config", "--local", "nfv.bootstrap", "ok"],
                       check=True, capture_output=True, text=True)
        origin = subprocess.run(["git", "-C", str(self.directory), "remote", "get-url", "origin"],
                                check=True, capture_output=True, text=True)
        self.assertEqual(origin.stdout.strip(), "https://github.invalid/test/source.git")
        tracked = subprocess.run(["git", "-C", str(self.directory), "ls-files"],
                                 check=True, capture_output=True, text=True)
        self.assertEqual(tracked.stdout, "")


class ExtractionInputTests(ScratchTest):
    def script(self):
        source = TemplateTests().source()
        block = source.split('      python - "$bundle" <<\'PY\'\n', 1)[1].split("\n      PY", 1)[0]
        return "\n".join(line[6:] for line in block.splitlines()) + "\n"

    def test_index_preserves_grounding_without_copying_source_or_environment(self):
        data = bundle()
        data["sources"]["src/f.cpp"]["text"] += "source-only marker\n" * 50000
        data["context_omissions"] = ["src/other.cpp: unavailable"]
        before = copy.deepcopy(data)
        captured = self.directory / "bundle.json"
        captured.write_text(json.dumps(data), encoding="utf-8")
        with patch.dict(os.environ, {"NFV_TEST_ENV_VALUE": "environment-only marker"}):
            result = subprocess.run([sys.executable, "-", str(captured.resolve())],
                                    input=self.script(), cwd=self.directory,
                                    capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        path = self.directory / "nfv-input.json"
        index = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual({"identity", "signals", "changed", "captured_paths", "context_omissions",
                          "repository_context", "function_catalog"}, set(index))
        for key in ("identity", "signals", "changed", "context_omissions"):
            self.assertEqual(data[key], index[key])
        self.assertEqual(sorted(data["sources"]), index["captured_paths"])
        self.assertLess(path.stat().st_size, 2000)
        self.assertNotIn("source-only marker", path.read_text(encoding="utf-8"))
        self.assertNotIn("environment-only marker", path.read_text(encoding="utf-8"))
        self.assertNotIn(b"\r\n", path.read_bytes())
        self.assertEqual(before, json.loads(captured.read_text(encoding="utf-8")))

    def test_missing_or_invalid_bundle_fails_without_empty_input(self):
        captured = self.directory / "bundle.json"
        for value in (None, "{invalid", json.dumps({"signals": []})):
            with self.subTest(value=value):
                if value is not None:
                    captured.write_text(value, encoding="utf-8")
                result = subprocess.run([sys.executable, "-", str(captured.resolve())],
                                        input=self.script(), cwd=self.directory,
                                        capture_output=True, text=True)
                self.assertNotEqual(0, result.returncode)
                self.assertTrue(result.stderr)
                self.assertFalse((self.directory / "nfv-input.json").exists())

    def test_superseded_context_handoff_requires_the_same_trusted_snapshot(self):
        block = TemplateTests().source().split('ready=$(python - "$collection" <<\'PY\'\n', 1)[1]
        script = "\n".join(line[6:] for line in block.split("\n      PY", 1)[0].splitlines()) + "\n"
        path = self.directory / "status.json"
        context = self.directory / "downloaded context" / "context.json"
        context.parent.mkdir()
        record = {"schema": 1, "kind": "nfv-collection-attempt",
                  "identity": bundle()["identity"], "status": "collected"}
        for matching in (True, False):
            with self.subTest(matching=matching):
                cli.save(path, record)
                skipped = {**record, "status": "superseded", "diagnostic": "PR changed"}
                if not matching:
                    skipped["identity"] = {**record["identity"], "head_sha": "f" * 40}
                cli.save(context, skipped)
                result = subprocess.run([sys.executable, "-", str(path.resolve())],
                                        input=script, cwd=self.directory, capture_output=True, text=True,
                                        env={**os.environ, "NFV_CONTEXT_MANIFEST": str(context.resolve())})
                self.assertEqual(result.returncode == 0, matching, result.stderr)
                self.assertEqual(cli.load(path), skipped if matching else record)
                if matching:
                    self.assertEqual(result.stdout.strip(), "false")
                self.assertFalse((self.directory / "nfv-input.json").exists())

    def test_source_context_handoff_uses_trusted_status_not_agent_input(self):
        source = (TemplateTests.template / "nfv-source-context.md").read_text(encoding="utf-8")
        preparation = source.split('      python - "$bundle" "$collection" <<\'PY\'\n', 1)[1]
        preparation = "\n".join(line[6:] for line in preparation.split("\n      PY", 1)[0].splitlines()) + "\n"
        block = source.split("post-steps:", 1)[1].split("      python - <<'PY'\n", 1)[1]
        script = "\n".join(line[6:] for line in block.split("\n      PY", 1)[0].splitlines()) + "\n"
        root = self.directory / "gh-aw" / "nfv-context"
        root.mkdir(parents=True)
        data = bundle()
        data["source_inventory"] = sorted(data["sources"])
        cli.save(root / "bundle.json", data)
        record = {"schema": 1, "kind": "nfv-collection-attempt",
                  "identity": data["identity"], "status": "collected"}
        cli.save(self.directory / "nfv-context.json", {"files": []})
        for superseded in (False, True):
            with self.subTest(superseded=superseded):
                collection_record = {**record, "status": "superseded", "diagnostic": "PR changed"} if superseded else record
                cli.save(root / "collection-status.json", collection_record)
                if superseded:
                    (root / "bundle.json").unlink()
                prepared = subprocess.run([sys.executable, "-", str(root / "bundle.json"),
                                           str(root / "collection-status.json")], input=preparation,
                                          cwd=self.directory, capture_output=True, text=True)
                self.assertEqual(prepared.returncode, 0, prepared.stderr)
                index = cli.load(self.directory / "nfv-context-input.json")
                self.assertEqual(index["identity"], record["identity"])
                if superseded:
                    self.assertEqual(index, collection_record)
                cli.save(self.directory / "nfv-context-input.json",
                         record if superseded else {**record, "status": "superseded"})
                result = subprocess.run([sys.executable, "-"], input=script, cwd=self.directory,
                                        env={**os.environ, "RUNNER_TEMP": str(self.directory.resolve())},
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                handoff = cli.load(self.directory / "nfv-context-validated" / "context.json")
                self.assertEqual(handoff, collection_record if superseded else {"identity": data["identity"], "files": []})


class AuditTests(ScratchTest):
    def test_infrastructure_errors_preserve_evidence_without_rendering_a_review(self):
        from unittest.mock import AsyncMock
        proposals, captured, out = (self.directory / name for name in ("p.json", "b.json", "out"))
        proposals.write_text("[]")
        captured.write_text(json.dumps(bundle()))
        for completed, errors in ((False, ["Model inference failed: HTTP 403"]),
                                  (False, []), (True, ["Dafny unavailable"])):
            report = {"completed": completed, "errors": errors}
            async def failed(*args):
                (out / "report.json").write_text(json.dumps(report))
                return report
            with self.subTest(completed=completed, errors=errors), \
                    patch.dict(os.environ, {"NFV_BUNDLE": str(captured), "NFV_OUT": str(out)}), \
                    patch("nfv_workflow.cli.run_general", new=AsyncMock(side_effect=failed)), \
                    patch("nfv_workflow.publish.comment") as render_comment:
                with self.assertRaisesRegex(Abstain, "NFV audit incomplete"):
                    audit(proposals, (6, 2, 60))
            render_comment.assert_not_called()
            self.assertEqual(json.loads((out / "report.json").read_text()), report)
            self.assertFalse((out / "comment.md").exists())

    def test_failed_restart_cannot_leave_stale_publishable_outputs(self):
        proposals, captured = self.directory / "p.json", self.directory / "b.json"
        proposals.write_text("[]")
        captured.write_text(json.dumps(bundle()))
        out = self.directory / "out"
        out.mkdir()
        names = ("comment.md", "report.json", "presentation.json", "presentation-diagnostics.json")
        for name in names:
            (out / name).write_text("stale output")
        with patch.dict(os.environ, {"NFV_BUNDLE": str(captured), "NFV_OUT": str(out)}), \
                patch("nfv_workflow.cli.run_general", side_effect=TimeoutError("client startup")):
            with self.assertRaises(TimeoutError):
                audit(proposals, (6, 2, 60))
        self.assertTrue(all(not (out / name).exists() for name in names))

    def test_requires_trusted_bundle(self):
        (self.directory / "p.json").write_text("[]")
        with patch.dict(os.environ, {"NFV_BUNDLE": "", "NFV_OUT": str(self.directory / "out")}):
            with self.assertRaises(Abstain):
                audit(self.directory / "p.json", (6, 2, 60))

    def test_no_properties_writes_no_review(self):
        (self.directory / "p.json").write_text("[]")
        (self.directory / "b.json").write_text(json.dumps(bundle()))
        out = self.directory / "out"
        with patch.dict(os.environ, {"NFV_BUNDLE": str(self.directory / "b.json"), "NFV_OUT": str(out),
                                     "GITHUB_REPOSITORY": "owner/project", "GITHUB_RUN_ID": "1"}):
            summary = audit(self.directory / "p.json", (6, 2, 60))
        self.assertEqual(summary["findings"], 0)
        body = Path(summary["comment"]).read_text(encoding="utf-8")
        self.assertIn("0 refuted, 0 verified", body)
        self.assertIn("resources exhausted: 0", body)
        self.assertIn("/actions/runs/1", body)
        self.assertTrue((out / "report.json").exists() or (out / "proposals.json").exists())

    def test_no_finding_comment_lists_formalized_properties(self):
        data = bundle()
        report = {"identity": data["identity"], "findings": [], "errors": [],
                  "abstentions": [{"id": "p1", "reason": "Abstain: no witness"}],
                  "properties": [{"id": "p1", "path": "src/f.cpp", "lines": [2], "quote": "never negative",
                                  "property": "result is never negative", "formalized": "result >= 0",
                                  "status": "abstained"}]}
        body = comment(report, data, "https://github.com/owner/project/actions/runs/1", 1)
        self.assertIn("## Intended properties checked", body)
        self.assertIn("**result is never negative** (`src/f.cpp:2`) \u2014 abstained", body)
        self.assertIn("Quoted claim: never negative", body)
        self.assertIn("```dafny\nensures result >= 0\n```", body)
        self.assertIn("p1: Abstain: no witness", body)

    def test_awf_provider_targets_the_api_proxy(self):
        with patch.dict(os.environ, {}, clear=True):
            provider = awf_provider()
        self.assertEqual(provider, {"type": "openai", "wire_api": "responses",
                                    "base_url": "http://api-proxy:10002",
                                    "api_key": "dummy-byok-key-for-offline-mode"})
        with patch.dict(os.environ, {"COPILOT_API_URL": "http://172.30.0.30:10002"}, clear=True):
            self.assertEqual(awf_provider()["base_url"], "http://172.30.0.30:10002")
        with patch.dict(os.environ, {"COPILOT_PROVIDER_BASE_URL": "http://api-proxy:12345",
                                     "COPILOT_PROVIDER_TYPE": "anthropic"}, clear=True):
            self.assertEqual(awf_provider(), {"type": "anthropic", "base_url": "http://api-proxy:12345",
                                             "api_key": "dummy-byok-key-for-offline-mode"})
        with patch.dict(os.environ, {"COPILOT_PROVIDER_TYPE": "unknown"}, clear=True):
            with self.assertRaises(Abstain):
                awf_provider()

    def test_rejects_non_array_proposals(self):
        (self.directory / "p.json").write_text("{}")
        (self.directory / "b.json").write_text(json.dumps(bundle()))
        with patch.dict(os.environ, {"NFV_BUNDLE": str(self.directory / "b.json"),
                                     "NFV_OUT": str(self.directory / "out")}):
            with self.assertRaises(Abstain):
                audit(self.directory / "p.json", (6, 2, 60))

    def test_budget_comes_from_trusted_environment(self):
        from nfv_workflow.general import Limits
        self.assertEqual(audit_limits({}), Limits())
        self.assertEqual(audit_limits({"NFV_SYNTAX_ROUNDS": "", "NFV_PROOF_ROUNDS": " "}), Limits())
        limits = audit_limits({"NFV_SYNTAX_ROUNDS": "10", "NFV_PROOF_ROUNDS": "20",
                               "NFV_PROOF_ROUNDS_VERIF": "7", "NFV_NUM_REFUT": "3",
                               "NFV_VERIFIER_TIMEOUT": "120", "NFV_PROPERTY_SECONDS": "2700"})
        self.assertEqual((limits.syntax_rounds, limits.proof_rounds, limits.verifier_timeout,
                          limits.entry_seconds, limits.model_timeout, limits.proof_rounds_verif,
                          limits.num_refut), (10, 20, 120, 2700, 240, 7, 3))
        for bad in ({"NFV_PROOF_ROUNDS": "31"}, {"NFV_SYNTAX_ROUNDS": "-1"},
                    {"NFV_PROOF_ROUNDS_VERIF": "31"}, {"NFV_NUM_REFUT": "0"},
                    {"NFV_NUM_REFUT": "31"}, {"NFV_PROOF_ROUNDS_VERIF": "-1"},
                    {"NFV_VERIFIER_TIMEOUT": "0"}, {"NFV_PROPERTY_SECONDS": "1e3"}):
            with self.assertRaises(Abstain):
                audit_limits(bad)

    def test_workflow_exports_budget_variables(self):
        text = (Path(__file__).parents[2] / ".github" / "workflows" / "nfv-pr-review.md").read_text(encoding="utf-8")
        for name in ("NFV_SYNTAX_ROUNDS", "NFV_PROOF_ROUNDS", "NFV_PROOF_ROUNDS_VERIF",
                     "NFV_NUM_REFUT", "NFV_VERIFIER_TIMEOUT", "NFV_PROPERTY_SECONDS",
                     "NFV_MODEL_TIMEOUT", "NFV_REVIEW_BUDGETS"):
            self.assertIn(f"{name}: ${{{{ vars.{name} }}}}", text)
            self.assertIn(f'echo "{name}=${name}"', text)

    def test_central_budget_json_overrides_legacy_variables_and_rejects_bad_settings(self):
        from nfv_workflow.general import Limits
        limits = audit_limits({"NFV_REVIEW_BUDGETS": json.dumps({
            "proof_rounds": 11, "proof_rounds_verif": 7, "num_refut": 3, "model_timeout": 300}),
            "NFV_PROOF_ROUNDS": "2"})
        self.assertEqual((limits.proof_rounds, limits.proof_rounds_verif, limits.num_refut,
                          limits.model_timeout), (11, 7, 3, 300))
        self.assertEqual(audit_limits({"NFV_REVIEW_BUDGETS": "{}"}), Limits())
        for value in ("invalid", "[]", "null", '{"backend":"lean"}', '{"proof_rounds":true}',
                      '{"proof_rounds":2.5}', '{"proof_rounds":31}', '{"num_refut":0}',
                      '{"verifier_timeout":0}', '{"minimize_assumptions":false}'):
            with self.subTest(value=value), self.assertRaises(Abstain):
                audit_limits({"NFV_REVIEW_BUDGETS": value})

    def test_workflow_exports_independent_default_on_followup_flags(self):
        text = (Path(__file__).parents[2] / ".github" / "workflows" / "nfv-pr-review.md").read_text(encoding="utf-8")
        for name in ("NFV_SIMPLIFY_REFUTATIONS", "NFV_CHECK_FIXES"):
            self.assertIn(f"{name}: ${{{{ vars.{name} || 'true' }}}}", text)
            self.assertIn(f'echo "{name}=${name}"', text)
        self.assertIn("Accepted refutations from either backend", text)
        self.assertIn("with no backend-specific flags", text)


@unittest.skipUnless(shutil.which("dafny"), "Dafny integration requires installed Dafny")
class RealDafnyTests(ScratchTest):
    def test_source_bound_cross_file_leaf_invocation(self):
        data, obj = cross_file_fixture()
        report = check(data, [obj], self.directory)
        self.assertEqual(len(report["findings"]), 1, report)
        binding = report["findings"][0]["source_binding"]
        self.assertEqual(binding["result"], 1)
        contract = binding["source_derived_callee_contracts"][0]
        self.assertEqual(contract["declaration"], "src/helper.h")
        self.assertEqual(contract["definition"], "src/helper.cpp")
        self.assertEqual(contract["origin"], "source-derived-definition")

    def test_source_matched_same_file_callee(self):
        obj = candidate()
        obj["lines"] = [5]
        obj["model"]["body"] = {"call": ["helper", "x"]}
        obj["model"]["environment"] = [{
            "name": "helper", "parameters": [{"name": "x", "type": "int"}],
            "result_type": "int", "body": {"+": ["x", 1]},
            "source": {"path": "src/f.cpp", "lines": [1, 2, 3]},
            "description": "The preceding helper increments its scalar input."}]
        data = bundle()
        data["changed"]["src/f.cpp"] = [5]
        data["sources"]["src/f.cpp"]["text"] = (
            "int helper(int x) {\n  return x+1;\n}\n"
            "int f(int x) {\n  return helper(x);\n}\n")
        report = check(data, [obj], self.directory)
        self.assertEqual(len(report["findings"]), 1, report)
        self.assertEqual(report["findings"][0]["source_binding"]["result"], 1)

    def test_real_negative_check_and_minimization(self):
        obj = candidate()
        obj["model"]["assumptions"] = [
            {"description": "nonnegative x", "expression": {">=": ["x", 0]}}]
        report = check(bundle(), [obj], self.directory)
        self.assertEqual(len(report["findings"]), 1, report)
        self.assertEqual(report["findings"][0]["retained_assumptions"], [])

    def test_true_original_property_is_not_a_refutation(self):
        obj = candidate()
        obj["model"]["body"] = "x"
        report = check(bundle(), [obj], self.directory)
        self.assertFalse(report["findings"], report)
        self.assertEqual(report["abstentions"][0]["reason"], "failed")

    def test_contradictory_domain_cannot_refute_vacuously(self):
        obj = candidate()
        obj["model"]["preconditions"] = [
            {"description": "impossible input", "expression": {"<": ["x", 0]}}]
        self.assertFalse(check(bundle(), [obj], self.directory)["findings"])

    def test_division_by_zero_is_abstention(self):
        obj = candidate()
        obj["model"]["body"] = {"/": ["x", 0]}
        self.assertFalse(check(bundle(), [obj], self.directory)["findings"])

    def test_necessary_domain_assumption_is_retained(self):
        obj = candidate()
        obj["model"] = {
            "parameters": [{"name": "x", "type": "int"}, {"name": "y", "type": "int"}],
            "result_type": "int", "body": {"/": ["x", "y"]},
            "property": {"==": ["result", 0]}, "witness": {"x": 1, "y": 1},
            "assumptions": [{"description": "divisor is positive",
                             "expression": {">": ["y", 0]}}],
            "preconditions": [], "environment": []}
        data = bundle()
        data["sources"]["src/f.cpp"]["text"] = "int f(int x, int y) {\n  return x / y;\n}\n"
        report = check(data, [obj], self.directory)
        self.assertEqual(len(report["findings"]), 1, report)
        self.assertEqual(report["findings"][0]["retained_assumptions"], [0])


if __name__ == "__main__":
    unittest.main()
