# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Static, inference-free publication of accepted benchmark statistics."""

from __future__ import annotations

from dataclasses import asdict
import hashlib
from html import escape
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from . import benchmark as bench
from .github import Abstain, repository, sha


MODELS = ("gpt-5.6-sol", "gpt-6.2-sol", "claude-opus-5.5")
REVIEW_BUDGETS = asdict(bench.Limits(minimize_assumptions=False))
EXTENDED_REVIEW_BUDGETS = {
    **REVIEW_BUDGETS, "syntax_rounds": 12, "proof_rounds_verif": 12, "proof_rounds": 12,
    "num_refut": 1, "verifier_timeout": 120, "model_timeout": 1200, "entry_seconds": 9000,
}


def f1_score(summary):
    precision, recall = summary["answered_accuracy"], summary["accuracy"]
    if precision is None or precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def validate_record(summary, url, repo, dataset_hash):
    run = summary["run"]
    if (run["repository"] != repo or run["dataset_sha256"] != dataset_hash
            or type(run["total"]) is not int or not 1 <= run["total"] <= bench.TOTAL
            or not re.fullmatch(r"[1-9]\d*", str(run["run_id"]))):
        raise Abstain("Leaderboard run does not match the frozen benchmark")
    bench.run_backend(run)
    sha(run["release_sha"])
    bench.publication_attempt(summary)
    bench.utc_date(summary["publication_run_created_at"])
    if not isinstance(run["model"], str) or not run["model"].strip():
        raise Abstain("Leaderboard model is missing")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != "github.com"
            or not re.fullmatch("/" + re.escape(repo) + r"/discussions/[1-9]\d*", parsed.path)
            or parsed.query):
        raise Abstain("Leaderboard statistics link is not a repository Discussion")
    total = run["total"]
    matrix, predictions = summary["matrix"], summary["predictions"]
    labels = set(predictions)
    if (set(matrix) != set(bench.LABELS)
            or labels not in (set(bench.PREDICTIONS), set(bench.PREDICTIONS) - {bench.INFRASTRUCTURE})):
        raise Abstain("Leaderboard counts have unknown or missing labels")
    for cells in matrix.values():
        if (set(cells) != labels
                or any(type(value) is not int or value < 0 for value in cells.values())):
            raise Abstain("Leaderboard confusion counts must be nonnegative integers")
    if (any(type(value) is not int or value < 0 for value in predictions.values())
            or sum(predictions.values()) != total
            or any(predictions[label] != sum(cells[label] for cells in matrix.values())
                   for label in labels)
            or (total == bench.TOTAL and any(sum(cells.values()) != 103 for cells in matrix.values()))):
        raise Abstain("Leaderboard counts disagree with the benchmark denominator")
    decisive = predictions["correct"] + predictions["incorrect"]
    matched = sum(matrix[label][label] for label in bench.LABELS)
    for field, expected in (("matched", matched), ("decisive", decisive)):
        if type(summary[field]) is not int or summary[field] != expected:
            raise Abstain("Leaderboard totals disagree with confusion counts")
    for field, expected in (("accuracy", matched / total), ("coverage", decisive / total),
                            ("answered_accuracy", matched / decisive if decisive else None)):
        value = summary[field]
        if expected is None:
            valid = value is None
        else:
            valid = (type(value) in (int, float) and math.isfinite(value)
                     and math.isclose(value, expected, rel_tol=0, abs_tol=1e-12))
        if not valid:
            raise Abstain("Leaderboard metrics disagree with confusion counts")
    evaluated = summary["evaluated"]
    infrastructure = summary.get("infrastructure_failures", 0)
    attempted = summary.get("attempted", evaluated)
    if (type(evaluated) is not int or not decisive <= evaluated <= total
            or type(infrastructure) is not int or infrastructure < 0
            or infrastructure != predictions.get(bench.INFRASTRUCTURE, 0)
            or type(attempted) is not int or attempted != evaluated + infrastructure or attempted > total
            or type(summary["not_evaluated"]) is not int
            or summary["not_evaluated"] != total - attempted
            or type(summary["completed"]) is not bool
            or not isinstance(summary["errors"], list)
            or (summary["completed"] and (attempted != total or summary["errors"]))):
        raise Abstain("Leaderboard completion metadata is inconsistent")
    elapsed = summary["elapsed_seconds"]
    if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0:
        raise Abstain("Leaderboard elapsed time must be finite and nonnegative")
    credits = summary.get("ai_credits")
    if credits is not None:
        amount = credits["total"]
        if amount is not None and (type(amount) not in (int, float)
                                   or not math.isfinite(amount) or amount < 0):
            raise Abstain("Leaderboard AI credits must be finite and nonnegative")
    if not isinstance(run["limits"], dict):
        raise Abstain("Leaderboard resource limits are missing")


