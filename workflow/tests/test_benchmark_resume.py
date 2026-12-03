# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
from pathlib import Path
import shutil
import unittest
import uuid

from nfv_workflow import benchmark as bench, benchmark_resume as resume
from nfv_workflow.github import Abstain
from nfv_workflow.outcomes import INVALID


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).parent / ".general-scratch" / uuid.uuid4().hex
        self.source = self.root / "source"
        self.prepared = self.root / "prepared"
        self.repo, self.release = "owner/nfv", "a" * 40
        self.run = bench.prepare(
            Path(__file__).parents[2] / "paper/data/nl2post_safe.json",
            self.source / "prepared", self.release, "test-model", self.repo, "123", "1",
            count=5, sample_seed="continuation-tests")
        bench.save(self.source / "run.json", {
            "id": 123, "run_attempt": 1, "head_sha": self.release,
            "head_repository": {"full_name": self.repo}})
        self.cases = bench.load(self.source / "prepared" / "shards" / "0.json")["cases"]
        rows = []
        for case in self.cases[:3]:
            self.write_case(self.source / "evidence" / "shard-0", case)
            rows.append(self.row(case))
        interrupted = self.source / "evidence" / "shard-0" / self.cases[3]["id"]
        bench.save(interrupted / "report.json", {"completed": False, "errors": ["empty response"]})
        bench.save(interrupted / "model-transcript.json", [])
        bench.save(self.source / "evidence" / "shard-0" / "results.json",
                   {"schema": 1, "run": self.run, "shard": 0, "rows": rows,
                    "completed": False, "errors": ["empty response"]})
        self.usage(self.source / "usage", "source")

    def tearDown(self):
        shutil.rmtree(self.root)

    def row(self, case):
        return {"id": case["id"], "prediction": "abstain", "status": INVALID, "elapsed_seconds": 1}

    def write_case(self, directory, case):
        claim = bench.select_properties(case["properties"], case["bundle"])[0]
        bench.save(directory / case["id"] / "input.json", case)
        bench.save(directory / case["id"] / "report.json", {
            "completed": True, "identity": case["bundle"]["identity"], "limits": self.run["limits"],
            "inference": self.run["inference"], "errors": [], "findings": [], "verified": [],
            "properties": [{"id": claim["id"], "status": INVALID}]})

    def usage(self, directory, prefix):
        for stage in ("agent", "detection"):
            path = directory / "worker-usage" / stage / "token_usage.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"event": "token_usage", "request_id": prefix + stage,
                                        "ai_credits_this_response": 1}) + "\n", encoding="utf-8")

    def prepare(self, **overrides):
        args = {"source": self.source, "output": self.prepared, "repo": self.repo,
                "run_id": "456", "attempt": "1", "model": "test-model", "backend": "dafny",
                "control_sha": "b" * 40, "pending_count": 2}
        args.update(overrides)
        return resume.prepare(**args)

    def retry(self, *, incomplete=False, completed_case=False):
        run = bench.load(self.prepared / "manifest.json")["run"]
        cases = self.cases[3:4] if incomplete else self.cases[3:]
        if completed_case:
            cases = [self.cases[0]]
        directory = self.root / "retry" / "shard-0"
        for case in cases:
            self.write_case(directory, case)
        bench.save(directory / "results.json", {
            "schema": 1, "run": run, "shard": 0, "rows": [self.row(case) for case in cases],
            "completed": not incomplete, "errors": ["retry interrupted"] if incomplete else []})
        self.usage(self.root / "usage", "retry")

    def finish(self):
        return resume.finish(self.prepared, self.source, self.root / "retry",
                             self.root / "usage", self.root / "finished")

    def test_selects_only_unfinished_and_preserves_completed_abstentions_and_costs(self):
        before = resume.snapshot(self.source)
        run, shards = self.prepare()
        payload = self.root / "payload.json"
        resume.select(self.prepared, 0, payload, self.release, "test-model", run["sweep_id"], "dafny")
        self.assertEqual(shards, [0])
        self.assertEqual([x["id"] for x in bench.load(payload)["cases"]],
                         [x["id"] for x in self.cases[3:]])
        self.assertEqual(run["limits"], self.run["limits"])
        self.assertEqual(run["release_sha"], self.release)
        self.retry()
        summary = self.finish()
        self.assertTrue(summary["completed"])
        self.assertEqual(summary["evaluated"], 5)
        self.assertEqual(summary["ai_credits"]["total"], 4)
        self.assertTrue(summary["ai_credits"]["complete"])
        self.assertEqual(resume.snapshot(self.source), before)
        for case in self.cases[:3]:
            original = self.source / "evidence" / "shard-0" / case["id"] / "report.json"
            merged = self.root / "finished" / "evidence" / "shard-0" / case["id"] / "report.json"
            self.assertEqual(original.read_bytes(), merged.read_bytes())
        self.assertIn("empty response",
                      (self.root / "finished" / "source-history.json").read_text(encoding="utf-8"))

    def test_approval_and_model_must_match_before_selection(self):
        for overrides in ({"pending_count": 3}, {"model": "different"}, {"backend": "lean"}):
            with self.subTest(overrides=overrides), self.assertRaises(Abstain):
                self.prepare(**overrides)
            self.assertFalse(self.prepared.exists())

    def test_terminal_infrastructure_failures_are_preserved_and_can_settle_retry_entries(self):
        def fail(directory, case, run):
            target = directory / case["id"]
            (target / "report.json").unlink()
            bench.save(target / "infrastructure-failure.json", {
                "schema": 1, "kind": "nfv-infrastructure-failure",
                "case_id": case["id"], "input_sha256": bench.digest(case),
                "backend": "dafny", "limits": run["limits"], "inference": run["inference"],
                "error_type": "InferenceFailure", "diagnostic": "empty response",
                "report_sha256": None})
            checkpoint = bench.load(directory / "results.json")
            row = next(row for row in checkpoint["rows"] if row["id"] == case["id"])
            row.update(prediction=bench.INFRASTRUCTURE, status="infrastructure failure")
            bench.save(directory / "results.json", checkpoint)
        fail(self.source / "evidence" / "shard-0", self.cases[0], self.run)
        run, _ = self.prepare()
        self.assertEqual(run["continuation"]["reused"], 3)
        self.retry()
        fail(self.root / "retry" / "shard-0", self.cases[3], run)
        summary = self.finish()
        self.assertTrue(summary["completed"])
        self.assertEqual((summary["evaluated"], summary["attempted"], summary["infrastructure_failures"]),
                         (3, 5, 2))
        self.assertEqual(summary["not_evaluated"], 0)

    def test_tampered_pending_list_cannot_repeat_a_completed_entry(self):
        run, _ = self.prepare()
        plan = bench.load(self.prepared / "continuation.json")
        plan["pending"][0] = self.cases[0]["id"]
        bench.save(self.prepared / "continuation.json", plan)
        with self.assertRaises(Abstain):
            resume.select(self.prepared, 0, self.root / "payload.json",
                          self.release, "test-model", run["sweep_id"], "dafny")

    def test_changed_frozen_configuration_is_rejected(self):
        self.prepare()
        manifest = bench.load(self.prepared / "manifest.json")
        manifest["run"]["model"] = "different"
        bench.save(self.prepared / "manifest.json", manifest)
        shard = bench.load(self.prepared / "shards" / "0.json")
        shard["run"] = manifest["run"]
        bench.save(self.prepared / "shards" / "0.json", shard)
        with self.assertRaises(Abstain):
            resume.validated_plan(self.prepared)

    def test_returned_checkpoint_cannot_replace_a_completed_entry(self):
        self.prepare()
        self.retry(completed_case=True)
        with self.assertRaisesRegex(Abstain, "already completed"):
            self.finish()

    def test_source_evidence_is_hash_bound_and_never_edited(self):
        self.prepare()
        self.retry()
        path = self.source / "evidence" / "shard-0" / self.cases[0]["id"] / "report.json"
        report = bench.load(path)
        report["errors"] = ["changed"]
        bench.save(path, report)
        with self.assertRaisesRegex(Abstain, "changed after"):
            self.finish()

    def test_interrupted_retry_stays_partial_with_all_costs(self):
        self.prepare()
        self.retry(incomplete=True)
        summary = self.finish()
        self.assertFalse(summary["completed"])
        self.assertEqual(summary["evaluated"], 4)
        self.assertEqual(summary["not_evaluated"], 1)
        self.assertEqual(summary["ai_credits"]["total"], 4)

    def test_duplicate_original_and_retry_billing_is_rejected(self):
        self.prepare()
        self.retry()
        self.usage(self.root / "usage", "source")
        with self.assertRaisesRegex(Abstain, "duplicate credit"):
            self.finish()


if __name__ == "__main__":
    unittest.main()
