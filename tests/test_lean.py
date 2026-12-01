# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from nfv.agent import lean_proof, translate
from nfv.backends import lean
from nfv.backends.dafny import Outcome
from nfv.backends.registry import get
from nfv.shared.config import LEAN_PATH
from nfv.shared.copilot_client import LLMResponse


SOURCE = "def f(n):\n    return n\n"
MODEL = """-- synth: bundled standard library
import Std
-- src: source.py:1 | def f(n):
def f (n : Int) : Int :=
-- src: source.py:2 | return n
  n
-- synth: complete property
def nfv_goal : Prop := forall n : Int, f n = n
"""
BAD = MODEL.replace("f n = n", "f n > n")


def message(data, severity="information"):
    return json.dumps({"severity": severity, "data": data}) + "\n"


def checked(outcome=Outcome.VERIFICATION_FAILED):
    return lean.LeanResult(outcome, 1, "", "", 0.01, "unbounded",
                           ["unsolved goals"] if outcome is not Outcome.VERIFIED else [])


class LeanBackendTests(unittest.TestCase):
    def test_translation_uses_lean_and_preserves_source(self):
        backend = get("lean")
        self.assertEqual(translate.target_name(backend), "Lean 4")
        self.assertIn("def nfv_goal : Prop", translate.render_system(backend))
        from nfv.agent import provenance
        self.assertTrue(provenance.check(MODEL, SOURCE, comment="--").ok)
        self.assertTrue(backend.integrity_check(MODEL, "f").ok)
        with self.assertRaises(ValueError):
            backend.run(MODEL, mode="bounded")
        with self.assertRaises(ValueError):
            backend.run(MODEL, unroll=5)

    def test_model_and_proof_bypasses_are_rejected(self):
        for bypass in (
            "axiom magic : False", "def g : Int := sorry",
            "partial def g : Int := g", "import Mathlib",
            "set_option debug.skipKernelTC true", "#eval IO.println \"hello\"",
            "elab \"cheat\" : tactic => pure ()", "namespace Hidden",
            'local notation "nfv_goal" => True', "prelude",
            'macro_rules | `(nfv_goal) => `(True)',
            "opaque g : Int", "@[implemented_by g] def h : Int := 1",
            "def unrelated (n : Int) : Int := f n",
        ):
            with self.subTest(bypass=bypass):
                self.assertFalse(lean.check_model(MODEL + bypass, "f").ok)
        for tactics in (
            "sorry", "admit", "native_decide", "run_tac pure ()",
            "exact True.intro\ntheorem another : True := by trivial",
        ):
            with self.subTest(tactics=tactics), self.assertRaises(ValueError):
                lean_proof.install_proof(MODEL, tactics)

    def test_proof_installation_freezes_every_definition_and_goal(self):
        for refutation in (False, True):
            candidate = lean_proof.install_proof(
                MODEL, "intro n\nrfl", refutation=refutation)
            self.assertTrue(candidate.startswith(MODEL.rstrip() + "\n\n"))
            goal = "Not nfv_goal" if refutation else "nfv_goal"
            self.assertIn(f"theorem nfv_proof : {goal} := by\n", candidate)

    def test_literals_do_not_hide_commands_or_trigger_false_rejections(self):
        hidden = """def left : Char := '"'
set_option debug.skipKernelTC true
def right : Char := '"'
"""
        self.assertTrue(lean.source_issues(hidden))
        self.assertFalse(lean.source_issues(
            """def text : String := "sorry -- #eval"\ndef quote : Char := '"'\n"""))

    def test_run_refuses_proofs_of_a_different_property(self):
        for declaration in (
            "def nfv_proof : Nat := 0",
            "theorem nfv_proof : True := by\n  trivial",
            "theorem nfv_proof (h : nfv_goal) : nfv_goal := by\n  exact h",
        ):
            self.assertIs(lean.run_lean(MODEL + declaration).outcome, Outcome.TYPE_ERROR)

    def test_auxiliary_review_proof_requires_the_exact_trusted_statement(self):
        statement = "Exists fun n : Int => n >= 0"
        source = MODEL + f"\ntheorem nfv_proof : {statement} := by\n  exact ⟨0, by decide⟩\n"
        self.assertIs(lean.run_lean(source).outcome, Outcome.TYPE_ERROR)
        with patch.object(lean, "_check", return_value=checked(Outcome.VERIFIED)) as kernel:
            self.assertIs(lean.run_lean(source, proposition=statement).outcome, Outcome.VERIFIED)
            kernel.assert_called_once()
            kernel.reset_mock()
            self.assertIs(lean.run_lean(source, proposition="nfv_goal").outcome, Outcome.TYPE_ERROR)
            kernel.assert_not_called()

    def test_axiom_inspection_is_fail_closed(self):
        proof = lean_proof.install_proof(MODEL, "intro n\nrfl")
        for output, expected in (
            (message("'nfv_proof' does not depend on any axioms"), Outcome.VERIFIED),
            (message("'nfv_proof' depends on axioms: [propext, Classical.choice, Quot.sound]"),
             Outcome.VERIFIED),
            (message("'nfv_proof' depends on axioms: [sorryAx]"), Outcome.TYPE_ERROR),
            (message("'nfv_proof' depends on axioms: [Lean.ofReduceBool]"), Outcome.TYPE_ERROR),
            ("", Outcome.TOOL_ERROR),
            ("not JSON\n", Outcome.TOOL_ERROR),
            (message("'nfv_proof' depends on axioms: ???"), Outcome.TOOL_ERROR),
        ):
            with self.subTest(output=output):
                proc = subprocess.CompletedProcess([], 0, output, "")
                with patch.object(lean, "LEAN_PATH", "lean"):
                    with patch.object(lean.subprocess, "run", return_value=proc):
                        self.assertIs(lean.run_lean(proof).outcome, expected)

    def test_errors_timeouts_and_launch_failures_do_not_verify(self):
        proof = lean_proof.install_proof(MODEL, "intro n\nrfl")
        with patch.object(lean, "LEAN_PATH", "lean"):
            proc = subprocess.CompletedProcess([], 1, message("unsolved goals", "error"), "")
            with patch.object(lean.subprocess, "run", return_value=proc):
                self.assertIs(lean.run_lean(proof).outcome, Outcome.VERIFICATION_FAILED)
                self.assertIs(lean.type_check(MODEL).outcome, Outcome.TYPE_ERROR)
            for error, outcome in (
                (subprocess.TimeoutExpired("lean", 1), Outcome.TIMEOUT),
                (OSError("broken executable"), Outcome.TOOL_ERROR),
            ):
                with self.subTest(error=error):
                    with patch.object(lean.subprocess, "run", side_effect=error):
                        self.assertIs(lean.run_lean(proof).outcome, outcome)
        with patch.object(lean, "LEAN_PATH", None), self.assertRaisesRegex(
                RuntimeError, "NFV_LEAN_PATH"):
            lean.type_check(MODEL)

    def test_verifier_invocation_retains_diagnostics_and_cleans_scratch(self):
        paths = []

        def invoke(cmd, **kwargs):
            path = Path(cmd[-1])
            paths.append(path)
            self.assertEqual(cmd[:2], ["lean", "--json"])
            self.assertEqual(kwargs["cwd"], path.parent)
            self.assertIn("#print axioms nfv_proof", path.read_text(encoding="utf-8"))
            return subprocess.CompletedProcess(
                cmd, 0, message("'nfv_proof' does not depend on any axioms"), "")

        with patch.object(lean, "LEAN_PATH", "lean"):
            with patch.object(lean.subprocess, "run", side_effect=invoke):
                result = lean.run_lean(lean_proof.install_proof(MODEL, "intro n\nrfl"))
        self.assertIs(result.outcome, Outcome.VERIFIED)
        self.assertFalse(paths[0].parent.exists())
        self.assertFalse(result.is_cex)


class LeanAgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_proof_repairs_stop_after_two_model_rounds(self):
        chat = SimpleNamespace(ask=AsyncMock(return_value=LLMResponse(
            "```lean\nintro n\nrfl\n```", "test-model", 0)))
        for refutation in (False, True):
            with self.subTest(refutation=refutation):
                chat.ask.reset_mock()
                with patch.object(lean, "run_lean", return_value=checked()) as verifier:
                    result = await lean_proof.prove(chat, MODEL, "f", refutation=refutation)
                self.assertFalse(result.proved)
                self.assertEqual(result.rounds, 2)
                self.assertEqual(chat.ask.await_count, 2)
                self.assertEqual(verifier.call_count, 3)

    async def test_both_proof_agents_reject_excess_repairs_before_inference(self):
        from nfv.agent import invariant_agent

        chat = SimpleNamespace(ask=AsyncMock())
        for prove in (lean_proof.prove, invariant_agent.prove):
            with self.subTest(agent=prove.__module__):
                with self.assertRaisesRegex(ValueError, "between 0 and 2"):
                    await prove(chat, MODEL, "f", max_rounds=3)
        chat.ask.assert_not_awaited()

    async def test_proof_search_keeps_model_frozen_and_checks_repairs(self):
        chat = SimpleNamespace(ask=AsyncMock(return_value=LLMResponse(
            "```lean\nintro n\nrfl\n```", "test-model", 0)))
        candidates = []

        def verify(source, **kwargs):
            candidates.append(source)
            self.assertTrue(source.startswith(MODEL.rstrip() + "\n\n"))
            return checked(Outcome.VERIFIED if len(candidates) == 2
                           else Outcome.VERIFICATION_FAILED)

        with patch.object(lean, "run_lean", side_effect=verify):
            result = await lean_proof.prove(chat, MODEL, "f", max_rounds=1)
        self.assertTrue(result.proved)
        self.assertEqual(result.rounds, 1)
        self.assertEqual(len(candidates), 2)

    async def test_indented_fenced_tactics_keep_sibling_and_nested_layout(self):
        response = "```lean\n  intro h\n  have bad := h 0\n  simp [f] at bad\n```"
        chat = SimpleNamespace(ask=AsyncMock(return_value=LLMResponse(
            response, "test-model", 0)))
        candidates = []

        def verify(source, **kwargs):
            candidates.append(source)
            return checked(Outcome.VERIFIED if len(candidates) == 2
                           else Outcome.VERIFICATION_FAILED)

        with patch.object(lean, "run_lean", side_effect=verify):
            result = await lean_proof.prove(
                chat, BAD, "f", refutation=True, max_rounds=1)
        self.assertTrue(result.proved)
        self.assertTrue(result.model.endswith(
            "  intro h\n  have bad := h 0\n  simp [f] at bad\n"))
        tactics = translate.extract_code(
            "```lean\n  have h : True := by\n    trivial\n  exact h\n```",
            dedent=True)
        self.assertTrue(lean_proof.install_proof(MODEL, tactics).endswith(
            "  have h : True := by\n    trivial\n  exact h\n"))
        with self.assertRaisesRegex(ValueError, "empty Lean proof"):
            lean_proof.install_proof(MODEL, "  -- no proof exists\n")

    async def test_exhausted_verifier_budget_does_not_spend_another_model_call(self):
        chat = SimpleNamespace(ask=AsyncMock())
        result = checked()
        result.duration_s = 2
        with patch.object(lean, "run_lean", return_value=result):
            proof = await lean_proof.prove(chat, MODEL, "f", verify_budget_s=1)
        self.assertFalse(proof.proved)
        chat.ask.assert_not_awaited()

    async def test_translation_repairs_lean_provenance_before_freezing(self):
        broken = MODEL.replace("-- src: source.py:2 | return n", "-- synth: return")
        chat = SimpleNamespace(ask=AsyncMock(side_effect=[
            LLMResponse(f"```lean\n{broken}```", "test-model", 0),
            LLMResponse(f"```lean\n{MODEL}```", "test-model", 0),
        ]))
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            source = Path(tmp) / "source.py"
            source.write_text(SOURCE, encoding="utf-8")
            with patch.object(lean, "type_check", return_value=checked(Outcome.VERIFIED)):
                from dataclasses import replace
                backend = replace(get("lean"), type_check=lean.type_check)
                result = await translate.translate(chat, {
                    "entry_point": "f", "postcondition": "assert return_value == n",
                }, source, backend=backend, max_rounds=2)
        self.assertTrue(result.ok, result)
        self.assertEqual(result.rounds, 2)
        self.assertIn("return n", chat.ask.await_args_list[1].args[1])
        self.assertEqual(result.freeze_hash, hashlib.sha256(MODEL.encode()).hexdigest())

    async def test_rewriting_model_or_adding_assumptions_is_not_checked(self):
        chat = SimpleNamespace(ask=AsyncMock(return_value=LLMResponse(
            f"```lean\n{MODEL.replace('  n', '  n + 1')}```", "test-model", 0)))
        with patch.object(lean, "run_lean", return_value=checked()) as verifier:
            result = await lean_proof.prove(chat, MODEL, "f", max_rounds=1)
        self.assertFalse(result.proved)
        self.assertEqual(verifier.call_count, 1)
        self.assertTrue(result.rejected_rounds)

    async def test_tool_failure_stops_inference(self):
        chat = SimpleNamespace(ask=AsyncMock())
        with patch.object(lean, "run_lean", return_value=checked(Outcome.TOOL_ERROR)):
            with self.assertRaisesRegex(RuntimeError, "Lean verifier failed"):
                await lean_proof.prove(chat, MODEL, "f")
        chat.ask.assert_not_awaited()

    async def test_runner_selects_lean_without_dafny_artifact_names(self):
        from nfv import run

        args = SimpleNamespace(
            backend="lean", model="test-model", phase="refute",
            attempts=1, max_syntax_rounds=1, llm_timeout=30,
            max_proof_rounds=0, verify_budget=10, verify_timeout=10,
            abduce=False, no_phase0b=False)
        translated = translate.TranslationResult(True, BAD, 1)
        chat = SimpleNamespace(ask=AsyncMock())
        with patch.object(Path, "exists", return_value=True):
            with patch.object(translate, "translate", AsyncMock(return_value=translated)):
                with patch.object(lean, "run_lean", return_value=checked(Outcome.VERIFIED)):
                    result = await run.run_entry(chat, {
                        "entry_id": "sample", "entry_point": "f", "label": "incorrect",
                    }, args)
        self.assertEqual(result["prediction"], "incorrect")
        self.assertIn("final_lean", result)
        self.assertNotIn("final_dafny", result)
        self.assertIn("theorem nfv_proof : Not nfv_goal", result["final_lean"])

    async def test_cli_rejects_unsupported_modes_before_inference(self):
        from contextlib import redirect_stdout
        import io
        from nfv import run
        for phase, option in (("bounded", ""), ("unbounded", "abduce"),
                              ("refute", "oracle_witness")):
            args = SimpleNamespace(
                backend="lean", phase=phase, abduce=option == "abduce",
                precondition_rescue=False, oracle_witness=option == "oracle_witness",
                no_phase0b=False)
            with self.subTest(phase=phase, option=option), redirect_stdout(io.StringIO()):
                self.assertEqual(await run.main_async(args), 2)

    async def test_ordered_pipeline_verifies_then_refutes_the_same_frozen_model(self):
        from nfv import run
        from nfv.agent.invariant_agent import ProofResult

        args = SimpleNamespace(
            backend="lean", model="test-model", phase="both",
            attempts=2, max_syntax_rounds=3, llm_timeout=30,
            max_proof_rounds=1, verify_budget=10, verify_timeout=10,
            abduce=False, no_phase0b=False)
        for verified, refuted, prediction in (
            (True, False, "correct"), (False, True, "incorrect"),
            (False, False, "abstain"),
        ):
            with self.subTest(verified=verified, refuted=refuted):
                verification = ProofResult(
                    verified, MODEL + "\n-- verification candidate", 1,
                    "verification result", verify_seconds=2)
                refutation = ProofResult(
                    refuted, MODEL + "\n-- refutation candidate", 1,
                    "refutation result", verify_seconds=3)
                translator = AsyncMock(return_value=translate.TranslationResult(True, MODEL, 1))
                prover = AsyncMock(side_effect=[verification, refutation])
                with patch.object(Path, "exists", return_value=True):
                    with patch.object(translate, "translate", translator):
                        with patch.object(lean_proof, "prove", prover):
                            result = await run.run_entry_lean(SimpleNamespace(), {
                                "entry_id": "sample", "entry_point": "f", "label": "correct",
                            }, args)
                self.assertEqual(result["prediction"], prediction)
                self.assertEqual(result["algorithm"], "verify-then-refute")
                translator.assert_awaited_once()
                calls = prover.await_args_list
                self.assertEqual([c.kwargs["refutation"] for c in calls],
                                 [False] if verified else [False, True])
                self.assertTrue(all(c.args[1] == MODEL for c in calls))
                self.assertEqual(result["verify_seconds"], 2 if verified else 5)
                attempt = result["attempt_log"][0]
                self.assertEqual(attempt["verification"]["reason"], "verification result")
                self.assertEqual("refutation" in attempt, not verified)

    async def test_multiple_attempts_keep_evidence_without_stale_final_proof(self):
        from nfv import run
        from nfv.agent.invariant_agent import ProofResult

        args = SimpleNamespace(
            backend="lean", model="test-model", phase="refute",
            attempts=2, max_syntax_rounds=3, llm_timeout=30,
            max_proof_rounds=1, verify_budget=10, verify_timeout=10,
            abduce=False, no_phase0b=False)
        translations = [
            translate.TranslationResult(True, BAD, 1, freeze_hash="first"),
            translate.TranslationResult(False, "broken", 3, "type check failed"),
        ]
        failed_proof = ProofResult(False, BAD, 1, "no proof", transcript=[
            {"round": 1, "response": "retained failed proof"}])
        with patch.object(Path, "exists", return_value=True):
            with patch.object(translate, "translate", AsyncMock(side_effect=translations)):
                with patch.object(lean_proof, "prove", AsyncMock(return_value=failed_proof)):
                    result = await run.run_entry_lean(SimpleNamespace(), {
                        "entry_id": "sample", "entry_point": "f", "label": "incorrect",
                    }, args)
        self.assertEqual(result["prediction"], "abstain")
        self.assertNotIn("final_lean", result)
        self.assertEqual(result["model_lean"], "broken")
        self.assertEqual(result["attempt_log"][0]["translation"]["freeze_hash"], "first")
        self.assertEqual(result["attempt_log"][0]["proof"]["transcript"][0]["response"],
                         "retained failed proof")
        self.assertEqual(result["attempt_log"][1]["translation"]["model"], "broken")

    async def test_cli_requires_lean_before_loading_inputs_or_calling_model(self):
        from contextlib import redirect_stdout
        import io
        from nfv import run
        args = SimpleNamespace(
            backend="lean", phase="unbounded", abduce=False,
            precondition_rescue=False, oracle_witness=False,
            no_phase0b=False, report_only=False)
        with patch.object(lean, "LEAN_PATH", None), redirect_stdout(io.StringIO()):
            self.assertEqual(await run.main_async(args), 2)

    async def test_entry_timeout_preserves_other_results_and_run_still_fails(self):
        from contextlib import redirect_stdout
        import io
        from nfv import run

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            data = Path(tmp) / "data.json"
            out = Path(tmp) / "results.jsonl"
            data.write_text(json.dumps({"entries": [
                {"entry_id": "timeout"}, {"entry_id": "completed"},
            ]}), encoding="utf-8")
            args = SimpleNamespace(
                backend="lean", phase="unbounded", model="test-model",
                abduce=False, no_phase0b=False, report_only=False,
                data=str(data), subset=None, label=None, only=None,
                exclude_trivial=False, oracle_witness=False, sample=None,
                limit=None, out=str(out), resume=False, concurrency=2, allow_emu=False)

            async def entry_runner(chat, entry, args):
                if entry["entry_id"] == "timeout":
                    raise TimeoutError("model-response timeout")
                await asyncio.sleep(0.01)
                return {**entry, "label": "correct", "prediction": "correct",
                        "phase_reached": "unbounded", "reason": "kernel-checked"}

            with patch.object(lean, "LEAN_PATH", "lean"), redirect_stdout(io.StringIO()):
                with patch.object(run, "CopilotChat", return_value=AsyncMock()):
                    with patch.object(run, "run_entry_lean", side_effect=entry_runner):
                        with self.assertRaises(ExceptionGroup) as raised:
                            await run.main_async(args)
            self.assertIsInstance(raised.exception.exceptions[0], TimeoutError)
            saved = [json.loads(line) for line in out.read_text().splitlines()]
            self.assertEqual([record["entry_id"] for record in saved], ["completed"])


