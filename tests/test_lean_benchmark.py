# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nfv import lean_benchmark


class LeanBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.dataset = self.root / "dataset.json"
        self.entries = [
            {"entry_id": f"case-{i:03}", "task_id": f"task-{i // 2}",
             "label": "incorrect" if i % 2 else "correct"}
            for i in range(206)
        ]
        self.dataset.write_text(json.dumps({"entries": self.entries}), encoding="utf-8")
        self.out = self.root / "results"

    def prepare(self, *, phase="unbounded", entries=5, out=None):
        return lean_benchmark.prepare(
            self.dataset, out or self.out, entries=entries, phase=phase,
            model="test-model", revision="a" * 40)

    def selected(self):
        return json.loads((self.out / "inputs.json").read_text(encoding="utf-8"))["entries"]

    def record(self, entry, prediction="correct"):
        return {
            "entry_id": entry["entry_id"], "task_id": entry["task_id"],
            "label": entry["label"], "backend": "lean", "model": "test-model",
            "prediction": prediction,
        }

    def write_records(self, records):
        (self.out / "results.jsonl").write_text(
            "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")

    def test_profiles_cap_new_repairs_without_rewriting_historical_scoring(self):
        for profile in ("standard", "extended"):
            out = self.root / profile
            config = lean_benchmark.prepare(
                self.dataset, out, entries=5, phase="both", model="test-model",
                revision="a" * 40, profile=profile)
            self.assertEqual(config["budgets"]["max_proof_rounds"], 2)
            config["budgets"]["max_proof_rounds"] = 12
            (out / "config.json").write_text(json.dumps(config), encoding="utf-8")
            with patch.object(lean_benchmark.subprocess, "run") as process:
                with self.assertRaisesRegex(ValueError, "between 0 and 2"):
                    lean_benchmark.evaluate(out)
                process.assert_not_called()
            summary = lean_benchmark.summarize(out, succeeded=False)
            self.assertEqual(summary["run"]["budgets"]["max_proof_rounds"], 12)

    def test_pilot_selection_is_fixed_and_identical_across_phases(self):
        original = self.dataset.read_bytes()
        verification = self.prepare()
        refutation = self.prepare(phase="refute", out=self.root / "refutation")
        self.assertEqual(len(self.selected()), 5)
        self.assertEqual(verification["inputs_sha256"], refutation["inputs_sha256"])
        self.assertEqual(
            (self.out / "inputs.json").read_bytes(),
            (self.root / "refutation" / "inputs.json").read_bytes())
        self.assertEqual(self.dataset.read_bytes(), original)
        full = self.prepare(entries=206, out=self.root / "full")
        self.assertEqual(full["total"], 206)
        paired = self.prepare(entries=10, out=self.root / "paired")
        cases = json.loads((self.root / "paired" / "inputs.json").read_text())["entries"]
        self.assertEqual(paired["total"], 10)
        self.assertEqual(len({entry["task_id"] for entry in cases}), 5)
        self.assertEqual(sum(entry["label"] == "correct" for entry in cases), 5)
        repeated = self.prepare(entries=10, phase="refute", out=self.root / "repeat")
        self.assertEqual(paired["inputs_sha256"], repeated["inputs_sha256"])

    def test_partial_scores_keep_all_selected_entries_in_the_denominator(self):
        self.prepare()
        selected = self.selected()
        reference = next(entry for entry in selected if entry["label"] == "correct")
        mutant = next(entry for entry in selected if entry["label"] == "incorrect")
        self.write_records([self.record(reference), self.record(mutant)])
        summary = lean_benchmark.summarize(self.out, succeeded=False)
        self.assertFalse(summary["completed"])
        self.assertEqual(summary["evaluated"], 2)
        self.assertEqual(summary["not_evaluated"], 3)
        self.assertEqual(summary["accuracy"], 0.2)
        self.assertEqual(summary["coverage"], 0.4)
        self.assertEqual(summary["answered_accuracy"], 0.5)
        report = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn("PARTIAL: 2/5", report)

    def test_complete_refutation_scores_are_separate_from_verification(self):
        self.prepare(phase="refute")
        self.write_records([self.record(entry, "incorrect") for entry in self.selected()])
        summary = lean_benchmark.summarize(self.out, succeeded=True)
        self.assertTrue(summary["completed"])
        self.assertEqual(summary["run"]["phase"], "refute")
        self.assertEqual(summary["decisive"], 5)
        self.assertIn("| lean | test-model | refute |", (self.out / "report.md").read_text())
        self.assertEqual(summary["not_evaluated"], 0)
        self.assertEqual(summary["matrix"]["incorrect"]["incorrect"], 1)
        self.assertEqual(summary["matrix"]["correct"]["incorrect"], 4)

    def test_failed_job_with_all_records_is_still_not_complete(self):
        self.prepare()
        self.write_records([self.record(entry) for entry in self.selected()])
        summary = lean_benchmark.summarize(self.out, succeeded=False)
        self.assertFalse(summary["completed"])
        self.assertEqual(summary["evaluated"], 5)
        self.assertTrue(summary["errors"])

    def test_zero_results_remain_partial_and_cli_fails(self):
        self.prepare(entries=206)
        with patch("sys.argv", [
            "lean-benchmark", "summarize", "--out", str(self.out), "--succeeded", "false",
        ]):
            self.assertEqual(lean_benchmark.main(), 1)
        summary = json.loads((self.out / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["not_evaluated"], 206)
        self.assertEqual(summary["coverage"], 0.0)
        self.assertIsNone(summary["answered_accuracy"])

    def test_changed_inputs_or_invalid_results_are_rejected(self):
        self.prepare()
        record = self.record(self.selected()[0])
        for changes in (
            {"backend": "dafny"}, {"model": "other-model"},
            {"label": "invalid"}, {"prediction": "incorrect"}, {"entry_id": "unknown"},
        ):
            with self.subTest(changes=changes):
                self.write_records([{**record, **changes}])
                with self.assertRaises(ValueError):
                    lean_benchmark.summarize(self.out, succeeded=True)
        self.write_records([record, record])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            lean_benchmark.summarize(self.out, succeeded=True)
        (self.out / "results.jsonl").write_text("{torn", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            lean_benchmark.summarize(self.out, succeeded=False)
        (self.out / "inputs.json").write_text('{"entries": []}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            lean_benchmark.summarize(self.out, succeeded=False)

    def test_invalid_dataset_size_and_configuration_fail_before_preparation(self):
        for entries, phase, model, revision in (
            (12, "unbounded", "test-model", "a" * 40),
            (5, "unknown", "test-model", "a" * 40),
            (5, "unbounded", "", "a" * 40),
            (5, "unbounded", "test-model", "dev"),
        ):
            with self.subTest(entries=entries, phase=phase, model=model, revision=revision):
                with self.assertRaises(ValueError):
                    lean_benchmark.prepare(
                        self.dataset, self.out, entries=entries, phase=phase,
                        model=model, revision=revision)
        self.dataset.write_text('{"entries": []}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "206-entry"):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_unknown_saved_phase_does_not_default_to_refutation(self):
        config = self.prepare()
        config["phase"] = "unknown"
        (self.out / "config.json").write_text(json.dumps(config), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "invalid Lean benchmark configuration"):
            lean_benchmark.summarize(self.out, succeeded=True)

    def test_ordered_pipeline_scores_both_outcomes_but_rejects_isolated_sweeps(self):
        config = self.prepare(phase="both")
        self.assertEqual(config["algorithm"], "verify-then-refute")
        self.assertEqual(config["verify_budget_scope"], "per-stage")
        records = [
            {**self.record(entry, entry["label"]), "algorithm": "verify-then-refute"}
            for entry in self.selected()
        ]
        self.write_records(records)
        summary = lean_benchmark.summarize(self.out, succeeded=True)
        self.assertTrue(summary["completed"])
        self.assertEqual(summary["accuracy"], 1.0)
        records[0].pop("algorithm")
        self.write_records(records)
        with self.assertRaisesRegex(ValueError, "missing ordered-pipeline evidence"):
            lean_benchmark.evaluate(self.out, resume=True)

    def test_evaluation_uses_frozen_budgets_and_propagates_runner_failure(self):
        config = lean_benchmark.prepare(
            self.dataset, self.out, entries=5, phase="refute",
            model="test-model", revision="a" * 40, profile="extended", concurrency=8,
            llm_timeout=1200)
        with patch.object(lean_benchmark.subprocess, "run",
                          return_value=SimpleNamespace(returncode=7)) as runner:
            self.assertEqual(lean_benchmark.evaluate(self.out), 7)
        command = runner.call_args.args[0]
        self.assertEqual(command[command.index("--model") + 1], "test-model")
        self.assertEqual(command[command.index("--phase") + 1], "refute")
        self.assertEqual(
            command[command.index("--max-proof-rounds") + 1],
            str(config["budgets"]["max_proof_rounds"]))
        self.assertEqual(
            command[command.index("--verify-budget") + 1],
            str(config["budgets"]["verify_budget"]))
        self.assertEqual(command[command.index("--concurrency") + 1], "8")
        self.assertEqual(command[command.index("--llm-timeout") + 1], "1200")
        (self.out / "inputs.json").write_text("{}", encoding="utf-8")
        with patch.object(lean_benchmark.subprocess, "run") as runner:
            with self.assertRaisesRegex(ValueError, "inputs changed"):
                lean_benchmark.evaluate(self.out)
        runner.assert_not_called()

    def test_response_timeout_bounds_are_enforced_before_writing_configuration(self):
        for timeout in (0, 3601):
            with self.subTest(timeout=timeout):
                with self.assertRaisesRegex(ValueError, "between 1 and 3600"):
                    lean_benchmark.prepare(
                        self.dataset, self.out, entries=5, phase="refute",
                        model="test-model", revision="a" * 40, llm_timeout=timeout)
                self.assertFalse(self.out.exists())
        for timeout in (1, 3600):
            with self.subTest(timeout=timeout):
                config = lean_benchmark.prepare(
                    self.dataset, self.out, entries=5, phase="refute",
                    model="test-model", revision="a" * 40, llm_timeout=timeout)
                self.assertEqual(config["budgets"]["llm_timeout"], timeout)

    def test_resume_validates_prior_evidence_and_passes_explicit_resume_flag(self):
        self.prepare()
        self.write_records([self.record(self.selected()[0])])
        with patch.object(lean_benchmark.subprocess, "run",
                          return_value=SimpleNamespace(returncode=0)) as runner:
            self.assertEqual(lean_benchmark.evaluate(self.out, resume=True), 0)
        self.assertIn("--resume", runner.call_args.args[0])
        record = self.record(self.selected()[0])
        record["model"] = "other-model"
        self.write_records([record])
        with patch.object(lean_benchmark.subprocess, "run") as runner:
            with self.assertRaisesRegex(ValueError, "configuration mismatch"):
                lean_benchmark.evaluate(self.out, resume=True)
        runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
