# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import copy
from contextlib import redirect_stderr
import hashlib
import gzip
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import shutil
import unittest
import uuid
from unittest.mock import patch

from nfv_workflow import benchmark, leaderboard, retained_lean
from nfv_workflow.github import Abstain
from test_benchmark import PublicationAPI, RELEASE, REPO, ROOT


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags, self.links, self.labels = [], [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag == "a":
            self.links.append(dict(attrs)["href"])

    def handle_data(self, data):
        self.labels.append(data)


class LeaderboardTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).parent / ".general-scratch" / uuid.uuid4().hex
        self.directory.mkdir(parents=True)
        self.dataset = ROOT / "paper/data/nl2post_safe.json"
        self.dataset_hash = hashlib.sha256(self.dataset.read_bytes()).hexdigest()

    def tearDown(self):
        shutil.rmtree(self.directory)

    def record(self, run_id=123, model="gpt-5.6-sol", day=13, *, total=206,
               completed=True, attempt=1, correct=80):
        matrix = ({"correct": {"correct": correct, "incorrect": 5, "abstain": 98 - correct},
                   "incorrect": {"correct": 10, "incorrect": 75, "abstain": 18}}
                  if total == 206 else
                  {"correct": {"correct": 0, "incorrect": 0, "abstain": total},
                   "incorrect": {"correct": 0, "incorrect": 0, "abstain": 0}})
        predictions = {label: sum(cells[label] for cells in matrix.values())
                       for label in benchmark.PREDICTIONS}
        decisive = predictions["correct"] + predictions["incorrect"]
        matched = matrix["correct"]["correct"] + matrix["incorrect"]["incorrect"]
        stamp = f"2026-11-{day:02}T03:00:00+00:00"
        summary = {
            "schema": 1,
            "run": {"repository": REPO, "run_id": str(run_id), "sweep_id": f"{run_id}-{attempt}",
                    "release_sha": RELEASE, "model": model, "limits": {"proof_rounds": 10},
                    "dataset_sha256": self.dataset_hash, "total": total, "started_at": stamp,
                    "shards": 26 if total == 206 else 1, "billing": "personal-pat"},
            "publication_run_created_at": stamp, "finished_at": stamp,
            "elapsed_seconds": 3600, "completed": completed, "evaluated": total, "not_evaluated": 0,
            "predictions": predictions, "matrix": matrix, "matched": matched, "decisive": decisive,
            "accuracy": matched / total, "coverage": decisive / total,
            "answered_accuracy": matched / decisive if decisive else None,
            "abstention_reasons": {}, "recorded_usage": None, "recorded_responses": 0,
            "errors": [] if completed else ["Worker failed <script>alert('x')</script>"],
        }
        return summary, f"https://github.com/{REPO}/discussions/1#discussioncomment-{run_id}"

    def data(self, records):
        return leaderboard.leaderboard_data(records, REPO, self.dataset_hash)

    def test_best_f1_per_configuration_only_without_history(self):
        records = [self.record(correct=90),
                   self.record(124, day=14, correct=70),
                   self.record(125, "gpt-6.2-sol", day=14, correct=75),
                   self.record(126, "claude-opus-5.5", day=14, correct=80),
                   self.record(127, "gpt-6.1-sol", day=14, correct=95)]
        records[1][0]["run"]["release_sha"] = "b" * 40
        data = self.data(records)
        self.assertEqual([row["run"]["run_id"] for row in data["leaderboard"]], ["123", "126", "125"])
        self.assertNotIn("history", data)
        self.assertEqual(len(data["leaderboard"]), 3)
        self.assertEqual(data["leaderboard"][0]["run"]["release_sha"], RELEASE)
        self.assertEqual(data["leaderboard"][0]["backend"], "dafny")
        self.assertEqual(data["leaderboard"][0]["labels"], {"verified": 100, "refuted": 80, "abstain": 26})

    def test_best_successful_attempt_wins_without_pilots_or_failed_retries(self):
        success = self.record(attempt=2)
        partial = self.record(124, day=14, completed=False)
        pilot = self.record(125, day=15, total=5)
        legacy_pilot = self.record(126, day=16, total=1)
        retry = self.record(attempt=3, completed=False)
        older = self.record(attempt=1, correct=90)
        data = self.data([success, partial, pilot, legacy_pilot, retry, older])
        self.assertEqual(data["leaderboard"][0]["run"]["sweep_id"], "123-1")
        self.assertEqual(len(data["leaderboard"]), 1)
        self.assertNotIn("history", data)

    def test_equal_best_scores_prefer_newer_run_then_newer_successful_attempt(self):
        records = [self.record(), self.record(124, day=14),
                   self.record(124, day=14, attempt=2)]
        for ordered in (records, list(reversed(records))):
            data = self.data(ordered)
            self.assertEqual(len(data["leaderboard"]), 1)
            self.assertEqual(data["leaderboard"][0]["run"]["sweep_id"], "124-2")

    def test_native_lean_and_legacy_dafny_keep_separate_model_configurations(self):
        dafny, dafny_url = self.record()
        lean, lean_url = self.record(124, day=14)
        lean["run"].update(backend="lean", evidence_protocol=benchmark.LEAN_EVIDENCE_PROTOCOL)
        data = self.data([(dafny, dafny_url), (lean, lean_url)])
        self.assertEqual(len(data["leaderboard"]), 2)
        self.assertEqual({row["backend"] for row in data["leaderboard"]}, {"dafny", "lean"})
        self.assertNotIn("history", data)
        self.assertEqual(data["backends"], ["dafny", "lean"])
        html = leaderboard.render_site(data)
        self.assertIn('data-backend="lean"', html)
        self.assertIn("PR reviewer", html)

    def test_bad_counts_metrics_links_dataset_and_unsupported_backends_fail_closed(self):
        original, url = self.record()
        mutations = [
            lambda s: s.update(accuracy=1),
            lambda s: s.update(answered_accuracy=float("nan")),
            lambda s: s.update(decisive=True),
            lambda s: s["predictions"].update(correct=-1),
            lambda s: s["matrix"]["correct"].update(abstain=0),
            lambda s: s.update(not_evaluated=1),
            lambda s: s.update(elapsed_seconds=float("inf")),
            lambda s: s.update(ai_credits={"total": -1}),
            lambda s: s["run"].update(dataset_sha256="b" * 64),
            lambda s: s["run"].update(backend="lean"),
            lambda s: s["run"].update(backend="lean", evidence_protocol="core-runner"),
            lambda s: s["run"].update(backend="cbmc"),
            lambda s: s["run"].update(tool="unreviewed-tool"),
        ]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                summary = copy.deepcopy(original)
                mutate(summary)
                with self.assertRaises(Abstain):
                    self.data([(summary, url)])
        for unsafe in ("javascript:alert(1)", "https://evil.example/x",
                       f"https://github.com/{REPO}/discussions/1?redirect=evil",
                       "https://github.com/other/repo/discussions/1"):
            with self.subTest(url=unsafe), self.assertRaises(Abstain):
                self.data([(original, unsafe)])

    def test_no_decisive_results_are_na_and_zero_not_missing(self):
        summary, url = self.record()
        summary.update(matrix={label: {"correct": 0, "incorrect": 0, "abstain": 103}
                               for label in benchmark.LABELS},
                       predictions={"correct": 0, "incorrect": 0, "abstain": 206},
                       decisive=0, matched=0, accuracy=0, coverage=0, answered_accuracy=None,
                       ai_credits={"total": 0})
        html = leaderboard.render_site(self.data([(summary, url)]))
        self.assertIn("<td>N/A</td>", html)
        self.assertIn("<td>$0.00</td>", html)
        self.assertIn("<td>0.00%</td>", html)
        self.assertNotIn("<td>206</td>", html)
        self.assertEqual(self.data([(summary, url)])["leaderboard"][0]["f1"], 0)

    def test_f1_uses_benchmark_precision_and_recall_and_controls_ranking(self):
        first, url = self.record()
        second, second_url = self.record(124, "gpt-6.2-sol")
        second.update(matrix={
            "correct": {"correct": 70, "incorrect": 0, "abstain": 33},
            "incorrect": {"correct": 0, "incorrect": 80, "abstain": 23}},
            predictions={"correct": 70, "incorrect": 80, "abstain": 56},
            decisive=150, matched=150, accuracy=150 / 206, coverage=150 / 206,
            answered_accuracy=1)
        data = self.data([(first, url), (second, second_url)])
        self.assertLess(second["accuracy"], first["accuracy"])
        self.assertEqual(data["leaderboard"][0]["run"]["model"], "gpt-6.2-sol")
        for row in data["leaderboard"]:
            self.assertAlmostEqual(row["f1"], 2 * row["matched"] / (206 + row["decisive"]))
        first.update(matrix={
            "correct": {"correct": 0, "incorrect": 103, "abstain": 0},
            "incorrect": {"correct": 103, "incorrect": 0, "abstain": 0}},
            predictions={"correct": 103, "incorrect": 103, "abstain": 0},
            decisive=206, matched=0, accuracy=0, coverage=1, answered_accuracy=0)
        self.assertEqual(self.data([(first, url)])["leaderboard"][0]["f1"], 0)

    def test_cost_conversion_counts_hidden_and_history_absent(self):
        summary, url = self.record()
        summary["ai_credits"] = {"total": 3986.68552}
        data = self.data([(summary, url)])
        self.assertAlmostEqual(data["leaderboard"][0]["estimated_cost_usd"], 39.8668552)
        html = leaderboard.render_site(data)
        self.assertIn("<td>$39.87</td>", html)
        self.assertIn('<th scope="col">Backend</th>', html)
        self.assertIn("<strong>gpt-5.6-sol</strong>", html)
        self.assertIn('data-backend="dafny"', html)
        self.assertIn('id="filter-lean"', html)
        self.assertIn("100 AIC = $1", html)
        self.assertIn('<th scope="col">Recall<br>(agreement)</th>', html)
        self.assertIn('<th scope="col">Precision<br>(decisive accuracy)</th>', html)
        for label in ("Verified", "Refuted", "Abstain", "AI credits"):
            self.assertNotIn(f'<th scope="col">{label}</th>', html)
        self.assertNotIn('id="history"', html)
        self.assertNotIn('href="#history"', html)
        self.assertNotIn("Run history", html)
        self.assertNotIn('<section id="submit">', html)
        self.assertNotIn('<a href="#submit">', html)
        self.assertNotIn("<details open", html)
        summary.pop("ai_credits")
        row = self.data([(summary, url)])["leaderboard"][0]
        self.assertIsNone(row["estimated_cost_usd"])
        self.assertIn("<td>unavailable</td>", leaderboard.render_site(self.data([(summary, url)])))

    def test_html_escapes_all_metadata_and_disables_submission_links(self):
        summary, url = self.record()
        summary["run"]["limits"] = {"<script>": "</pre><script>alert('budget')</script>"}
        partial = self.record(124, completed=False)
        data = self.data([(summary, url), partial])
        data["leaderboard"][0]["run"]["model"] = '<script>alert("model")</script>'
        html = leaderboard.render_site(data)
        page = Page()
        page.feed(html)
        self.assertNotIn("script", page.tags)
        self.assertIn("default-src 'none'", html)
        self.assertIn("&lt;script&gt;", html)
        for text in ("New-tool submissions are not currently open", "source correctness",
                     "original-domain coverage", "artifacts expire", "Best historical"):
            self.assertIn(text, html)
        self.assertNotIn("Submit a new tool", html)
        self.assertNotIn("#submit", page.links)
        self.assertNotIn(f"https://github.com/{REPO}/blob/dev/paper/LEADERBOARD.md", page.links)
        self.assertNotIn("Register your tool", html)
        self.assertTrue(all("/issues/new" not in url for url in page.links))
        self.assertIn("leaderboard.json", page.links)

    def test_site_cli_reuses_archive_and_preserves_badge_without_inference_or_publication(self):
        records = [self.record(), self.record(124, "gpt-6.2-sol"), self.record(125, "claude-opus-5.5")]
        api = PublicationAPI()
        for summary, _ in records:
            benchmark.publish(summary, api, REPO, "General")
        original = copy.deepcopy((api.discussions, api.comments, api.mutations))
        output = self.directory / "site"
        with patch.object(benchmark, "GitHub", return_value=api), \
                patch.object(benchmark, "audit", side_effect=AssertionError("No inference")):
            args = ["site", "--repository", REPO, "--dataset", str(self.dataset), "--out", str(output)]
            self.assertEqual(benchmark.main(args), 0)
            before = {path.name: path.read_bytes() for path in output.iterdir()}
            self.assertEqual(benchmark.main(args), 0)
        self.assertEqual({path.name: path.read_bytes() for path in output.iterdir()}, before)
        self.assertEqual(set(before), {"index.html", "leaderboard.json", "benchmark.svg", ".nojekyll"})
        data = json.loads(before["leaderboard.json"])
        self.assertEqual(len(data["leaderboard"]), 3)
        self.assertEqual((api.discussions, api.comments, api.mutations), original)

    def test_invalid_or_empty_archives_do_not_replace_existing_site(self):
        output = self.directory / "site"
        output.mkdir()
        (output / "index.html").write_text("last deployment")
        for records in ([], [self.record(completed=False)]):
            with patch.object(benchmark, "archived_statistics", return_value=([], {}, records, set(), [])):
                with self.assertRaisesRegex(Abstain, "No completed full"):
                    leaderboard.build_site(None, REPO, self.dataset, output)
            self.assertEqual((output / "index.html").read_text(), "last deployment")
        summary, url = self.record()
        summary["accuracy"] = 1
        with patch.object(benchmark, "GitHub"), \
                patch.object(benchmark, "archived_statistics", return_value=([], {}, [(summary, url)], set(), [])), \
                redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(benchmark.main(
                ["site", "--repository", REPO, "--dataset", str(self.dataset), "--out", str(output)]), 1)
        self.assertIn("metrics disagree", errors.getvalue())
        self.assertEqual((output / "index.html").read_text(), "last deployment")

    def test_native_lean_and_retained_core_do_not_replace_each_other(self):
        repo = "microsoft/neuro-formal-verification"
        summary, _ = self.record()
        summary["run"].update(repository=repo, backend="lean",
                              evidence_protocol=benchmark.LEAN_EVIDENCE_PROTOCOL)
        url = f"https://github.com/{repo}/discussions/1#discussioncomment-123"
        records = [(summary, url)]
        with patch.object(benchmark, "archived_statistics", return_value=([], {}, records, set(), [])), \
                patch.object(benchmark, "write_card"):
            leaderboard.build_site(None, repo, self.dataset, self.directory / "site")
        data = json.loads((self.directory / "site/leaderboard.json").read_bytes())
        self.assertEqual(len(data["leaderboard"]), 3)
        self.assertEqual({row["tool"] for row in data["leaderboard"]}, {"nfv", "nfv-core"})
        self.assertEqual(sum(row["run"]["model"] == "gpt-5.6-sol"
                             for row in data["leaderboard"]), 2)


class RetainedLeanTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).parent / ".general-scratch" / uuid.uuid4().hex
        self.directory.mkdir(parents=True)
        self.dataset = ROOT / "paper/data/nl2post_safe.json"
        self.index = ROOT / "benchmarks/lean/leaderboard.json"
        self.repo = "microsoft/neuro-formal-verification"

    def tearDown(self):
        shutil.rmtree(self.directory)

    def fixture(self):
        index = json.loads(self.index.read_bytes())
        index["runs"] = index["runs"][:1]
        run_id = index["runs"][0]["run_id"]
        directory = self.directory / "runs" / run_id
        shutil.copytree(self.index.parent / "runs" / run_id, directory, dirs_exist_ok=True)
        path = self.directory / "leaderboard.json"
        path.write_text(json.dumps(index), encoding="utf-8")
        return path, directory

    def repin(self, index_path, directory, name, content):
        (directory / name).write_bytes(content)
        manifest = json.loads((directory / "manifest.json").read_bytes())
        binding = manifest["files"][name]
        binding["sha256"] = hashlib.sha256(content).hexdigest()
        if name.endswith(".gz"):
            binding["uncompressed_sha256"] = hashlib.sha256(gzip.decompress(content)).hexdigest()
        raw = json.dumps(manifest).encode()
        (directory / "manifest.json").write_bytes(raw)
        index = json.loads(index_path.read_bytes())
        index["runs"][0]["manifest_sha256"] = hashlib.sha256(raw).hexdigest()
        index_path.write_text(json.dumps(index), encoding="utf-8")

    def test_retained_ordered_runs_recompute_scores_and_keep_pipeline_distinct(self):
        rows = retained_lean.load_runs(self.index, self.dataset, self.repo)
        self.assertEqual([row["matched"] for row in rows], [168, 143])
        self.assertEqual([row["decisive"] for row in rows], [186, 159])
        self.assertEqual([row["elapsed_seconds"] for row in rows], [8018, 10891])
        self.assertAlmostEqual(rows[0]["f1"], 2 * 168 / (206 + 186))
        self.assertAlmostEqual(rows[0]["estimated_cost_usd"], 160.1206424)
        self.assertAlmostEqual(rows[1]["estimated_cost_usd"], 130.720996)
        for row in rows:
            self.assertEqual(row["tool"], "nfv-core")
            self.assertEqual(row["pipeline"], "core-ordered")
            self.assertIn("not a fresh proof replay", row["evidence_validation"])
            self.assertNotIn("/tree/dev/", row["statistics_url"])
        with patch.object(benchmark, "archived_statistics", return_value=([], {}, [], set(), [])), \
                patch.object(benchmark, "write_card") as card, \
                patch.object(benchmark, "audit", side_effect=AssertionError("No inference")):
            leaderboard.build_site(None, self.repo, self.dataset, self.directory / "site")
        data = json.loads((self.directory / "site/leaderboard.json").read_bytes())
        self.assertEqual(len(data["leaderboard"]), 2)
        card.assert_called_once()
        html = (self.directory / "site/index.html").read_text(encoding="utf-8")
        self.assertIn("Core runner", html)
        self.assertIn("not newly replayed proofs", html)

    def test_modified_files_or_missing_registered_runs_fail_closed(self):
        path, directory = self.fixture()
        config = directory / "config.json"
        config.write_bytes(config.read_bytes() + b"\n")
        with self.assertRaisesRegex(Abstain, "checksum mismatch"):
            retained_lean.load_runs(path, self.dataset, self.repo)
        config.unlink()
        with self.assertRaises(FileNotFoundError):
            retained_lean.load_runs(path, self.dataset, self.repo)

    def test_rebound_manifest_cannot_admit_independent_sweep_or_changed_proofs(self):
        path, directory = self.fixture()
        original = gzip.decompress((directory / "results.jsonl.gz").read_bytes())
        mutations = [
            lambda record: record.update(freeze_hash="0" * 64),
            lambda record: record.update(final_lean=record["final_lean"].replace(
                "theorem nfv_proof : nfv_goal", "theorem nfv_proof : True")),
            lambda record: record["attempt_log"][-1]["verification"]["transcript"][-1]["verifier"].update(
                outcome="error"),
            lambda record: record["attempt_log"][-1]["verification"]["transcript"][-1]["verifier"].update(
                axioms=["sorryAx"]),
            lambda record: record.update(prediction="abstain"),
            lambda record: record.update(entry_id="missing-entry"),
        ]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                records = [json.loads(line) for line in original.splitlines()]
                record = next(record for record in records if record["prediction"] == "correct")
                mutate(record)
                raw = b"\n".join(json.dumps(record).encode() for record in records)
                self.repin(path, directory, "results.jsonl.gz", gzip.compress(raw))
                with self.assertRaises(Abstain):
                    retained_lean.load_runs(path, self.dataset, self.repo)
        config = json.loads((directory / "config.json").read_bytes())
        config["phase"] = "refute"
        self.repin(path, directory, "config.json", json.dumps(config).encode())
        with self.assertRaisesRegex(Abstain, "complete ordered run"):
            retained_lean.load_runs(path, self.dataset, self.repo)


if __name__ == "__main__":
    unittest.main()