@unittest.skipUnless(LEAN_PATH, "Lean 4 not installed")
class RealLeanTests(unittest.TestCase):
    def test_model_elaborates_without_any_proof_placeholder(self):
        self.assertIs(lean.type_check(MODEL).outcome, Outcome.VERIFIED)
        self.assertIs(lean.type_check(BAD).outcome, Outcome.VERIFIED)
        malformed = MODEL.replace("  n\n", "  undefined_name\n")
        self.assertIs(lean.type_check(malformed).outcome, Outcome.TYPE_ERROR)

    def test_verification_refutation_and_inconclusive_failure(self):
        good = lean.run_lean(lean_proof.install_proof(MODEL, "intro n\nrfl"))
        self.assertIs(good.outcome, Outcome.VERIFIED, good.to_dict())
        failed = lean.run_lean(lean_proof.install_proof(BAD, "intro n\nomega"))
        self.assertIs(failed.outcome, Outcome.VERIFICATION_FAILED, failed.to_dict())
        refuted = lean.run_lean(lean_proof.install_proof(
            BAD, "intro h\nhave bad := h 0\nsimp [f] at bad", refutation=True))
        self.assertIs(refuted.outcome, Outcome.VERIFIED, refuted.to_dict())
        not_refuted = lean.run_lean(lean_proof.install_proof(
            MODEL, "intro h\nhave bad := h 0\nsimp [f] at bad", refutation=True))
        self.assertIs(not_refuted.outcome, Outcome.VERIFICATION_FAILED)

    def test_false_goal_proof_and_empty_input_domain_cannot_refute(self):
        vacuous = MODEL.replace("f n = n", "n < n -> f n > n")
        result = lean.run_lean(lean_proof.install_proof(
            vacuous, "intro h\nhave bad := h 0\nsimp [f] at bad", refutation=True))
        self.assertIs(result.outcome, Outcome.VERIFICATION_FAILED)

    def test_checked_agent_round_trip_without_inference(self):
        chat = SimpleNamespace(ask=AsyncMock(return_value=LLMResponse(
            "```lean\n  intro h\n  have bad := h 0\n  simp [f] at bad\n```", "test-model", 0)))
        proof = asyncio.run(lean_proof.prove(
            chat, BAD, "f", refutation=True, max_rounds=1,
            verify_budget_s=30, verify_timeout=15))
        self.assertTrue(proof.proved, proof)
        self.assertTrue(proof.model.startswith(BAD.rstrip() + "\n\n"))

    def test_ordered_runner_kernel_checks_refutation_without_inference(self):
        from nfv import run
        args = SimpleNamespace(
            backend="lean", model="test-model", phase="both",
            attempts=2, max_syntax_rounds=1, llm_timeout=30,
            max_proof_rounds=1, verify_budget=30, verify_timeout=15,
            abduce=False, no_phase0b=False)
        chat = SimpleNamespace(ask=AsyncMock(return_value=LLMResponse(
            "```lean\nintro h\nhave bad := h 0\nsimp [f] at bad\n```", "test-model", 0)))
        translator = AsyncMock(return_value=translate.TranslationResult(True, BAD, 1))
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            folder = Path(tmp) / "sample"
            folder.mkdir()
            (folder / "source.py").write_text(SOURCE, encoding="utf-8")
            with patch.object(run, "WORK", Path(tmp)):
                with patch.object(translate, "translate", translator):
                    result = asyncio.run(run.run_entry_lean(chat, {
                        "entry_id": "sample", "entry_point": "f", "label": "incorrect",
                    }, args))
        self.assertEqual(result["prediction"], "incorrect", result)
        translator.assert_awaited_once()
        attempt = result["attempt_log"][0]
        self.assertFalse(attempt["verification"]["proved"])
        self.assertTrue(attempt["refutation"]["proved"])
        self.assertEqual(result["model_lean"], BAD)
        self.assertTrue(result["final_lean"].startswith(BAD.rstrip() + "\n\n"))

    def test_translation_and_runner_round_trip_without_inference(self):
        from nfv import run
        args = SimpleNamespace(
            backend="lean", model="test-model", phase="unbounded",
            attempts=1, max_syntax_rounds=1, llm_timeout=30,
            max_proof_rounds=1, verify_budget=30, verify_timeout=15,
            abduce=False, no_phase0b=False)
        chat = SimpleNamespace(ask=AsyncMock(side_effect=[
            LLMResponse(f"```lean\n{MODEL}```", "test-model", 0),
            LLMResponse("```lean\nintro n\nrfl\n```", "test-model", 0),
        ]))
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            folder = Path(tmp) / "sample"
            folder.mkdir()
            (folder / "source.py").write_text(SOURCE, encoding="utf-8")
            with patch.object(run, "WORK", Path(tmp)):
                result = asyncio.run(run.run_entry(chat, {
                    "entry_id": "sample", "entry_point": "f", "label": "correct",
                    "postcondition": "assert return_value == n",
                }, args))
        self.assertTrue(result["translation_ok"], result)
        self.assertEqual(result["prediction"], "correct", result)
        self.assertEqual(
            result["freeze_hash"],
            hashlib.sha256(result["model_lean"].encode("utf-8")).hexdigest())
        self.assertTrue(result["final_lean"].startswith(
            result["model_lean"].rstrip() + "\n\n"))


if __name__ == "__main__":
    unittest.main()