def eligible_budgets(run, budgets=REVIEW_BUDGETS):
    return all(type(run["limits"].get(field)) is type(value) and run["limits"][field] == value
               for field, value in budgets.items())


def leaderboard_data(records, repo, dataset_hash):
    repo = repository(repo)
    for summary, url in records:
        validate_record(summary, url, repo, dataset_hash)
    full = [record for record in records if record[0]["completed"] is True
            and record[0]["run"]["total"] == bench.TOTAL
            and record[0].get("attempted", record[0]["evaluated"]) == bench.TOTAL
            and not record[0]["errors"]]
    full.sort(key=lambda item: (-f1_score(item[0]), -item[0]["coverage"],
                               -bench.utc_date(item[0]["publication_run_created_at"]).timestamp(),
                               -int(item[0]["run"]["run_id"]), -bench.publication_attempt(item[0])))
    configurations, extended = {}, {}
    for record in full:
        run = record[0]["run"]
        if run["model"] not in MODELS:
            continue
        key = (run.get("tool", "nfv"), run.get("backend", "dafny"),
               run["model"], run["dataset_sha256"])
        if (run["model"] in ("claude-opus-5.5", "gpt-5.6-sol") and bench.run_backend(run) == "lean"
                and eligible_budgets(run, EXTENDED_REVIEW_BUDGETS)):
            extended.setdefault(key, record)
        if not eligible_budgets(run):
            continue
        configurations.setdefault(key, record)
    ranked = list(configurations.values())

    def public(record):
        summary, url = record
        run = summary["run"]
        credits = summary.get("ai_credits")
        amount = credits["total"] if credits is not None else None
        return {**{key: value for key, value in summary.items() if key != "rows"},
                "recall": summary["accuracy"], "precision": summary["answered_accuracy"],
                "f1": f1_score(summary), "estimated_cost_usd": amount / 100 if amount is not None else None,
                "statistics_url": url,
                "pipeline": "pr-review",
                "evidence_validation": "Native PR-review verdicts revalidated; infrastructure failures recorded separately",
                "tool": run.get("tool", "nfv"), "backend": run.get("backend", "dafny"),
                "run_url": f"https://github.com/{repo}/actions/runs/{summary['run']['run_id']}",
                "labels": {"verified": summary["predictions"]["correct"],
                           "refuted": summary["predictions"]["incorrect"],
                           "abstain": summary["predictions"]["abstain"],
                           "infrastructure_failure": summary.get("infrastructure_failures", 0)}}

    return {"schema": 1, "repository": repo, "dataset_sha256": dataset_hash, "models": list(MODELS),
            "track": "native-pr-review-model-conditional",
            "backends": list(bench.BACKENDS),
            "review_budgets": REVIEW_BUDGETS,
            "extended_review_budgets": EXTENDED_REVIEW_BUDGETS,
            "extended_leaderboard": [public(record) for record in extended.values()],
            "selection": "Best historical completed full PR-reviewer run per tool, backend and model "
                         "with matching repair and time budgets, selected by F1.",
            "ranking": "F1 (recall = agreement; precision = decisive accuracy), then coverage, then recency.",
            "cost_conversion": {"ai_credits_per_usd": 100},
            "leaderboard": [public(record) for record in ranked]}


