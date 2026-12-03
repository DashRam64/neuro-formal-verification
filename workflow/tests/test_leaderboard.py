# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import copy
from contextlib import redirect_stderr
import hashlib
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import shutil
import unittest
import uuid
from unittest.mock import Mock, patch

from nfv_workflow import benchmark, leaderboard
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
                       for label in (*benchmark.LABELS, "abstain")}
        decisive = predictions["correct"] + predictions["incorrect"]
        matched = matrix["correct"]["correct"] + matrix["incorrect"]["incorrect"]
        stamp = f"2026-11-{day:02}T03:00:00+00:00"
        summary = {
            "schema": 1,
            "run": {"repository": REPO, "run_id": str(run_id), "sweep_id": f"{run_id}-{attempt}",
                    "release_sha": RELEASE, "model": model,
                    "limits": {"syntax_rounds": 6, "proof_rounds": 10, "proof_rounds_verif": 5,
                               "num_refut": 5, "verifier_timeout": 60, "model_timeout": 240,
                               "entry_seconds": 1800, "minimize_assumptions": False},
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
        self.assertEqual(data["leaderboard"][0]["labels"],
                         {"verified": 100, "refuted": 80, "abstain": 26, "infrastructure_failure": 0})

    def test_settled_infrastructure_failures_are_visible_and_keep_the_full_denominator(self):
        summary, url = self.record()
        for cells in summary["matrix"].values():
            cells[benchmark.INFRASTRUCTURE] = 0
        summary["matrix"]["correct"]["abstain"] -= 1
        summary["matrix"]["correct"][benchmark.INFRASTRUCTURE] = 1
        summary["predictions"]["abstain"] -= 1
        summary["predictions"][benchmark.INFRASTRUCTURE] = 1
        summary.update(evaluated=205, attempted=206, infrastructure_failures=1)
        data = self.data([(summary, url)])
        self.assertEqual(data["leaderboard"][0]["infrastructure_failures"], 1)
        self.assertEqual(data["leaderboard"][0]["accuracy"], summary["matched"] / 206)
        self.assertIn("Infra failures", leaderboard.render_site(data))
        summary["attempted"] = 205
        with self.assertRaisesRegex(Abstain, "completion"):
            self.data([(summary, url)])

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

    def test_matched_budget_native_backends_keep_separate_model_configurations(self):
        dafny, dafny_url = self.record()
        lean, lean_url = self.record(124, day=14)
        lean["run"].update(backend="lean", evidence_protocol=benchmark.LEAN_EVIDENCE_PROTOCOL)
        lean["run"]["limits"].update(proof_rounds_verif=5, proof_rounds=10, num_refut=5)
        data = self.data([(dafny, dafny_url), (lean, lean_url)])
        self.assertEqual(len(data["leaderboard"]), 2)
        self.assertEqual({row["backend"] for row in data["leaderboard"]}, {"dafny", "lean"})
        self.assertNotIn("history", data)
        self.assertEqual(data["backends"], ["dafny", "lean"])
        html = leaderboard.render_site(data)
        self.assertIn('data-backend="lean"', html)
        self.assertIn("PR reviewer", html)

    def test_old_budget_run_is_ineligible_and_does_not_change_archived_evidence(self):
        dafny = self.record()
        old_lean, url = self.record(124, correct=95)
        old_lean["run"].update(backend="lean", evidence_protocol=benchmark.LEAN_EVIDENCE_PROTOCOL)
        old_lean["run"]["limits"] = {"proof_rounds": 2}
        self.assertEqual([row["backend"] for row in self.data([dafny, (old_lean, url)])["leaderboard"]],
                         ["dafny"])
        opus, opus_url = self.record(125, "claude-opus-5.5", correct=70)
        opus["run"].update(backend="lean", evidence_protocol=benchmark.LEAN_EVIDENCE_PROTOCOL)
        opus["run"]["limits"].update(proof_rounds_verif=5, proof_rounds=10, num_refut=5)
        rows = self.data([dafny, (old_lean, url), (opus, opus_url)])["leaderboard"]
        self.assertEqual([row["run"]["run_id"] for row in rows], ["123", "125"])
        self.assertEqual(old_lean["run"]["limits"], {"proof_rounds": 2})
        records = [dafny, (old_lean, url)]
        with patch.object(benchmark, "archived_statistics", return_value=([], {}, records, set(), [])), \
                patch.object(benchmark, "write_card") as card:
            leaderboard.build_site(None, REPO, self.dataset, self.directory / "site")
        self.assertEqual(card.call_args.args[0], [dafny])
        html = (self.directory / "site/index.html").read_text(encoding="utf-8")
        self.assertNotIn('<tr data-backend="lean">', html)

    def test_extended_lean_models_are_supplementary_below_unchanged_default_ranking(self):
        default = self.record()
        extended, url = self.record(124, "claude-opus-5.5", correct=90)
        extended["run"].update(backend="lean", evidence_protocol=benchmark.LEAN_EVIDENCE_PROTOCOL,
                               limits=copy.deepcopy(leaderboard.EXTENDED_REVIEW_BUDGETS))
        gpt, gpt_url = self.record(125, "gpt-5.6-sol", correct=85)
        gpt["run"].update(backend="lean", evidence_protocol=benchmark.LEAN_EVIDENCE_PROTOCOL,
                          limits=copy.deepcopy(leaderboard.EXTENDED_REVIEW_BUDGETS))
        original = copy.deepcopy(extended)
        data = self.data([default, (extended, url), (gpt, gpt_url)])
        self.assertEqual(data["leaderboard"], self.data([default])["leaderboard"])
        self.assertEqual([r["run"]["run_id"] for r in data["extended_leaderboard"]], ["124", "125"])
        html = leaderboard.render_site(data)
        self.assertLess(html.index("</section>", html.index('<section id="leaderboard"')),
                        html.index('id="extended-lean"'))
        self.assertIn("Supplementary Lean results", html)
        self.assertIn("Outside the official leaderboard", html)
        self.assertEqual(extended, original)
        for mutate in (lambda r: r["run"].update(model="gpt-6.2-sol"),
                       lambda r: r["run"].update(backend="dafny"),
                       lambda r: r["run"]["limits"].update(model_timeout=1199),
                       lambda r: r.update(completed=False, errors=["Interrupted"])):
            with self.subTest(mutation=mutate):
                rejected = copy.deepcopy(extended)
                mutate(rejected)
                self.assertEqual(self.data([(rejected, url)])["extended_leaderboard"], [])

    def test_extended_best_run_does_not_change_default_badge(self):
        default = self.record()
        extended, url = self.record(124, "claude-opus-5.5", day=14, correct=90)
        extended["run"].update(backend="lean", evidence_protocol=benchmark.LEAN_EVIDENCE_PROTOCOL,
                               limits=copy.deepcopy(leaderboard.EXTENDED_REVIEW_BUDGETS))
        partial = copy.deepcopy(extended)
        partial.update(completed=False, errors=["Interrupted"])
        records = [default, (extended, url), (partial, url)]
        with patch.object(benchmark, "archived_statistics", return_value=([], {}, records, set(), [])), \
                patch.object(benchmark, "write_card") as card:
            leaderboard.build_site(None, REPO, self.dataset, self.directory / "site")
        self.assertEqual(card.call_args.args[0], [default])
        data = json.loads((self.directory / "site/leaderboard.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data["extended_leaderboard"]), 1)

    def test_every_recorded_budget_must_match_for_both_backends(self):
        for backend in ("dafny", "lean"):
            for field in ("syntax_rounds", "proof_rounds", "proof_rounds_verif", "num_refut",
                          "verifier_timeout", "model_timeout", "entry_seconds", "minimize_assumptions"):
                for missing in (True, False):
                    with self.subTest(backend=backend, field=field, missing=missing):
                        summary, url = self.record()
                        summary["run"].update(backend=backend)
                        if backend == "lean":
                            summary["run"]["evidence_protocol"] = benchmark.LEAN_EVIDENCE_PROTOCOL
                        limits = summary["run"]["limits"]
                        if missing:
                            limits.pop(field)
                        else:
                            limits[field] = True if field == "minimize_assumptions" else limits[field] + 1
                        self.assertEqual(self.data([(summary, url)])["leaderboard"], [])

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
        summary["run"]["limits"]["<script>"] = "</pre><script>alert('budget')</script>"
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

    def test_publication_hold_filters_all_outputs_until_actual_merge_without_changing_archives(self):
        lean = self.record(124, day=14)
        lean[0]["run"].update(backend="lean", evidence_protocol=benchmark.LEAN_EVIDENCE_PROTOCOL)
        records = [self.record(), lean]
        original = copy.deepcopy(records)
        api = Mock()
        output = self.directory / "site"
        args = ["site", "--repository", REPO, "--dataset", str(self.dataset), "--out", str(output),
                "--hold-backend-until-merged", "lean=117"]
        with patch.object(benchmark, "GitHub", return_value=api), \
                patch.object(benchmark, "archived_statistics", return_value=([], {}, records, set(), [])), \
                patch.object(benchmark, "audit", side_effect=AssertionError("No inference")):
            for state, merged in (("open", False), ("closed", False), ("closed", True)):
                with self.subTest(state=state, merged=merged):
                    api.request.return_value = {"number": 117, "state": state, "merged": merged,
                                                "merge_commit_sha": RELEASE if merged else None}
                    self.assertEqual(benchmark.main(args), 0)
                    api.request.assert_called_with(f"repos/{REPO}/pulls/117")
                    data = json.loads((output / "leaderboard.json").read_bytes())
                    self.assertEqual([row["backend"] for row in data["leaderboard"]],
                                     ["lean", "dafny"] if merged else ["dafny"])
                    html = (output / "index.html").read_text(encoding="utf-8")
                    self.assertEqual('<tr data-backend="lean">' in html, merged)
                    self.assertIn('<tr data-backend="dafny">', html)
                    card = (output / "benchmark.svg").read_text(encoding="utf-8")
                    self.assertIn(f"| {'lean' if merged else 'dafny'} |", card)
                    self.assertEqual(records, original)

    def test_invalid_or_inaccessible_hold_status_never_replaces_existing_site(self):
        output = self.directory / "site"
        output.mkdir()
        (output / "index.html").write_text("last deployment")
        api = Mock()
        for response in (None, {}, {"number": 118, "merged": True, "state": "closed"},
                         {"number": 117, "merged": "true", "state": "closed"},
                         {"number": 117, "merged": True, "state": "open"},
                         {"number": 117, "merged": True, "state": "closed",
                          "merge_commit_sha": None}):
            with self.subTest(response=response), \
                    patch.object(benchmark, "archived_statistics",
                                 return_value=([], {}, [self.record()], set(), [])):
                api.request.return_value = response
                with self.assertRaises(Abstain):
                    leaderboard.build_site(api, REPO, self.dataset, output, holds=["lean=117"])
                self.assertEqual((output / "index.html").read_text(), "last deployment")
        for hold in ("lean=0", "lean=117/x", "cbmc=117", "lean", "lean=01"):
            with self.subTest(hold=hold), self.assertRaisesRegex(Abstain, "Publication hold"):
                leaderboard.publication_records(api, REPO, [], [hold])
        api.request.side_effect = Abstain("GitHub API HTTP 403")
        with patch.object(benchmark, "GitHub", return_value=api), \
                patch.object(benchmark, "archived_statistics",
                             return_value=([], {}, [self.record()], set(), [])), \
                redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(benchmark.main(
                ["site", "--repository", REPO, "--dataset", str(self.dataset), "--out", str(output),
                 "--hold-backend-until-merged", "lean=117"]), 1)
        self.assertIn("GitHub API HTTP 403", errors.getvalue())
        self.assertEqual((output / "index.html").read_text(), "last deployment")

    def test_production_site_uses_native_archive_without_local_development_bundles(self):
        repo = "microsoft/neuro-formal-verification"
        summary, _ = self.record()
        summary["run"].update(repository=repo, backend="lean",
                              evidence_protocol=benchmark.LEAN_EVIDENCE_PROTOCOL)
        summary["run"]["limits"].update(proof_rounds_verif=5, proof_rounds=10, num_refut=5)
        url = f"https://github.com/{repo}/discussions/1#discussioncomment-123"
        records = [(summary, url)]
        with patch.object(benchmark, "archived_statistics", return_value=([], {}, records, set(), [])), \
                patch.object(benchmark, "write_card"), \
                patch.object(benchmark, "audit", side_effect=AssertionError("No inference")):
            leaderboard.build_site(None, repo, self.dataset, self.directory / "site")
        data = json.loads((self.directory / "site/leaderboard.json").read_bytes())
        self.assertEqual(len(data["leaderboard"]), 1)
        self.assertEqual(data["leaderboard"][0]["backend"], "lean")
        self.assertEqual(data["track"], "native-pr-review-model-conditional")
        html = (self.directory / "site/index.html").read_text(encoding="utf-8")
        self.assertIn('id="filter-lean"', html)
        self.assertNotIn("NFV-CORE", html)


if __name__ == "__main__":
    unittest.main()
