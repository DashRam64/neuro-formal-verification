# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Static, inference-free publication of accepted benchmark statistics."""

from __future__ import annotations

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
    if run.get("tool", "nfv") != "nfv" or run.get("backend", "dafny") != "dafny":
        raise Abstain("Leaderboard tool/backend has no supported evidence checker")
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
    if set(matrix) != set(bench.LABELS) or set(predictions) != set(bench.PREDICTIONS):
        raise Abstain("Leaderboard counts have unknown or missing labels")
    for cells in matrix.values():
        if (set(cells) != set(bench.PREDICTIONS)
                or any(type(value) is not int or value < 0 for value in cells.values())):
            raise Abstain("Leaderboard confusion counts must be nonnegative integers")
    if (any(type(value) is not int or value < 0 for value in predictions.values())
            or sum(predictions.values()) != total
            or any(predictions[label] != sum(cells[label] for cells in matrix.values())
                   for label in bench.PREDICTIONS)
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
    if (type(evaluated) is not int or not decisive <= evaluated <= total
            or type(summary["not_evaluated"]) is not int
            or summary["not_evaluated"] != total - evaluated
            or type(summary["completed"]) is not bool
            or not isinstance(summary["errors"], list)
            or (summary["completed"] and (evaluated != total or summary["errors"]))):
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


def leaderboard_data(records, repo, dataset_hash):
    repo = repository(repo)
    for summary, url in records:
        validate_record(summary, url, repo, dataset_hash)
    history = bench.selected_records(records)
    full = bench.completed_full_records(records)
    configurations = {}
    for record in full:
        run = record[0]["run"]
        if run["model"] not in MODELS:
            continue
        key = (run.get("tool", "nfv"), run.get("backend", "dafny"),
               run["model"], run["dataset_sha256"])
        configurations.setdefault(key, record)
    ranked = sorted(configurations.values(),
                    key=lambda item: (-f1_score(item[0]), -item[0]["coverage"],
                                      -bench.utc_date(item[0]["publication_run_created_at"]).timestamp(),
                                      -int(item[0]["run"]["run_id"])))

    def public(record):
        summary, url = record
        run = summary["run"]
        credits = summary.get("ai_credits")
        amount = credits["total"] if credits is not None else None
        return {**{key: value for key, value in summary.items() if key != "rows"},
                "recall": summary["accuracy"], "precision": summary["answered_accuracy"],
                "f1": f1_score(summary), "estimated_cost_usd": amount / 100 if amount is not None else None,
                "statistics_url": url,
                "tool": run.get("tool", "nfv"), "backend": run.get("backend", "dafny"),
                "run_url": f"https://github.com/{repo}/actions/runs/{summary['run']['run_id']}",
                "labels": {"verified": summary["predictions"]["correct"],
                           "refuted": summary["predictions"]["incorrect"],
                           "abstain": summary["predictions"]["abstain"]}}

    return {"schema": 1, "repository": repo, "dataset_sha256": dataset_hash, "models": list(MODELS),
            "track": "native-dafny-model-conditional",
            "selection": "Latest completed full run per tool, backend and model; not best-of.",
            "ranking": "F1 (recall = agreement; precision = decisive accuracy), then coverage, then recency.",
            "cost_conversion": {"ai_credits_per_usd": 100},
            "latest": public(full[0]) if full else None,
            "leaderboard": [public(record) for record in ranked],
            "history": [public(record) for record in history]}


def render_site(data):
    repo = data["repository"]
    home = f"https://github.com/{repo}"
    guide = home + "/blob/dev/paper/LEADERBOARD.md"

    def link(url, label):
        return f'<a href="{escape(url, quote=True)}">{escape(str(label))}</a>'

    def table(rows, ranked=False):
        headers = (["Rank"] if ranked else []) + [
            "Date (UTC) / statistics", "Tool / backend / model", "NFV commit / budgets", "Status",
            "F1", "Recall (agreement)", "Precision (decisive accuracy)",
            "Coverage", "Wall time", "Est. cost (USD)", "Run / evidence"]
        body = []
        for index, row in enumerate(rows, 1):
            run = row["run"]
            amount = row["estimated_cost_usd"]
            limits = escape(json.dumps(run["limits"], sort_keys=True, indent=2))
            revision = sha(run["release_sha"])
            cells = ([str(index)] if ranked else []) + [
                link(row["statistics_url"], bench.utc_date(row["publication_run_created_at"]).strftime("%Y-%m-%d %H:%M")),
                escape(row["tool"].upper() + " / " + row["backend"] + " / " + run["model"]),
                link(home + "/commit/" + revision, revision[:10])
                + f"<details><summary>Budgets</summary><pre>{limits}</pre></details>",
                "Complete" if row["completed"] else "PARTIAL / failed",
                bench.percentage(row["f1"]), bench.percentage(row["recall"]), bench.percentage(row["precision"]),
                bench.percentage(row["coverage"]), f"{row['elapsed_seconds'] / 60:.1f} min",
                "unavailable" if amount is None else f"${amount:.2f}",
                link(row["run_url"], "Actions")]
            if not row["completed"]:
                cells[-1] += "<details><summary>Failures</summary><ul>" + "".join(
                    f"<li>{escape(str(error))}</li>" for error in row["errors"]) + "</ul></details>"
            body.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
        return ('<div class="scroll"><table><thead><tr>'
                + "".join(f'<th scope="col">{escape(header)}</th>' for header in headers)
                + "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>")

    latest = data["latest"]
    latest_text = (f"Latest completed full run: "
                   + link(latest["statistics_url"], bench.utc_date(
                       latest["publication_run_created_at"]).strftime("%Y-%m-%d %H:%M UTC"))
                   + " / " + escape(latest["run"]["model"]) + ".") if latest else "No completed full run is archived yet."
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; base-uri 'none'; form-action 'none'">
<title>nfv-micro-bench leaderboard</title>
<style>
:root {{ color-scheme: light dark; font-family: system-ui, sans-serif; line-height: 1.5; }}
body {{ max-width: 1500px; margin: auto; padding: 1.5rem; }}
a {{ color: light-dark(#0969da, #79c0ff); }}
h1, h2 {{ line-height: 1.2; }}
nav a {{ margin-right: 1rem; }}
.notice {{ border-left: 4px solid #bf8700; padding: .5rem 1rem; }}
.scroll {{ overflow-x: auto; margin: 1rem 0 2rem; }}
table {{ border-collapse: collapse; width: 100%; font-size: .9rem; }}
th, td {{ text-align: left; vertical-align: top; border-bottom: 1px solid #8886; padding: .7rem; }}
th {{ white-space: nowrap; }}
pre {{ white-space: pre-wrap; min-width: 18rem; }}
code {{ overflow-wrap: anywhere; }}
summary {{ cursor: pointer; }}
</style></head><body>
<header><h1>nfv-micro-bench leaderboard</h1>
<p>206 Python programs, their docstrings and complete supplied postconditions.</p>
<nav>{link(home, "Repository")} <a href="#leaderboard">Leaderboard</a>
<a href="#history">Run history</a>
<a href="leaderboard.json">Download JSON</a></nav></header>
<main><p>{latest_text}</p>
<p class="notice"><strong>Prototype: native Dafny, model-conditional track.</strong>
NFV proofs and NFV refutations concern translated models under stated assumptions, not source-correctness proofs
or confirmed source bugs. Inherited correct/incorrect labels are not independently proved ground truth.
This track does not certify whole-file semantic equivalence or original-domain coverage.
Lean and independently submitted tool results require an approved checker before ranking.</p>
<section id="leaderboard"><h2>Leaderboard</h2>
<p>{escape(data["selection"])} Active models: {escape(", ".join(MODELS))}.
Other historical models remain in collapsed run history. Rankings use F1, then coverage and recency.
Different commits and budgets are disclosed, not controlled comparisons.
Pilots and partial/failed sweeps never enter the ranking or replace the latest full result.</p>
{table(data["leaderboard"], ranked=True) if data["leaderboard"] else "<p>No eligible full runs yet.</p>"}
</section><section id="metrics"><h2>How to read the results</h2>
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
{link(home + "/blob/dev/paper/DATA_PROVENANCE.md", "attribution")}.</p></section>
<section id="history"><details><summary>Run history (older runs and pilots)</summary>
<p>One selected attempt per run; a failed retry cannot downgrade a completed success.
Archived statistics persist, but Actions evidence artifacts expire. An expired evidence link is not fresh proof replay.
The site refreshes after the nightly Actions workflow completes, without rerunning inference.
Failures before statistics publication remain visible in {link(home + "/actions/workflows/nfv-micro-bench.yml", "Actions")}.</p>
{table(data["history"])}</details></section>
<section id="submit"><details><summary>Submit a new tool</summary>
<p>Interested in contributing a tool? The {link(guide, "public submission guide")}
describes the proposed process; no registration is needed to read it.</p>
<ol><li>Describe the tool: include its repository, license, immutable release/container digest, Dafny or Lean version,
model/configuration, resource limits and a reproducible adapter command.</li>
<li>Run the frozen 206-entry benchmark on your infrastructure, withholding inherited labels,
reference/mutant identities and pair information from inference. Return one
<code>verified</code>, <code>refuted</code> or <code>abstain</code> record per entry.</li>
<li>Attach a durable, checksummed evidence bundle with formal programs, proofs, exact source mappings,
all preconditions, witnesses, tool versions, logs, budgets and usage. Never include credentials.</li>
<li>Maintainers review the adapter and independently recheck evidence before adding a tool to a supported track.
Registration is not automatic execution, acceptance or a paid-run authorization.
There is currently no automatic external-tool ingestion or Lean leaderboard checker.</li></ol>
<p>Additional preconditions must be disclosed with a checked input-domain witness.
Original-domain and strengthened-domain submissions must be identified separately;
a restricted-domain verification is not a full-domain proof.
Every source line needs a mapping or explicit non-executable classification.
Mappings establish provenance, not semantic equivalence.
See the {link(guide, "submission protocol and artifact layout")}.</p></details></section></main>
<footer><p>Generated deterministically from validated, Actions-owned benchmark archives.
No inference, source execution or proof execution occurs during site generation.</p></footer>
</body></html>
"""


def build_site(api, repo, dataset, output):
    repo = repository(repo)
    dataset_hash = hashlib.sha256(Path(dataset).read_bytes()).hexdigest()
    _, _, records, _, _ = bench.archived_statistics(api, repo)
    data = leaderboard_data(records, repo, dataset_hash)
    if data["latest"] is None:
        raise Abstain("No completed full benchmark run is archived; refusing to replace the site")
    html = render_site(data)
    encoded = json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n"
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    bench.write_card(records, output / "benchmark.svg")
    (output / "index.html").write_text(html, encoding="utf-8", newline="\n")
    (output / "leaderboard.json").write_text(encoded, encoding="utf-8", newline="\n")
    (output / ".nojekyll").write_text("", encoding="utf-8")