def render_site(data):
    repo = data["repository"]
    home = f"https://github.com/{repo}"

    def link(url, label):
        return f'<a href="{escape(url, quote=True)}">{escape(str(label))}</a>'

    def table(rows):
        headers = ["Rank", "System / model", "Backend", "F1", "Recall\n(agreement)",
                   "Precision\n(decisive accuracy)", "Infra failures", "Est. cost", "Evidence"]
        body = []
        for index, row in enumerate(rows, 1):
            run = row["run"]
            amount = row["estimated_cost_usd"]
            limits = escape(json.dumps(run["limits"], sort_keys=True, indent=2))
            revision = sha(run["release_sha"])
            cells = [
                f'<span class="rank">{index:02}</span>',
                f'<strong>{escape(run["model"])}</strong><span class="system">{escape(row["tool"].upper())}'
                ' <span aria-hidden="true">&middot;</span> PR reviewer</span>',
                f'<span class="badge {row["backend"]}">{escape(row["backend"].title())}</span>',
                f'<strong class="score">{bench.percentage(row["f1"])}</strong>'
                f'<span class="scorebar" aria-hidden="true"><span style="width:{row["f1"] * 100:.2f}%"></span></span>',
                bench.percentage(row["recall"]), bench.percentage(row["precision"]),
                str(row.get("infrastructure_failures", 0)),
                "unavailable" if amount is None else f"${amount:.2f}",
                '<details class="evidence"><summary>Details</summary><div class="evidence-body">'
                + link(row["statistics_url"], "Statistics / artifacts") + " &middot; "
                + link(row["run_url"], "Actions run")
                + "<p>" + bench.utc_date(row["publication_run_created_at"]).strftime("%Y-%m-%d %H:%M UTC")
                + " &middot; NFV " + link(home + "/commit/" + revision, revision[:10]) + "</p>"
                + f'<p>Coverage: {bench.percentage(row["coverage"])} &middot; '
                f'Elapsed: {row["elapsed_seconds"] / 60:.1f} min</p>'
                + f'<p>{escape(row["evidence_validation"])}</p>'
                + f"<pre>{limits}</pre></div></details>"]
            body.append(f'<tr data-backend="{row["backend"]}">'
                        + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
        return ('<div class="scroll"><table><thead><tr>'
                + "".join('<th scope="col">' + escape(header).replace("\n", "<br>") + "</th>"
                          for header in headers)
                + "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>")

    extended = data.get("extended_leaderboard", [])
    extended_board = ""
    if extended:
        extended_board = (
            '<section id="extended-lean" class="board"><div class="board-head">'
            '<h2>Supplementary Lean results &mdash; extended budget</h2>'
            '<span class="pill">Outside the official leaderboard</span></div>'
            '<p class="board-description">Separate higher-budget Opus 5.5 and GPT-5.6 results; not part of the '
            'official matched-budget leaderboard above. Twelve draft repairs, twelve verification repairs, '
            'twelve refutation repairs for one witness; 120-second verifier calls, '
            '1,200-second model calls and 9,000 seconds per entry. '
            'Native PR-reviewer evidence, not an imported core-runner experiment.</p>'
            + table(extended) + '</section><p class="note">The larger allowance is not a monetary '
            'cap. Expand Details for recorded limits and provenance.</p>')

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; base-uri 'none'; form-action 'none'">
<title>nfv-micro-bench leaderboard</title>
<style>
:root {{ color-scheme: light; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
line-height: 1.6; color: #172033; background: #f7f8fb; font-synthesis: none; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; }}
a {{ color: #3853c8; text-underline-offset: 3px; }}
a:hover {{ color: #182b83; }}
.topbar {{ background: white; border-bottom: 1px solid #e4e7ef; }}
nav {{ max-width: 1200px; padding: 18px 28px; margin: auto; display: flex; align-items: center;
gap: 24px; flex-wrap: wrap; font-size: .88rem; }}
nav .brand {{ margin-right: auto; color: #172033; font-weight: 750; text-decoration: none; }}
main, footer {{ max-width: 1200px; margin: auto; padding: 0 28px; }}
.hero {{ text-align: center; padding: 65px 0 38px; }}
.eyebrow {{ color: #5865bd; font-size: .74rem; font-weight: 750; letter-spacing: .16em; text-transform: uppercase; }}
h1 {{ font-size: clamp(2.5rem, 6vw, 4rem); line-height: 1.12; letter-spacing: -.05em; margin: 12px 0 18px; }}
h1 span {{ color: #5263ce; }}
.hero p {{ color: #667085; max-width: 660px; margin: 0 auto 24px; font-size: 1.08rem; }}
.hero-links {{ display: flex; justify-content: center; flex-wrap: wrap; gap: 10px; }}
.button {{ display: inline-block; border: 1px solid #dfe3ed; border-radius: 7px; padding: 7px 17px;
background: white; font-size: .86rem; font-weight: 600; text-decoration: none; color: #344054; }}
.button.primary {{ background: #263caa; border-color: #263caa; color: white; }}
.facts {{ display: flex; justify-content: center; flex-wrap: wrap; gap: 32px; margin: 28px 0 38px;
color: #667085; font-size: .82rem; }}
.facts strong {{ color: #263247; margin-right: 5px; }}
.board {{ background: white; border: 1px solid #e2e6ef; border-radius: 12px; box-shadow: 0 3px 14px #18223005; }}
.board-head {{ padding: 24px 25px 0; display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }}
h2 {{ font-size: 1.2rem; letter-spacing: -.02em; margin: 0; }}
.pill {{ font-size: .7rem; background: #eef1fc; color: #4653a9; border-radius: 20px; padding: 3px 10px; }}
.board-description {{ padding: 0 25px; color: #667085; font-size: .85rem; max-width: 900px; }}
.filters {{ display: flex; gap: 5px; border: 0; margin: 20px 25px 0; padding: 0; align-items: center; }}
.filters legend {{ position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }}
.filters input {{ position: absolute; opacity: 0; width: 1px; height: 1px; }}
.filters label {{ cursor: pointer; padding: 6px 16px; border-radius: 6px; color: #667085; font-size: .85rem; }}
.filters input:checked + label {{ color: #263caa; background: #edf0fc; font-weight: 650; }}
.filters input:focus-visible + label {{ outline: 2px solid #5263ce; }}
.board:has(#filter-dafny:checked) tr[data-backend="lean"],
.board:has(#filter-lean:checked) tr[data-backend="dafny"] {{ display: none; }}
.scroll {{ overflow-x: auto; margin-top: 16px; }}
table {{ border-collapse: collapse; width: 100%; font-size: .88rem; font-variant-numeric: tabular-nums; }}
th, td {{ text-align: left; border-bottom: 1px solid #edf0f5; padding: 18px 16px; vertical-align: middle; }}
th {{ background: #fafbfe; font-size: .72rem; color: #667085; font-weight: 650; white-space: nowrap; line-height: 1.6; }}
td:first-child, th:first-child {{ padding-left: 25px; }}
tbody tr:last-child td {{ border-bottom: none; }}
tbody tr:hover {{ background: #fafbff; }}
.rank {{ color: #98a2b3; font-weight: 600; }}
.system {{ display: block; font-size: .71rem; color: #7b8498; margin-top: 3px; white-space: nowrap; }}
.badge {{ border-radius: 5px; padding: 4px 9px; font-size: .72rem; font-weight: 650; }}
.badge.dafny {{ background: #edf1ff; color: #4a59ae; }}
.badge.lean {{ background: #eaf6f0; color: #28714c; }}
.score {{ color: #263caa; font-size: 1.05rem; }}
.scorebar {{ display: block; height: 3px; background: #edf0fa; border-radius: 3px; min-width: 70px; margin-top: 5px; }}
.scorebar span {{ display: block; height: 100%; background: #7d8ce4; border-radius: 3px; }}
summary {{ cursor: pointer; }}
.evidence summary {{ color: #5263b8; font-size: .8rem; }}
.evidence-body {{ min-width: 245px; max-width: 300px; font-size: .78rem; padding-top: 10px; }}
pre {{ white-space: pre-wrap; background: #f5f6fa; padding: 12px; border-radius: 6px; font-size: .72rem; }}
code {{ overflow-wrap: anywhere; font-size: .78rem; }}
.note {{ font-size: .8rem; color: #667085; margin: 18px 3px 30px; }}
.methodology {{ background: white; border: 1px solid #e2e6ef; border-radius: 10px; padding: 18px 23px; margin-bottom: 20px; }}
.methodology > summary {{ font-weight: 650; font-size: .9rem; }}
.methodology p {{ color: #667085; font-size: .85rem; }}
footer {{ padding-top: 16px; padding-bottom: 32px; color: #8991a1; font-size: .75rem; }}
@media (max-width: 650px) {{ main, footer {{ padding-left: 16px; padding-right: 16px; }}
nav {{ padding: 14px 16px; gap: 14px; }} .hero {{ padding-top: 40px; }}
.facts {{ gap: 16px; }} .board-head {{ padding: 18px 16px 0; }}
.board-description {{ padding: 0 16px; }} .filters {{ margin-left: 16px; }}
th, td {{ padding: 14px 12px; }} }}
</style></head><body>
<header class="topbar"><nav><a class="brand" href="#leaderboard">NFV / micro-bench</a>
{link(home, "GitHub")} {link("https://arxiv.org/abs/2608.21516", "Paper")}
<a href="#metrics">About the benchmark</a></nav></header>
<main><header class="hero"><span class="eyebrow">Neuro-formal verification benchmark</span>
<h1>nfv-micro-bench<br><span>Leaderboard</span></h1>
<p>How well can AI systems prove or refute program properties?
Python programs. Natural-language intent. Machine-checked model proofs.</p>
<div class="hero-links"><a class="button primary" href="#leaderboard">View results</a>
<a class="button" href="{home}/blob/dev/paper/README.md">Explore the dataset</a>
<a class="button" href="leaderboard.json">Download results</a></div>
<div class="facts"><span><strong>206</strong> Python programs</span>
<span><strong>Dafny + Lean</strong> proof backends</span>
<span><strong>Nightly</strong> refresh</span></div></header>
<section id="leaderboard" class="board"><div class="board-head"><h2>Matched-budget leaderboard</h2>
<span class="pill">Best historical &middot; F1</span></div>
<p class="board-description">{escape(data["selection"])} One result per configuration.
Rankings use F1, then coverage and recency. All entries use the full benchmark.</p>
<fieldset class="filters"><legend>Filter results by proof backend; ranks are global</legend>
<input type="radio" name="backend" id="filter-all" checked><label for="filter-all">All backends</label>
<input type="radio" name="backend" id="filter-dafny"><label for="filter-dafny">Dafny</label>
<input type="radio" name="backend" id="filter-lean"><label for="filter-lean">Lean</label></fieldset>
{table(data["leaderboard"]) if data["leaderboard"] else "<p>No eligible full runs yet.</p>"}</section>
<p class="note"><strong>Model-conditional results.</strong> NFV proofs and NFV refutations are not
proofs of source correctness or confirmed source bugs. Entries use the PR-reviewer pipeline;
matching budgets do not establish equivalent source modeling across commits or backends.
Expand Details for provenance.</p>
{extended_board}
<details id="metrics" class="methodology"><summary>About the benchmark &amp; scoring</summary>
<p>206 Python programs, their docstrings and complete supplied postconditions.
Inherited correct/incorrect labels are not independently proved ground truth.
This track does not certify whole-file semantic equivalence or original-domain coverage.</p>
<p><strong>Verified</strong>: accepted proof of the complete supplied property.
<strong>Refuted</strong>: accepted witnessed proof of its negation.
<strong>Abstain</strong>: neither accepted result, including unevaluated entries.</p>
<p><strong>Recall (agreement)</strong>: label-matching decisive results divided by all 206 entries.
<strong>Precision (decisive accuracy)</strong>: agreement among verified/refuted results (N/A when none).
<strong>F1</strong>: the harmonic mean of precision and recall, calculated as
<code>2 * precision * recall / (precision + recall)</code>; zero when no results agree or none are decisive.
These are benchmark-specific definitions, not per-class precision/recall.
<strong>Coverage</strong>: verified/refuted results divided by all entries.
Wall time includes worker queueing. Estimated USD cost converts recorded AI credits at
<strong>100 AIC = $1</strong>; it is not an invoice;
missing accounting is unavailable, not zero.</p>
<p>Dataset SHA-256: <code>{escape(data["dataset_sha256"])}</code>.
{link(home + "/blob/dev/paper/DATA_LICENSE.md", "Dataset license")} and
{link(home + "/blob/dev/paper/DATA_PROVENANCE.md", "attribution")}.</p>
<p>Best historical scores may come from older NFV versions. Pilots, incomplete runs and independent
verification/refutation sweeps are excluded. Only native Dafny/Lean PR-reviewer results are ranked;
core-runner experiments are not imported. The supplementary extended-budget Lean section is
explicitly outside the default budget and never displaces a default-budget result.
The matched-budget ranking requires both backends to record:
six syntax repairs, five verification repairs, ten refutation repairs across five witness candidates,
60 seconds per verifier call, 240 seconds per model call and 1,800 seconds per program,
with assumption minimization disabled. Missing or different budgets are ineligible;
all archived evidence is preserved.
New-tool submissions are not currently open.</p></details>
</main>
<footer><p>Generated deterministically from validated, Actions-owned benchmark archives.
The site refreshes after nightly Actions runs without additional inference.
Older runs and failures remain in {link(home + "/actions/workflows/nfv-micro-bench.yml", "Actions")},
not in the leaderboard. Evidence artifacts expire; a link is not fresh proof replay.
No inference, source execution or proof execution occurs during site generation.</p></footer>
</body></html>
"""


def publication_records(api, repo, records, holds):
    held = set()
    for hold in holds:
        match = re.fullmatch(r"(dafny|lean)=([1-9]\d*)", hold)
        if not match:
            raise Abstain("Publication hold must be BACKEND=PR_NUMBER (dafny or lean)")
        backend, number = match.groups()
        pr = api.request(f"repos/{repo}/pulls/{number}")
        if (not isinstance(pr, dict) or type(pr.get("number")) is not int
                or pr["number"] != int(number) or type(pr.get("merged")) is not bool
                or pr.get("state") not in ("open", "closed")
                or (pr["merged"] and pr["state"] != "closed")):
            raise Abstain("Invalid publication-hold pull request merge status")
        if pr["merged"]:
            sha(pr.get("merge_commit_sha"))
        else:
            held.add(backend)
    return [record for record in records if bench.run_backend(record[0]["run"]) not in held]


def build_site(api, repo, dataset, output, *, holds=()):
    repo = repository(repo)
    dataset_hash = hashlib.sha256(Path(dataset).read_bytes()).hexdigest()
    _, _, records, _, _ = bench.archived_statistics(api, repo)
    records = publication_records(api, repo, records, holds)
    data = leaderboard_data(records, repo, dataset_hash)
    if not data["leaderboard"]:
        raise Abstain("No completed full benchmark run is archived; refusing to replace the site")
    html = render_site(data)
    encoded = json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n"
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    bench.write_card([record for record in records if eligible_budgets(record[0]["run"])],
                     output / "benchmark.svg")
    (output / "index.html").write_text(html, encoding="utf-8", newline="\n")
    (output / "leaderboard.json").write_text(encoded, encoding="utf-8", newline="\n")
    (output / ".nojekyll").write_text("", encoding="utf-8")
