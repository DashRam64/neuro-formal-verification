# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import asyncio
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from nfv.shared.config import LEAN_PATH
from nfv_workflow import cli, lean_review
from nfv_workflow.general import LANGUAGE_GUIDES, Limits, run, validate_finding, validate_verification
from nfv_workflow.github import Abstain
from nfv_workflow.outcomes import EXHAUSTED, INVALID, REFUTED, VERIFIED
from nfv_workflow.presentation import refresh, validate_artifact
from nfv_workflow.publish import render
from test_general import SOURCES, fixture as source_fixture


def fixture(holds=False):
    source = "def f(x):\n    return x + 1\n"
    claim = {"path": "f.py", "lines": [2], "signal_id": "comment:1",
             "quote": "The result equals x.", "property": "The result equals x.", "language": "python"}
    bundle = {
        "identity": {"repository": "local/synthetic", "number": 1, "head_sha": "a" * 40,
                     "source_sha": "a" * 40, "base_sha": "b" * 40,
                     "merged": False, "source_kind": "pull-request-head"},
        "sources": {"f.py": {"text": source}},
        "changed": {"f.py": [2]}, "signals": [{"id": "comment:1", "text": claim["quote"]}],
    }
    draft = {
        "entry_point": "ReviewEntry", "parameters": [{"name": "x", "type": "Int"}],
        "result_type": "Int",
        "model": "-- synth: bundled library\nimport Std\n"
                 "-- src: f.py:1 | def f(x):\ndef ReviewEntry (x : Int) : Int :=\n"
                 "-- src: f.py:2 | return x + 1\n  x + 1\n",
        "original_ensures": ["result = x + 1" if holds else "result = x"],
        "source_span": [1, 2], "assumptions": [], "environment": [], "required_context": ["f.py"],
        "correspondence": "Source correspondence is not established; integer inputs are modeled.",
        "explanation": "The function adds one.", "source_notes": [],
    }
    witness = {"witness": {"x": 0}, "explanation": "For x = 0, f adds one."}
    presentation = {
        "inputs": {"x": {"kind": "expression", "expression": "x", "anchors": [
            {"path": "f.py", "line": 1, "excerpt": "def f(x):"}]}},
        "failure": {"expression": "x + 1", "anchors": [
            {"path": "f.py", "line": 2, "excerpt": "    return x + 1"}]},
        "explanation": "If x is zero, x + 1 returns one instead of zero.",
    }
    return bundle, claim, draft, witness, presentation


class Chat:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []

    async def ask(self, system, prompt, timeout):
        self.prompts.append(json.loads(prompt))
        value = self.responses.pop(0)
        if callable(value):
            value = value(self.prompts[-1])
        return SimpleNamespace(text=value if isinstance(value, str) else json.dumps(value),
                               model="offline-fixture")


def result(outcome="verified", mode="unbounded"):
    return {"outcome": outcome, "exit_code": 0 if outcome == "verified" else 1,
            "mode": mode, "axioms": [], "stdout": "", "stderr": ""}


class FakeLean:
    def __init__(self, *, positive=False, domain=True, witness=True, tool_error=False):
        self.positive, self.domain, self.witness = positive, domain, witness
        self.tool_error = tool_error
        self.operations = []

    def resolve(self, source, directory):
        self.operations.append(("typecheck", source))
        return result("tool_error" if self.tool_error else "verified", "typecheck")

    def prove(self, source, directory, proposition):
        self.operations.append((proposition, source))
        passed = (self.positive if proposition == "nfv_goal" else
                  self.domain if proposition.startswith("∃") else
                  self.witness if "¬ nfv_property" in proposition else True)
        return result("verified" if passed else "failed")


class LeanReviewTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).parent / ".general-scratch" / uuid.uuid4().hex
        self.directory.mkdir(parents=True)
        self.bundle, self.claim, self.draft, self.witness, self.presentation = fixture()

    def tearDown(self):
        shutil.rmtree(self.directory)

    def execute(self, responses, verifier=None, rounds=0, limits=None):
        return asyncio.run(run(self.bundle, [self.claim], self.directory, Chat(responses),
                               limits or Limits(syntax_rounds=0, proof_rounds=rounds,
                                                proof_rounds_verif=0, num_refut=1),
                               verifier or FakeLean(), backend="lean"))

    def test_all_supported_source_languages_share_the_native_lean_review_path(self):
        self.assertEqual(set(SOURCES), set(LANGUAGE_GUIDES))
        for language in SOURCES:
            with self.subTest(language=language):
                bundle, claim, original = source_fixture(language)
                path = claim["path"]
                lines = bundle["sources"][path]["text"].splitlines()
                first, last = original["source_span"]
                tags = [f"-- src: {path}:{number} | {lines[number - 1].strip()}"
                        for number in range(first, last + 1)]
                draft = {**original, "entry_point": "ReviewEntry",
                         "parameters": [{"name": "n", "type": "Int"}], "result_type": "Int",
                         "model": "-- synth: bundled library\nimport Std\n" + tags[0]
                                  + "\ndef ReviewEntry (n : Int) : Int :=\n"
                                  + "\n".join(tags[1:]) + "\n  n + 1\n",
                         "assumptions": [{"clause": "n >= 0", "description": "Modeled nonnegative count",
                                          "origin": "inferred", "optional": False}],
                         "source_notes": []}
                draft.pop("witness")
                chat = Chat([draft, {"witness": {"n": 0}, "explanation": "The result includes one extra increment."}])
                report = asyncio.run(run(
                    bundle, [claim], self.directory, chat,
                    Limits(syntax_rounds=0, proof_rounds_verif=0, proof_rounds=0, num_refut=1),
                    FakeLean(), backend="lean"))
                self.assertEqual(report["properties"][0]["status"], REFUTED, report["failures"])
                self.assertEqual(chat.prompts[0]["source_context"]["language_semantics"],
                                 LANGUAGE_GUIDES[language])
                self.assertEqual(report["findings"][0]["candidate"]["language"], language)
                validate_finding(report["findings"][0], bundle)

    def test_verification_and_refutation_budgets_are_independent_and_split_remainder_first(self):
        verifier = FakeLean(witness=False)
        responses = [self.draft] + [{"tactics": "omega"}] * 5
        for value, repairs in enumerate((3, 2, 2, 2, 2)):
            responses.append({**self.witness, "witness": {"x": value}})
            responses.extend([{"tactics": "omega"}] * repairs)
        report = self.execute(responses, verifier,
                              limits=Limits(proof_rounds_verif=5, proof_rounds=11, num_refut=5))
        self.assertFalse(report["errors"], report)
        self.assertFalse(report["findings"], report)
        self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
        self.assertEqual(sum(goal == "nfv_goal" for goal, _ in verifier.operations), 6)
        records = json.loads(next(self.directory.glob("*/refutation-search.json")).read_text())
        self.assertEqual([record["repair_budget"] for record in records], [3, 2, 2, 2, 2])
        self.assertEqual([len(record["checks"]) for record in records], [4, 3, 3, 3, 3])
        transcript = json.loads(next(self.directory.glob("*/model-transcript.json")).read_text())
        self.assertEqual(sum(row["stage"] == "verification-repair" for row in transcript), 5)
        self.assertEqual(sum(row["stage"] == "proof-repair" for row in transcript), 11)

    def test_positive_repairs_share_only_the_verification_budget_with_the_domain_check(self):
        class RepairPositive(FakeLean):
            def prove(self, source, directory, proposition):
                super().prove(source, directory, proposition)
                marker = "positive" if proposition == "nfv_goal" else "domain"
                return result("verified" if f"have {marker}" in source else "failed")
        verifier = RepairPositive()
        report = self.execute([self.draft, {"tactics": "have positive : True := by trivial\nomega"},
                               {"tactics": "have domain : True := by trivial\nomega"}], verifier,
                              limits=Limits(proof_rounds_verif=2))
        self.assertEqual(report["properties"][0]["status"], VERIFIED, report["failures"])
        proof = report["verified"][0]
        self.assertEqual(proof["counters"]["verification_repairs"], 2)
        self.assertEqual(proof["counters"]["proof_repairs"], 0)
        self.assertEqual(proof["counters"]["witness_attempts"], 0)
        validate_verification(proof, self.bundle)
        self.assertEqual(sum(goal == "nfv_goal" for goal, _ in verifier.operations), 2)

    def test_unproved_verification_proceeds_to_checked_refutation_without_spending_remaining_repairs(self):
        verifier = FakeLean()
        chat = Chat([self.draft, {"unproved": "The whole goal appears false."}, self.witness])
        report = asyncio.run(run(self.bundle, [self.claim], self.directory, chat,
                                 Limits(proof_rounds_verif=5, proof_rounds=0, num_refut=1),
                                 verifier, backend="lean"))
        self.assertEqual(report["properties"][0]["status"], REFUTED, report["failures"])
        finding = report["findings"][0]
        self.assertEqual(finding["counters"]["verification_repairs"], 1)
        self.assertEqual(len(chat.prompts), 3)
        self.assertEqual(sum(goal == "nfv_goal" for goal, _ in verifier.operations), 1)
        self.assertTrue(list(self.directory.glob("*/verification/unproved.json")))
        validate_finding(finding, self.bundle)

    def test_unproved_input_domain_never_accepts_a_verified_goal(self):
        report = self.execute([self.draft, {"unproved": "No feasible input was established."}],
                              FakeLean(positive=True, domain=False),
                              limits=Limits(proof_rounds_verif=5))
        self.assertEqual(report["properties"][0]["status"], INVALID)
        self.assertIn("No feasible input", report["failures"][0]["diagnostic"])
        self.assertFalse(report["verified"])
        self.assertFalse(report["findings"])

    def test_malformed_proof_json_uses_existing_repairs_without_rechecking_unchanged_tactics(self):
        class RepairPositive(FakeLean):
            def prove(self, source, directory, proposition):
                checked = super().prove(source, directory, proposition)
                if proposition == "nfv_goal":
                    return result("verified" if "have positive" in source else "failed")
                return checked

        verifier = RepairPositive()
        malformed = 'The proof attempt is inconclusive.\n```json\n{"tactics":"omega"}\n```'
        chat = Chat([self.draft, malformed, {"tactics": "have positive : True := by trivial\nomega"}])
        report = asyncio.run(run(self.bundle, [self.claim], self.directory, chat,
                                 Limits(proof_rounds_verif=2), verifier, backend="lean"))
        self.assertEqual(report["properties"][0]["status"], VERIFIED, report["failures"])
        evidence = report["verified"][0]
        self.assertEqual(evidence["counters"]["verification_repairs"], 2)
        self.assertEqual(sum(goal == "nfv_goal" for goal, _ in verifier.operations), 2)
        self.assertEqual(chat.prompts[-1]["diagnostics"]["previous_response"], malformed)
        self.assertEqual(len(list(self.directory.glob("*/drafts/*.json"))), 1)
        self.assertEqual(len(list(self.directory.glob("*/response-errors/*.json"))), 1)
        validate_verification(evidence, self.bundle)

    def test_malformed_refutation_proof_json_cannot_exceed_its_repair_budget(self):
        verifier = FakeLean(witness=False)
        chat = Chat([self.draft, self.witness, "Not JSON", "Still not JSON"])
        report = asyncio.run(run(
            self.bundle, [self.claim], self.directory, chat,
            Limits(proof_rounds_verif=0, proof_rounds=2, num_refut=1), verifier, backend="lean"))
        self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
        self.assertEqual(len(chat.prompts), 4)
        self.assertEqual(sum("¬ nfv_property" in goal for goal, _ in verifier.operations), 1)
        self.assertEqual(len(list(self.directory.glob("*/response-errors/*.json"))), 2)
        self.assertEqual(len(list(self.directory.glob("*/drafts/*.json"))), 1)
        self.assertFalse(report["findings"])

    def test_unproved_witness_moves_to_a_fresh_candidate_without_accepting_the_decline(self):
        class LaterWitness(FakeLean):
            def prove(self, source, directory, proposition):
                checked = super().prove(source, directory, proposition)
                if "¬ nfv_property" in proposition and "(0 : Int)" in proposition:
                    return result("failed")
                return checked

        report = self.execute([
            self.draft, self.witness, {"unproved": "This candidate cannot be proved."},
            {**self.witness, "witness": {"x": 1}}],
            LaterWitness(), limits=Limits(proof_rounds_verif=0, proof_rounds=2, num_refut=2))
        self.assertEqual(report["properties"][0]["status"], REFUTED, report["failures"])
        finding = report["findings"][0]
        self.assertEqual(finding["counters"]["proof_repairs"], 1)
        self.assertEqual(finding["counters"]["witness_attempts"], 2)
        self.assertEqual(finding["translation"]["witness"], {"x": 1})
        self.assertEqual(len(finding["refutation_log"][0]["checks"]), 1)
        validate_finding(finding, self.bundle)

    def test_malformed_witness_json_consumes_a_slot_without_accepting_or_retranslating(self):
        for last, status in ((self.witness, REFUTED), ("Not JSON either", INVALID)):
            with self.subTest(status=status):
                chat = Chat([self.draft, "Not JSON", last])
                report = asyncio.run(run(
                    self.bundle, [self.claim], self.directory, chat,
                    Limits(proof_rounds_verif=0, proof_rounds=0, num_refut=2),
                    FakeLean(), backend="lean"))
                self.assertEqual(report["properties"][0]["status"], status, report["failures"])
                self.assertEqual(len(chat.prompts), 3)
                records = json.loads(next(self.directory.glob("*/refutation-search.json")).read_text())
                self.assertIsNone(records[0]["witness"])
                self.assertIn("Malformed Lean witness JSON", records[0]["diagnostic"])
                self.assertFalse(records[0]["checks"])
                self.assertEqual(len(list(self.directory.glob("*/drafts/*.json"))), 1)
                if status == REFUTED:
                    self.assertEqual(report["findings"][0]["counters"]["witness_attempts"], 2)
                    validate_finding(report["findings"][0], self.bundle)

    def test_witness_and_whole_property_proofs_share_the_candidate_repair_budget(self):
        class NegativeFailure(FakeLean):
            def prove(self, source, directory, proposition):
                super().prove(source, directory, proposition)
                if proposition == "Not nfv_goal":
                    return result("failed")
                if "¬ nfv_property" in proposition:
                    count = sum("¬ nfv_property" in goal for goal, _ in self.operations)
                    return result("verified" if count > 1 else "failed")
                return result("failed")
        verifier = NegativeFailure()
        report = self.execute([self.draft, self.witness, {"tactics": "omega"}, {"tactics": "omega"}],
                              verifier, rounds=2)
        self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
        self.assertEqual(sum("¬ nfv_property" in goal for goal, _ in verifier.operations), 2)
        self.assertEqual(sum(goal == "Not nfv_goal" for goal, _ in verifier.operations), 2)

    def test_later_witness_starts_fresh_and_duplicate_or_malformed_witnesses_consume_slots(self):
        class LaterWitness(FakeLean):
            def prove(self, source, directory, proposition):
                checked = super().prove(source, directory, proposition)
                if "¬ nfv_property" in proposition and "(0 : Int)" in proposition:
                    return result("failed")
                return checked
        verifier = LaterWitness()
        report = self.execute([
            self.draft, self.witness, {"tactics": "have prior : True := by trivial\nomega"},
            self.witness, {**self.witness, "witness": {"x": []}},
            {**self.witness, "witness": {"x": 1}}],
            verifier, limits=Limits(proof_rounds_verif=0, proof_rounds=1, num_refut=4))
        self.assertEqual(report["properties"][0]["status"], REFUTED, report["failures"])
        finding = report["findings"][0]
        self.assertEqual(finding["counters"]["witness_attempts"], 4)
        self.assertEqual(finding["counters"]["proof_repairs"], 1)
        self.assertEqual(finding["translation"]["witness"], {"x": 1})
        records = finding["refutation_log"]
        self.assertEqual([len(record["checks"]) for record in records], [2, 0, 0, 2])
        self.assertIn("Repeated witness", records[1]["diagnostic"])
        self.assertNotIn("have prior", records[3]["checks"][0]["source"])
        validate_finding(finding, self.bundle)

    def test_selects_backend_explicitly_without_environment_leaking_into_core_or_benchmarks(self):
        with patch.dict(os.environ, {"NFV_BACKEND": "lean"}):
            self.assertEqual(cli.review_backend(), "lean")
            self.assertEqual(cli.review_backend("dafny"), "dafny")
            with patch("nfv_workflow.general.run_property", new_callable=AsyncMock) as dafny:
                dafny.side_effect = Abstain("default remained Dafny")
                report = asyncio.run(run(self.bundle, [self.claim], self.directory, None))
            self.assertEqual(report["backend"], "dafny")
            self.assertIn("default remained Dafny", report["failures"][0]["diagnostic"])
        for selected in ("Lean", "cbmc", "lean; command"):
            with self.subTest(selected=selected), self.assertRaises(Abstain):
                cli.review_backend(selected)

    def test_missing_tool_blocks_billable_translation_and_never_falls_back(self):
        with patch("nfv.shared.config.LEAN_PATH", None), patch("nfv_workflow.cli.inference_chat") as chat:
            with self.assertRaisesRegex(Abstain, "Install Lean"):
                asyncio.run(cli.run_general(self.bundle, [self.claim], self.directory, "fake", Limits(),
                                            backend="lean"))
            chat.assert_not_called()
        with patch("nfv.shared.config.LEAN_PATH", "configured-lean"), patch(
                "nfv_workflow.cli.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout="Lean (version 4.20.0, example)")):
            with self.assertRaisesRegex(Abstain, "require Lean 4.19.0"):
                cli.require_backend("lean")

    def test_lean_worker_has_no_credentials_or_provider_configuration(self):
        def invoke(command, **kwargs):
            self.assertNotIn("GH_TOKEN", kwargs["env"])
            self.assertNotIn("COPILOT_CONNECTION_TOKEN", kwargs["env"])
            self.assertNotIn("COPILOT_PROVIDER_API_KEY", kwargs["env"])
            self.assertEqual(kwargs["env"]["NFV_LEAN_PATH"], "trusted-lean")
            self.assertEqual(command[-2], "lean-resolve")
            return subprocess.CompletedProcess(command, 1, "", "intentional offline failure")
        with patch.dict(os.environ, {"GH_TOKEN": "fixture", "COPILOT_CONNECTION_TOKEN": "fixture",
                                     "COPILOT_PROVIDER_API_KEY": "fixture", "NFV_LEAN_PATH": "trusted-lean"}), \
                patch("nfv_workflow.check.subprocess.run", side_effect=invoke):
            self.assertEqual(lean_review.Lean(30).resolve("", self.directory)["outcome"], "tool_error")

    def test_static_lean_evidence_helpers_do_not_import_inference_sdk(self):
        script = """
import sys
class NoInferenceSDK:
    def find_spec(self, name, *args):
        if name.startswith("copilot") or name == "nfv.shared.copilot_client":
            raise ImportError("Inference is forbidden in static evidence handling")
sys.meta_path.insert(0, NoInferenceSDK())
from nfv_workflow.lean_review import proof_source
from nfv_workflow.publish import formal_block
assert "theorem nfv_proof" in proof_source("def entry : Int := 0", "trivial", "True")
assert formal_block("lean", "proof").startswith("```lean")
"""
        checked = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_verify_first_and_checks_nonempty_domain_without_asking_for_a_witness(self):
        verifier = FakeLean(positive=True)
        report = self.execute([self.draft], verifier)
        self.assertTrue(report["completed"])
        self.assertFalse(report["limits"]["minimize_assumptions"])
        self.assertEqual(report["properties"][0]["status"], VERIFIED)
        self.assertEqual([op[0] for op in verifier.operations], ["typecheck", "nfv_goal", "∃ (x : Int), nfv_domain x"])
        evidence = report["verified"][0]
        validate_verification(evidence, self.bundle)
        with self.assertRaisesRegex(Abstain, "refutation evidence kind"):
            validate_finding(evidence, self.bundle)
        self.assertTrue(evidence["checks"]["input_domain"]["source"].startswith(
            evidence["translation"]["model"].rstrip()))
        body = render(report, self.bundle, "https://github.com/local/synthetic/actions/runs/1")
        self.assertIn("Backend: Lean", body)
        self.assertIn("```lean", body)
        self.assertNotIn("verified Dafny", body)

    def test_whole_conjunction_refuted_with_frozen_model_and_exact_witness_check(self):
        self.draft["original_ensures"] = ["result >= x", "result = x"]
        verifier = FakeLean()
        report = self.execute([self.draft, self.witness], verifier)
        self.assertEqual(report["properties"][0]["status"], REFUTED)
        self.assertEqual(len(report["properties"]), 1)
        evidence = report["findings"][0]
        validate_finding(evidence, self.bundle)
        with self.assertRaisesRegex(Abstain, "verification evidence kind"):
            validate_verification(evidence, self.bundle)
        frozen = evidence["translation"]["model"].rstrip()
        self.assertIn("(result >= x) ∧ (result = x)", frozen)
        for operation, source in verifier.operations[1:]:
            self.assertTrue(source.startswith(frozen + "\n\n"))
        self.assertEqual(verifier.operations[3][0], "Not nfv_goal")
        self.assertIn("nfv_domain (0 : Int) ∧ ¬ nfv_property", verifier.operations[2][0])
        body = render(report, self.bundle, "https://github.com/local/synthetic/actions/runs/1")
        self.assertIn("Frozen Lean and proof", body)
        self.assertIn("f.py", body)
        self.assertNotIn("Minimized Dafny", body)

    def test_proof_repair_accepts_tactics_not_a_replacement_model_or_metadata(self):
        report = self.execute([self.draft, self.witness, {"model": "def changed := True"}],
                              FakeLean(witness=False), rounds=1)
        self.assertEqual(report["properties"][0]["status"], INVALID)
        self.assertIn("replace frozen", report["failures"][0]["diagnostic"])
        class RepairWitness(FakeLean):
            def prove(self, source, directory, proposition):
                if "¬ nfv_property" in proposition:
                    return result("failed")
                return super().prove(source, directory, proposition)
        report = self.execute([self.draft, self.witness, {"tactics": "sorry"}], RepairWitness(), rounds=1)
        self.assertEqual(report["properties"][0]["status"], INVALID)
        self.assertFalse(report["findings"])

    def test_unproved_response_cannot_smuggle_metadata_or_an_empty_diagnostic(self):
        for response in ({"unproved": ""}, {"unproved": False},
                         {"unproved": "No proof", "model": "def changed := True"},
                         {"unproved": "No proof", "tactics": "omega"}):
            with self.subTest(response=response):
                report = self.execute([self.draft, response], limits=Limits(proof_rounds_verif=1))
                self.assertEqual(report["properties"][0]["status"], INVALID)
                self.assertFalse(report["findings"])
                self.assertFalse(report["verified"])

    def test_infeasible_domain_and_inconsistent_displayed_witness_never_accept(self):
        for verifier, responses, diagnostic, status in (
            (FakeLean(positive=True, domain=False), [self.draft], "No feasible input", INVALID),
            (FakeLean(witness=False), [self.draft, self.witness], "refutation did not succeed", EXHAUSTED)):
            with self.subTest(diagnostic=diagnostic):
                report = self.execute(responses, verifier)
                self.assertFalse(report["findings"])
                self.assertFalse(report["verified"])
                self.assertEqual(report["properties"][0]["status"], status)
                self.assertIn(diagnostic, report["failures"][0]["diagnostic"])

    def test_unsupported_semantics_is_a_property_failure_and_tool_failure_is_operational(self):
        report = self.execute([{"failure": INVALID, "diagnostic": "Dynamic numeric domain is unsupported"}])
        self.assertTrue(report["completed"])
        self.assertEqual(report["properties"][0]["status"], INVALID)
        report = self.execute([self.draft], FakeLean(tool_error=True))
        self.assertTrue(report["completed"])
        self.assertEqual(report["properties"], [])
        self.assertEqual(report["infrastructure_failures"][0]["kind"], "verifier")
        self.assertTrue(report["errors"])

    def test_translation_refusals_and_invalid_drafts_share_the_syntax_repair_budget(self):
        refusal = {"failure": INVALID, "diagnostic": "Reconsider the documented integer domain"}
        invalid = {**self.draft, "result_type": "Unsupported"}
        initial_refusal = {**refusal, "diagnostic": "No supported representation was identified"}
        for initial in (initial_refusal, invalid):
            with self.subTest(initial=initial):
                chat = Chat([initial, refusal, self.draft, self.witness])
                verifier = FakeLean()
                report = asyncio.run(run(
                    self.bundle, [self.claim], self.directory, chat,
                    Limits(syntax_rounds=2, proof_rounds_verif=0, proof_rounds=0, num_refut=1),
                    verifier, backend="lean"))
                self.assertEqual(report["properties"][0]["status"], REFUTED, report["failures"])
                finding = report["findings"][0]
                self.assertEqual(finding["counters"]["syntax_repairs"], 2)
                self.assertEqual(finding["translation"]["original_ensures"], self.draft["original_ensures"])
                self.assertEqual(finding["counters"]["proof_repairs"], 0)
                self.assertIn("Reconsider the documented integer domain",
                              json.dumps(chat.prompts[2]))
                self.assertEqual(sum(stage == "typecheck" for stage, _ in verifier.operations), 1)
                validate_finding(finding, self.bundle)

    def test_persistent_translation_refusals_stop_after_six_repairs_without_proof_checks(self):
        refusal = {"failure": INVALID, "diagnostic": "Specific unsupported semantics"}
        chat = Chat([{**refusal, "diagnostic": f"Unsupported detail {index}"} for index in range(7)])
        verifier = FakeLean()
        report = asyncio.run(run(self.bundle, [self.claim], self.directory, chat,
                                 Limits(syntax_rounds=6), verifier, backend="lean"))
        self.assertTrue(report["completed"])
        self.assertFalse(report["errors"])
        self.assertFalse(report["findings"])
        self.assertFalse(report["verified"])
        self.assertEqual(report["properties"][0]["status"], INVALID)
        self.assertIn("Unsupported detail 6", report["failures"][0]["diagnostic"])
        self.assertEqual(len(chat.prompts), 7)
        self.assertFalse(verifier.operations)
        self.assertEqual(len(list(self.directory.glob("*/drafts/*.json"))), 7)

    def test_malformed_translation_json_shares_the_draft_budget_and_preserves_its_diagnostic(self):
        malformed = "Here is the draft:\n" + json.dumps(self.draft)
        chat = Chat([malformed, self.draft, self.witness])
        report = asyncio.run(run(
            self.bundle, [self.claim], self.directory, chat,
            Limits(syntax_rounds=1, proof_rounds_verif=0, proof_rounds=0, num_refut=1),
            FakeLean(), backend="lean"))
        self.assertEqual(report["properties"][0]["status"], REFUTED, report["failures"])
        self.assertEqual(report["findings"][0]["counters"]["syntax_repairs"], 1)
        self.assertIn("single JSON object", json.dumps(chat.prompts[1]["typecheck"]))
        self.assertEqual(len(list(self.directory.glob("*/drafts/*.json"))), 2)
        error = json.loads(next(self.directory.glob("*/response-errors/*.json")).read_text())
        self.assertEqual(error["stage"], "translation")
        validate_finding(report["findings"][0], self.bundle)

    def test_identical_refusal_stops_without_spending_the_remaining_draft_allowance(self):
        refusal = {"failure": INVALID, "diagnostic": "Specific unsupported semantics"}
        chat = Chat([refusal, refusal])
        verifier = FakeLean()
        report = asyncio.run(run(self.bundle, [self.claim], self.directory, chat,
                                 Limits(), verifier, backend="lean"))
        self.assertEqual(report["properties"][0]["status"], INVALID)
        self.assertIn("Repeated Lean translation refusal", report["failures"][0]["diagnostic"])
        self.assertEqual(len(chat.prompts), 2)
        self.assertFalse(verifier.operations)
        self.assertEqual(len(list(self.directory.glob("*/drafts/*.json"))), 2)

    def test_proof_stage_failures_do_not_restart_translation_repairs(self):
        refusal = {"failure": INVALID, "diagnostic": "No legal proof repair"}
        chat = Chat([self.draft, self.witness, refusal])
        report = asyncio.run(run(
            self.bundle, [self.claim], self.directory, chat,
            Limits(syntax_rounds=6, proof_rounds_verif=0, proof_rounds=1, num_refut=1),
            FakeLean(witness=False), backend="lean"))
        self.assertEqual(report["properties"][0]["status"], INVALID)
        self.assertFalse(report["errors"])
        self.assertEqual(len(chat.prompts), 3)
        self.assertEqual(len(list(self.directory.glob("*/drafts/*.json"))), 1)
        report = self.execute([{"failure": EXHAUSTED, "diagnostic": "No remaining model budget"}],
                              limits=Limits(syntax_rounds=6))
        self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
        self.assertFalse(report["errors"])

    def test_input_domain_timeout_remains_resources_exhausted(self):
        class Timeout(FakeLean):
            def prove(self, source, directory, proposition):
                return result("timeout") if proposition.startswith("∃") else super().prove(
                    source, directory, proposition)
        report = self.execute([self.draft], Timeout(positive=True))
        self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
        self.assertFalse(report["verified"])

    def test_wrong_witness_keys_types_and_expressions_are_model_validation_failures(self):
        for witness in ({}, {"x": True}, {"x": []}, {"x": "by decide"}, {"x": 2**129}, {"x": 0, "y": 1}):
            with self.subTest(witness=witness):
                report = self.execute([self.draft, {**self.witness, "witness": witness}])
                self.assertEqual(report["properties"][0]["status"], INVALID)
                self.assertFalse(report["findings"])

    def test_structured_values_keep_the_whole_model_and_checked_witness_frozen(self):
        for typ, value in (("String", 'hello"\nworld'), ("List String", ["a", ""]),
                           ("List (List Int)", [[1, -2], []]),
                           ("Prod String Bool", ["a", False]),
                           ("Option Int", None), ("Option (Option Int)", {"some": None}),
                           ("Sum (List Int) (Prod Int Int)", {"inr": [1, 2]})):
            with self.subTest(typ=typ, value=value):
                draft = {**self.draft, "parameters": [{"name": "x", "type": typ}], "result_type": typ,
                         "original_ensures": ["result ≠ x"],
                         "model": self.draft["model"].replace("(x : Int) : Int", f"(x : {typ}) : {typ}")
                                                    .replace("  x + 1", "  x")}
                report = self.execute([draft, {**self.witness, "witness": {"x": value}}])
                self.assertEqual(report["properties"][0]["status"], REFUTED, report["failures"])
                evidence = report["findings"][0]
                validate_finding(evidence, self.bundle)
                self.assertEqual(evidence["translation"]["witness"], {"x": value})
                changed = copy.deepcopy(evidence)
                changed["translation"]["witness"] = {"x": [] if typ == "String" else "wrong type"}
                with self.assertRaises(Abstain):
                    validate_finding(changed, self.bundle)

    def test_structured_type_and_witness_encodings_fail_closed(self):
        for typ in ("IO Int", "Int → Int", "List List Int", "Prod Int", "Int Bool",
                    "List (List Int", "String\n", "List (" * 10 + "Int" + ")" * 10):
            with self.subTest(typ=typ), self.assertRaises(Abstain):
                lean_review.value_type(typ)
        for typ, value in (("String", "\ud800"), ("String", "x" * 1001),
                           ("List Int", [True]), ("List Int", [0] * 101),
                           ("Prod Int Bool", [1]), ("Prod Int Bool", [1, 0]),
                           ("Option Int", {"some": 1, "none": True}),
                           ("Sum Int String", {"inl": 1, "inr": "a"}),
                           ("List (List Int)", [[0] * 100] * 100)):
            with self.subTest(typ=typ, value=repr(value)[:100]), self.assertRaises(Abstain):
                lean_review.literal(value, typ)

    @unittest.skipUnless(LEAN_PATH, "Lean 4.19.0 is not installed")
    def test_real_kernel_checks_structured_domain_and_witness_evidence(self):
        source = "def f(x):\n    return x\n"
        self.bundle["sources"]["f.py"]["text"] = source
        self.draft["model"] = self.draft["model"].replace("return x + 1", "return x").replace("  x + 1", "  x")
        for typ, value in (("String", 'hello"\nworld'), ("List String", ["a", ""]),
                           ("List (List Int)", [[1, -2], []]),
                           ("Prod String Bool", ["a", False]),
                           ("Option Int", None), ("Option Int", {"some": -1}),
                           ("Sum Int String", {"inl": 3}), ("Sum Int String", {"inr": "a"})):
            for holds in (True, False):
                with self.subTest(typ=typ, holds=holds):
                    draft = {**self.draft, "parameters": [{"name": "x", "type": typ}], "result_type": typ,
                             "original_ensures": ["result = x" if holds else "result ≠ x"],
                             "model": self.draft["model"].replace("(x : Int) : Int", f"(x : {typ}) : {typ}")}
                    report = self.execute([draft] if holds else [draft, {**self.witness, "witness": {"x": value}}],
                                          lean_review.Lean(30))
                    self.assertEqual(report["properties"][0]["status"], VERIFIED if holds else REFUTED,
                                     report["failures"])
                    evidence = (report["verified"] if holds else report["findings"])[0]
                    (validate_verification if holds else validate_finding)(evidence, self.bundle)

    def test_provenance_reserved_names_domain_and_whole_goal_are_replayed_before_publication(self):
        report = self.execute([self.draft, self.witness])
        evidence = report["findings"][0]
        for mutate in (
            lambda e: e["translation"].update(model=e["translation"]["model"].replace("x + 1", "x + 2", 1)),
            lambda e: e["translation"].update(original_ensures=["True"]),
            lambda e: e["translation"].update(witness={"x": 99}),
            lambda e: e["checks"].clear(),
            lambda e: e["proof"].update(tactics="trivial"),
            lambda e: e["result"].update(axioms=["sorryAx"]),
            lambda e: e["translation"].update(parameters=[{"name": "x", "type": "Nat"}]),
        ):
            changed = copy.deepcopy(evidence)
            mutate(changed)
            with self.subTest(changed=changed), self.assertRaises((Abstain, ValueError)):
                validate_finding(changed, self.bundle)

    def test_invalid_source_tags_helpers_and_shadowed_contracts_never_reach_verifier(self):
        for update in (
            {"model": self.draft["model"].replace("return x + 1", "return 100")},
            {"model": self.draft["model"] + "-- synth: fake contract\ndef nfv_domain : Prop := True\n"},
            {"model": self.draft["model"].replace("  x + 1", "  sorry")},
            {"model": self.draft["model"].replace("import Std", "import Mathlib")},
            {"model": self.draft["model"].replace("  x + 1", "  x + 1\n-- src: f.py:1 | def f(x):\ndef helper : Int := 0")},
            {"assumptions": [{"clause": "False", "description": "Empty domain",
                              "origin": "inferred", "optional": True}]},
        ):
            with self.subTest(update=update):
                draft = {**self.draft, **update}
                verifier = FakeLean()
                report = self.execute([draft], verifier)
                self.assertEqual(report["properties"][0]["status"], INVALID)
                self.assertEqual(verifier.operations, [])

    def test_presentation_refresh_is_native_and_never_reruns_any_proof(self):
        report = self.execute([self.draft, self.witness])
        with patch.object(lean_review.Lean, "prove", side_effect=AssertionError("proof rerun")):
            artifact = asyncio.run(refresh(report, self.bundle, Chat([self.presentation])))
            validate_artifact(artifact, report, self.bundle)
            body = render(report, self.bundle, "https://github.com/local/synthetic/actions/runs/1",
                          presentation=artifact)
        self.assertIn("If x is zero", body)
        tampered = copy.deepcopy(report)
        tampered["backend"] = "dafny"
        with self.assertRaisesRegex(Abstain, "backend"):
            render(tampered, self.bundle, "https://github.com/local/synthetic/actions/runs/1")

    def test_cli_backend_is_wired_for_run_evaluate_and_audit(self):
        bundle_path, claims_path = self.directory / "bundle.json", self.directory / "claims.json"
        bundle_path.write_text(json.dumps(self.bundle), encoding="utf-8")
        claims_path.write_text(json.dumps([self.claim]), encoding="utf-8")
        for command in ("run", "evaluate"):
            args = ["--backend", "lean", "--model", "offline", "--out", str(self.directory)]
            args += (["--bundle", str(bundle_path), "--properties", str(claims_path)] if command == "run"
                     else ["--event", str(bundle_path), "--submission", str(claims_path)])
            with patch.object(cli, "run_general", new_callable=AsyncMock) as pipeline, \
                    patch.object(cli, "collect", return_value=self.bundle), \
                    patch.object(cli, "submission", return_value=[self.claim]), \
                    patch.dict(os.environ, {"NFV_REVIEW_BUDGETS": '{"proof_rounds":11,"num_refut":3}'}):
                pipeline.return_value = {"findings": [], "errors": []}
                self.assertEqual(cli.main([command, *args, "--num-refut", "2"]), 0)
                self.assertEqual(pipeline.call_args.kwargs["backend"], "lean")
                limits = pipeline.call_args.args[4]
                self.assertEqual((limits.proof_rounds, limits.num_refut), (11, 2))
        with patch.object(cli, "audit", return_value={"errors": []}) as audit:
            cli.main(["audit", "--backend", "lean", "--proposals", str(claims_path)])
            self.assertEqual(audit.call_args.kwargs["backend"], "lean")

    @unittest.skipUnless(LEAN_PATH, "Lean 4.19.0 is not installed")
    def test_real_kernel_verifies_refutes_and_rejects_vacuous_domain_and_false_witness(self):
        for holds in (True, False):
            with self.subTest(holds=holds):
                _, _, draft, witness, _ = fixture(holds=holds)
                if not holds:
                    draft["original_ensures"].insert(0, "result >= x")
                responses = [draft] if holds else [
                    draft, {"unproved": "The verification attempt is inconclusive."}, witness]
                report = self.execute(
                    responses, lean_review.Lean(30),
                    limits=Limits(syntax_rounds=0, proof_rounds_verif=1, proof_rounds=0, num_refut=1))
                self.assertEqual(report["properties"][0]["status"], VERIFIED if holds else REFUTED,
                                 report["failures"])
                evidence = (report["verified"] if holds else report["findings"])[0]
                self.assertIn("4.19.0", evidence["result"]["verifier_version"])
                self.assertTrue((self.directory / evidence["evidence"]).is_file())
        self.draft["assumptions"] = [{"clause": "False", "description": "Impossible input",
                                      "origin": "inferred", "optional": False}]
        report = self.execute([self.draft], lean_review.Lean(30))
        self.assertEqual(report["properties"][0]["status"], INVALID)
        self.assertFalse(report["verified"])
        self.draft["assumptions"][0]["clause"] = "x > 0"
        report = self.execute([self.draft, self.witness], lean_review.Lean(30))
        self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
        self.assertFalse(report["findings"])


if __name__ == "__main__":
    unittest.main()
