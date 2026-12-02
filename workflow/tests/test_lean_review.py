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
from nfv_workflow.general import Limits, run, validate_finding, validate_verification
from nfv_workflow.github import Abstain
from nfv_workflow.outcomes import EXHAUSTED, INVALID, REFUTED, VERIFIED
from nfv_workflow.presentation import refresh, validate_artifact
from nfv_workflow.publish import render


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
        return SimpleNamespace(text=json.dumps(value), model="offline-fixture")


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

    def execute(self, responses, verifier=None, rounds=0):
        return asyncio.run(run(self.bundle, [self.claim], self.directory, Chat(responses),
                               Limits(syntax_rounds=0, proof_rounds=rounds, proof_rounds_verif=0, num_refut=1),
                               verifier or FakeLean(), backend="lean"))

    def test_shared_defaults_allocate_separate_verification_and_witness_budgets(self):
        verifier = FakeLean(witness=False)
        responses = [self.draft] + [{"tactics": "simp [nfv_goal]"}] * 5
        for value in range(5):
            responses += [{**self.witness, "witness": {"x": value}},
                          {"tactics": "simp [nfv_property]"}, {"tactics": "simp [nfv_property]"}]
        report = asyncio.run(run(self.bundle, [self.claim], self.directory, Chat(responses),
                                 Limits(syntax_rounds=0), verifier, backend="lean"))
        self.assertFalse(report["errors"], report)
        self.assertFalse(report["findings"], report)
        self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
        self.assertEqual(sum(goal == "nfv_goal" for goal, _ in verifier.operations), 6)
        self.assertEqual(sum("¬ nfv_property" in goal for goal, _ in verifier.operations), 15)
        search = json.loads(next(self.directory.glob("*/refutation-search.json")).read_text())
        self.assertEqual([item["repair_budget"] for item in search], [2] * 5)

    def test_witness_slots_split_remainders_and_skip_duplicate_or_invalid_candidates(self):
        verifier = FakeLean(witness=False)
        responses = [self.draft, self.witness, {"tactics": "simp"}, {"tactics": "simp"},
                     self.witness, {**self.witness, "witness": {"x": "invalid"}}]
        report = asyncio.run(run(self.bundle, [self.claim], self.directory, Chat(responses),
                                 Limits(syntax_rounds=0, proof_rounds=4, proof_rounds_verif=0, num_refut=3),
                                 verifier, backend="lean"))
        self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
        self.assertFalse(report["errors"], report)
        search = json.loads(next(self.directory.glob("*/refutation-search.json")).read_text())
        self.assertEqual([item["repair_budget"] for item in search], [2, 1, 1])
        self.assertIn("Repeated witness", search[1]["diagnostic"])
        self.assertEqual(sum("¬ nfv_property" in goal for goal, _ in verifier.operations), 3)

    def test_later_witness_preserves_model_and_is_the_only_published_witness(self):
        class LaterWitness(FakeLean):
            def prove(self, source, directory, proposition):
                if "¬ nfv_property" in proposition and "(0 : Int)" in proposition:
                    self.operations.append((proposition, source))
                    return result("failed")
                return super().prove(source, directory, proposition)
        report = asyncio.run(run(
            self.bundle, [self.claim], self.directory,
            Chat([self.draft, self.witness, {**self.witness, "witness": {"x": 1}}]),
            Limits(syntax_rounds=0, proof_rounds=0, proof_rounds_verif=0, num_refut=2),
            LaterWitness(), backend="lean"))
        self.assertEqual(report["properties"][0]["status"], REFUTED)
        evidence = report["findings"][0]
        validate_finding(evidence, self.bundle)
        self.assertEqual(evidence["translation"]["witness"], {"x": 1})
        self.assertEqual(evidence["counters"]["witness_attempts"], 2)
        self.assertIn("/refutation-1/", evidence["evidence"])

    def test_input_domain_cannot_exceed_remaining_verification_budget(self):
        class RepairPositive(FakeLean):
            def prove(self, source, directory, proposition):
                if proposition == "nfv_goal" and "omega" in source:
                    self.operations.append((proposition, source))
                    return result("failed")
                return super().prove(source, directory, proposition)
        verifier = RepairPositive(positive=True, domain=False)
        report = asyncio.run(run(self.bundle, [self.claim], self.directory,
                                 Chat([self.draft, {"tactics": "simp [nfv_goal]"}]),
                                 Limits(syntax_rounds=0, proof_rounds_verif=1), verifier, backend="lean"))
        self.assertEqual(report["properties"][0]["status"], INVALID)
        self.assertEqual(sum(goal.startswith("∃") for goal, _ in verifier.operations), 1)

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
        self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
        self.assertFalse(report["findings"])

    def test_infeasible_domain_and_inconsistent_displayed_witness_never_accept(self):
        for verifier, responses, diagnostic, status in (
            (FakeLean(positive=True, domain=False), [self.draft], "No feasible input", INVALID),
            (FakeLean(witness=False), [self.draft, self.witness], "witness slots", EXHAUSTED)):
            with self.subTest(diagnostic=diagnostic):
                report = self.execute(responses, verifier)
                self.assertFalse(report["findings"])
                self.assertFalse(report["verified"])
                self.assertEqual(report["properties"][0]["status"], status)
                self.assertIn(diagnostic, report["failures"][0]["diagnostic"])

    def test_unsupported_semantics_is_a_property_failure_and_tool_failure_is_fatal(self):
        report = self.execute([{"failure": INVALID, "diagnostic": "Dynamic numeric domain is unsupported"}])
        self.assertTrue(report["completed"])
        self.assertEqual(report["properties"][0]["status"], INVALID)
        report = self.execute([self.draft], FakeLean(tool_error=True))
        self.assertFalse(report["completed"])
        self.assertTrue(report["errors"])

    def test_input_domain_timeout_remains_resources_exhausted(self):
        class Timeout(FakeLean):
            def prove(self, source, directory, proposition):
                return result("timeout") if proposition.startswith("∃") else super().prove(
                    source, directory, proposition)
        report = self.execute([self.draft], Timeout(positive=True))
        self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
        self.assertFalse(report["verified"])

    def test_invalid_witness_slots_exhaust_without_accepting_bad_inputs(self):
        for witness in ({}, {"x": True}, {"x": []}, {"x": "by decide"}, {"x": 2**129}, {"x": 0, "y": 1}):
            with self.subTest(witness=witness):
                report = self.execute([self.draft, {**self.witness, "witness": witness}])
                self.assertEqual(report["properties"][0]["status"], EXHAUSTED)
                self.assertFalse(report["findings"])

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
                report = self.execute([draft] if holds else [draft, witness], lean_review.Lean(30))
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
