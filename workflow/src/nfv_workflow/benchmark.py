# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Maintainer-only, label-blinded evaluation of the shared PR audit engine."""

from __future__ import annotations

import argparse
import ast
import base64
from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
from html import escape
import json
import math
import os
from pathlib import Path
import random
import re
import sys
import time
import uuid

from .cli import audit, audit_limits, load, save
from .general import Limits, select_properties, validate_finding, validate_verification
from .github import Abstain, GitHub, repository, sha
from .outcomes import EXHAUSTED, INVALID, REFUTED, VERIFIED
from .outcomes import InfrastructureFailure
from .publish import text
from .source_context import function_catalog


TOTAL = 206
ENTRY_COUNTS = (5, TOTAL)
SHARD_SIZE = 8
LABELS = ("correct", "incorrect")
INFRASTRUCTURE = "infrastructure_failure"
PREDICTIONS = (*LABELS, "abstain", INFRASTRUCTURE)
CASE_ID = re.compile(r"case-[a-f0-9]{32}")
USAGE_FIELDS = ("api_calls", "input_tokens", "output_tokens", "nano_aiu")
DASHBOARD_TITLE = "Nightly nfv-micro-bench evaluation dashboard"
ARCHIVE_TITLE = "Nightly nfv-micro-bench evaluation archive"
BACKENDS = ("dafny", "lean")
LEAN_EVIDENCE_PROTOCOL = "native-lean-pr-review-v1"


def run_backend(run):
    backend = run.get("backend", "dafny")
    if run.get("tool", "nfv") != "nfv" or backend not in BACKENDS:
        raise Abstain("Unsupported benchmark tool/backend")
    if backend == "lean" and run.get("evidence_protocol") != LEAN_EVIDENCE_PROTOCOL:
        raise Abstain("Lean benchmarks require the native PR-review evidence protocol")
    return backend


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def make_case(entry, release, repo):
    """Capture source as text and select the supplied entry, not an easier claim."""
    source = entry["code"]
    definitions = [node for node in ast.parse(source).body
                   if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and node.name == entry["entry_point"]]
    if len(definitions) != 1:
        raise Abstain("Benchmark entry must identify one top-level function")
    postcondition = entry["postcondition"]
    assertion = ast.parse(postcondition).body
    if (not any(isinstance(node, ast.Assert) for node in assertion)
            or any(not isinstance(node, (ast.Import, ast.ImportFrom, ast.Assert)) for node in assertion)):
        raise Abstain("Benchmark property must contain the complete supplied assertions and import context")
    path = "subject.py"
    raw = source.encode("utf-8")
    quote = entry["docstring"] + "\n\nComplete supplied postcondition:\n" + postcondition
    bundle = {
        "identity": {"repository": repo, "number": 1, "source_kind": "benchmark",
                     "source_sha": release, "head_sha": release, "base_sha": release},
        "sources": {path: {"text": source, "blob_sha": hashlib.sha1(
            b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()}},
        "changed": {path: [definitions[0].lineno]},
        "signals": [{"id": "benchmark-specification", "text": quote}],
    }
    catalog = function_catalog(bundle)["functions"]
    if len(catalog) != 1:
        raise Abstain("Could not bind the benchmark entry to a captured function")
    proposal = {"function_id": catalog[0]["id"], "signal_id": "benchmark-specification",
                "quote": quote, "property": postcondition, "language": "python"}
    if len(select_properties([proposal], bundle)) != 1:
        raise Abstain("Benchmark specification did not select exactly one whole property")
    return {"id": "case-" + uuid.uuid4().hex, "bundle": bundle, "properties": [proposal]}


def shard_size(limits):
    size = min(SHARD_SIZE, 330 * 60 // (limits.entry_seconds + 3 * limits.verifier_timeout))
    if size < 1:
        raise Abstain("PR-review time limits exceed the benchmark worker's six-hour job budget")
    return size


def prepare(dataset, output, release, model, repo, run_id, attempt, limits=None, *, count=TOTAL,
            sample_seed="", backend="dafny", execution="actions"):
    if execution not in ("actions", "local"):
        raise Abstain("Unsupported benchmark execution location")
    release, repo = sha(release), repository(repo)
    if backend not in BACKENDS:
        raise Abstain("Benchmark backend must be dafny or lean")
    if type(count) is not int or count not in ENTRY_COUNTS:
        raise Abstain("Choose a five-entry pilot or the complete 206-entry benchmark")
    if (not isinstance(sample_seed, str) or (sample_seed and (
            count != 5 or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", sample_seed)))):
        raise Abstain("A sample seed is a 1..80 character identifier for five-entry pilots only")
    if (not isinstance(model, str) or not model.strip() or model != model.strip()
            or len(model) > 200 or any(ord(char) < 32 for char in model)):
        raise Abstain("Use an explicitly configured benchmark model")
    if not all(re.fullmatch(r"[1-9]\d*", str(value)) for value in (run_id, attempt)):
        raise Abstain("Expected positive Actions run and attempt IDs")
    limits = replace(limits or audit_limits(), minimize_assumptions=False)
    size = shard_size(limits)
    data = load(dataset)
    entries = data["entries"]
    if (data.get("total") != TOTAL or len(entries) != TOTAL
            or len({entry["entry_id"] for entry in entries}) != TOTAL
            or Counter(entry["label"] for entry in entries) != {"correct": 103, "incorrect": 103}):
        raise Abstain("Expected the frozen 206-entry, 103/103 nfv-micro-bench dataset")
    shards = math.ceil(count / size)
    run = {"repository": repo, "run_id": str(run_id), "sweep_id": f"{run_id}-{attempt}",
           "release_sha": release, "model": model, "limits": asdict(limits),
           "dataset_sha256": hashlib.sha256(Path(dataset).read_bytes()).hexdigest(),
           "tool": "nfv", "backend": backend,
           "started_at": now(), "total": count, "shards": shards, "billing": "personal-pat"}
    if execution == "local":
        run["execution"] = "local"
    from .inference_policy import inference_policy
    run["inference"] = inference_policy()
    if size != SHARD_SIZE:
        run["shard_size"] = size
    if backend == "lean":
        run["evidence_protocol"] = LEAN_EVIDENCE_PROTOCOL
    # Frozen dataset order alternates reference/mutant; do not expose that order.
    entries = list(entries)
    if sample_seed:
        # Rank identities, never labels, to repeat a label-blind sample across models.
        entries.sort(key=lambda entry: digest([sample_seed, entry["entry_id"]]))
        run["sample_seed"] = sample_seed
    else:
        random.SystemRandom().shuffle(entries)
    entries = entries[:count]
    output = Path(output)
    if output.exists():
        raise Abstain("Use a fresh benchmark preparation directory")
    manifest = {"schema": 1, "run": run, "cases": []}
    for shard in range(shards):
        cases = []
        for entry in entries[shard * size:(shard + 1) * size]:
            case = make_case(entry, release, repo)
            cases.append(case)
            manifest["cases"].append({"id": case["id"], "entry_id": entry["entry_id"],
                                      "label": entry["label"], "shard": shard,
                                      "input_sha256": digest(case)})
        save(output / "shards" / f"{shard}.json",
             {"schema": 1, "run": run, "shard": shard, "cases": cases})
    save(output / "manifest.json", manifest)
    return run


def prepared_cases(directory):
    directory = Path(directory)
    manifest = load(directory / "manifest.json")
    run = manifest["run"]
    run_backend(run)
    sha(run["release_sha"])
    repository(run["repository"])
    limits = Limits(**run["limits"])
    cases = manifest["cases"]
    total = run["total"]
    if type(total) is not int or total not in ENTRY_COUNTS:
        raise Abstain("Invalid benchmark entry count")
    size = run.get("shard_size", SHARD_SIZE)
    if type(size) is not int or size != shard_size(limits):
        raise Abstain("Benchmark shard size disagrees with its frozen time limits")
    shards = math.ceil(total / size)
    if (manifest.get("schema") != 1 or run["shards"] != shards
            or limits.minimize_assumptions is not False or len(cases) != total
            or len({case["id"] for case in cases}) != total
            or len({case["entry_id"] for case in cases}) != total
            or any(case["label"] not in LABELS for case in cases)
            or (total == TOTAL
                and Counter(case["label"] for case in cases) != {"correct": 103, "incorrect": 103})):
        raise Abstain("Invalid benchmark manifest")
    expected = {case["id"]: case for case in cases}
    inputs = {}
    for shard in range(shards):
        payload = load(directory / "shards" / f"{shard}.json")
        if (payload.get("schema") != 1 or payload["run"] != run or payload["shard"] != shard
                or len(payload["cases"]) != min(size, total - shard * size)):
            raise Abstain("Benchmark shard disagrees with its frozen run")
        for case in payload["cases"]:
            key = case["id"]
            if not isinstance(key, str) or not CASE_ID.fullmatch(key) or key not in expected or key in inputs:
                raise Abstain("Unknown or repeated benchmark case")
            if expected[key]["shard"] != shard or expected[key]["input_sha256"] != digest(case):
                raise Abstain("Benchmark input hash or shard changed")
            inputs[key] = case
    if set(inputs) != set(expected):
        raise Abstain("Prepared benchmark cases are incomplete")
    return manifest, inputs


def select(directory, shard, output, release, model, sweep, *, backend="dafny"):
    manifest, _ = prepared_cases(directory)
    run = manifest["run"]
    if (run["release_sha"], run["model"], run["sweep_id"], run_backend(run)) != (release, model, sweep, backend):
        raise Abstain("Benchmark source/model/sweep/backend changed after preparation")
    if type(shard) is not int or not 0 <= shard < run["shards"]:
        raise Abstain("Invalid benchmark shard")
    save(output, load(Path(directory) / "shards" / f"{shard}.json"))


def prediction(report, case, *, backend="dafny"):
    """Revalidate native acceptance; a failed verifier is never an incorrect label."""
    if report.get("completed") is not True or report["errors"]:
        raise Abstain("Benchmark audit did not complete")
    if backend not in BACKENDS or report.get("backend", "dafny") != backend or any(
            evidence.get("backend", "dafny") != backend
            for evidence in [*report["findings"], *report["verified"]]):
        raise Abstain("Benchmark evidence backend disagrees with the frozen run")
    bundle = case["bundle"]
    claims = select_properties(case["properties"], bundle)
    if (len(claims) != 1 or report["identity"] != bundle["identity"]
            or len(report["properties"]) != 1 or report["properties"][0]["id"] != claims[0]["id"]):
        raise Abstain("Benchmark audit changed its whole supplied property")
    status = report["properties"][0]["status"]
    findings, proofs = report["findings"], report["verified"]
    if status == VERIFIED:
        if len(proofs) != 1 or findings or proofs[0]["candidate"] != claims[0]:
            raise Abstain("Verification does not match the benchmark property")
        validate_verification(proofs[0], bundle)
        return "correct"
    if status == REFUTED:
        if len(findings) != 1 or proofs or findings[0]["candidate"] != claims[0]:
            raise Abstain("Refutation does not match the benchmark property")
        finding = findings[0]
        if (finding["retained_assumptions"] != list(range(len(finding["translation"]["assumptions"])))
                or (backend == "dafny" and "minimization" not in finding)
                or finding.get("minimization")):
            raise Abstain("Benchmark refutation unexpectedly minimized its assumptions")
        validate_finding(finding, bundle)
        return "incorrect"
    if status not in (EXHAUSTED, INVALID) or findings or proofs:
        raise Abstain("Unexpected benchmark audit outcome")
    return "abstain"


def validate_infrastructure_failure(directory, case, run):
    directory = Path(directory)
    failure = load(directory / "infrastructure-failure.json")
    if (failure.get("schema") != 1 or failure.get("kind") != "nfv-infrastructure-failure"
            or failure.get("case_id") != case["id"] or failure.get("input_sha256") != digest(case)
            or failure.get("backend") != run_backend(run)
            or failure.get("limits") != run["limits"]
            or failure.get("inference") != run.get("inference")
            or not isinstance(failure.get("diagnostic"), str) or not failure["diagnostic"].strip()
            or failure.get("error_type") not in ("InfrastructureFailure", "InferenceFailure", "ToolFailure")):
        raise Abstain("Invalid case-bound infrastructure failure evidence")
    report_path = directory / "report.json"
    report_hash = hashlib.sha256(report_path.read_bytes()).hexdigest() if report_path.exists() else None
    if report_hash != failure.get("report_sha256"):
        raise Abstain("Infrastructure failure report changed")
    if report_hash is not None:
        report = load(report_path)
        claims = select_properties(case["properties"], case["bundle"])
        failures = report.get("infrastructure_failures", [])
        if (report.get("completed") is not True or report["identity"] != case["bundle"]["identity"]
                or report.get("backend", "dafny") != run_backend(run)
                or report["limits"] != run["limits"] or report.get("inference") != run.get("inference")
                or report["properties"] or report["findings"] or report["verified"] or report["failures"]
                or len(failures) != 1 or failures[0]["id"] != claims[0]["id"]
                or failures[0]["kind"] not in ("inference", "verifier")
                or report["errors"] != [failures[0]["diagnostic"]]):
            raise Abstain("Infrastructure failure disagrees with the settled native report")
    return failure


def worker(payload_path, output):
    env = os.environ
    if (env.get("GITHUB_AW") != "true" or env.get("AWF_REFLECT_ENABLED") != "1"
            or not env.get("COPILOT_SDK_URI") or not env.get("COPILOT_CONNECTION_TOKEN")
            or not env.get("COPILOT_PROVIDER_BASE_URL") or not env.get("COPILOT_PROVIDER_TYPE")):
        raise Abstain("Benchmark inference requires the gh-aw AWF SDK runtime")
    if any(env.get(key) for key in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")):
        raise Abstain("Do not expose GitHub credentials to the benchmark driver")
    result = run_cases(payload_path, output)
    from .sandbox import submit
    submit(output, "benchmark_checkpoint", {})
    return result


def run_cases(payload_path, output):
    """Shared inference/checkpoint loop; Actions admission remains in worker()."""
    from .followups import Options

    env = os.environ
    payload = load(payload_path)
    run = payload["run"]
    backend = run_backend(run)
    limits = Limits(**run["limits"])
    from .inference_policy import inference_policy
    if run.get("inference") != inference_policy():
        raise Abstain("Benchmark inference settings changed after preparation")
    if limits.minimize_assumptions is not False or env.get("NFV_MODEL") != run["model"]:
        raise Abstain("Benchmark model or no-minimization policy changed")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    target = output / "results.json"
    with target.open("x", encoding="utf-8") as stream:
        json.dump({"schema": 1, "run": run, "shard": payload["shard"],
                   "completed": False, "rows": [], "errors": []}, stream)
    result = load(target)
    for case in payload["cases"]:
        if not CASE_ID.fullmatch(case["id"]):
            raise Abstain("Invalid benchmark case ID")
        directory = output / case["id"]
        save(directory / "input.json", case)
        save(directory / "bundle.json", case["bundle"])
        save(directory / "proposals.json", case["properties"])
        env.update(NFV_BUNDLE=str(directory / "bundle.json"), NFV_MODEL=run["model"], NFV_OUT=str(directory))
        started = time.monotonic()
        try:
            audit(directory / "proposals.json", limits, Options(False, False),
                  render_report=False, backend=backend)
            report = load(directory / "report.json")
            if report["limits"] != run["limits"]:
                raise Abstain("Benchmark audit did not use the frozen PR-review budgets")
            if report.get("inference") != run["inference"]:
                raise Abstain("Benchmark audit did not use the frozen inference settings")
            label = prediction(report, case, backend=backend)
            status = report["properties"][0]["status"]
        except InfrastructureFailure as exc:
            report_path = directory / "report.json"
            failure = {"schema": 1, "kind": "nfv-infrastructure-failure", "case_id": case["id"],
                       "input_sha256": digest(case), "backend": backend, "limits": run["limits"],
                       "inference": run["inference"], "error_type": type(exc).__name__,
                       "diagnostic": str(exc)[:3000],
                       "report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest()
                       if report_path.exists() else None}
            save(directory / "infrastructure-failure.json", failure)
            validate_infrastructure_failure(directory, case, run)
            label, status = INFRASTRUCTURE, "infrastructure failure"
            print(f"NFV infrastructure failure for {case['id']}: {exc}", file=sys.stderr, flush=True)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            result["errors"].append(f"{case['id']}: {exc}")
            save(target, result)
            raise
        row = {"id": case["id"], "prediction": label, "status": status,
               "elapsed_seconds": time.monotonic() - started}
        if label != INFRASTRUCTURE:
            entry = report["properties"][0]
            if entry.get("failure_kind") == "verifier_crash":
                row.update(failure_kind="verifier_crash", diagnostic=entry["diagnostic"])
        result["rows"].append(row)
        save(target, result)
        print(json.dumps({"event": "benchmark_case_completed", "id": case["id"],
                          "status": status}), flush=True)
    result["completed"] = True
    save(target, result)
    return result


def credit_usage(directory, shards):
    """Sum per-response proxy credits, never cumulative counters or cache snapshots."""
    artifacts = sorted(path for path in Path(directory).glob("*-usage") if path.is_dir())
    # download-artifact flattens a single match even with merge-multiple disabled.
    if any((Path(directory) / stage).is_dir() for stage in ("agent", "detection")):
        if artifacts:
            raise Abstain("Mixed flattened and named benchmark credit-accounting artifacts")
        artifacts = [Path(directory)]
    if len(artifacts) > shards:
        raise Abstain("Too many benchmark credit-accounting artifacts")
    values = {"inference": [], "threat_detection": []}
    complete = dict.fromkeys(values, len(artifacts) == shards)
    seen = set()
    for artifact in artifacts:
        for kind, stage in (("inference", "agent"), ("threat_detection", "detection")):
            path = artifact / stage / "token_usage.jsonl"
            if not path.is_file():
                complete[kind] = False
                continue
            if path.stat().st_size > 12_000_000:
                raise Abstain("Credit-accounting ledger exceeds 12 MB")
            lines = path.read_text(encoding="utf-8").splitlines()
            for line in lines:
                record = json.loads(line)
                key = record.get("request_id")
                if record.get("event") != "token_usage" or not isinstance(key, str) or not key or key in seen:
                    raise Abstain("Unknown or duplicate credit-accounting request")
                seen.add(key)
                value = record.get("ai_credits_this_response")
                if value is None:
                    complete[kind] = False
                elif type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                    raise Abstain("Invalid recorded AI-credit value")
                else:
                    values[kind].append(value)
    subtotals = {kind: math.fsum(amounts) for kind, amounts in values.items()}
    return {"source": "gh-aw per-response proxy usage ledgers",
            "shards_observed": len(artifacts), "shards_expected": shards,
            "complete": all(complete.values()),
            **{kind: subtotals[kind] if complete[kind] else None for kind in values},
            "total": math.fsum(subtotals.values()) if all(complete.values()) else None,
            "recorded_subtotal": math.fsum(subtotals.values())}


def account(summary_path, usage, output):
    summary = load(summary_path)
    updated = {**summary, "ai_credits": credit_usage(usage, summary["run"]["shards"])}
    save(Path(output) / "summary.json", updated)
    save(Path(output) / "accounting-source.json",
         {"run": summary["run"], "summary_sha256": hashlib.sha256(Path(summary_path).read_bytes()).hexdigest()})
    (Path(output) / "report.md").write_text(render(updated), encoding="utf-8", newline="\n")
    return updated


def summarize(prepared, evidence, output, workers_succeeded=True, usage_directory=None, *, fallback=None):
    manifest, inputs = prepared_cases(prepared)
    run = manifest["run"]
    total, shards = run["total"], run["shards"]
    expected = {case["id"]: case for case in manifest["cases"]}
    rows, seen_shards, errors = {}, set(), []
    if not workers_succeeded:
        errors.append("A worker workflow failed analysis, detection or its checkpoint handoff")
    usage = {field: 0 for field in USAGE_FIELDS}
    observed_usage = Counter()
    responses = 0
    paths = sorted(Path(evidence).rglob("results.json"))
    primary_count = len(paths)
    if fallback is not None:
        paths.extend(sorted(Path(fallback).glob("*-agent/sandbox/agent/logs/nfv-bench/results.json")))
    checkpoints, seen_backups, recovered = {}, set(), []
    for index, path in enumerate(paths):
        result = load(path)
        shard = result["shard"]
        if (result.get("schema") != 1 or result["run"] != run
                or type(shard) is not int or not 0 <= shard < shards):
            raise Abstain("Foreign or duplicate benchmark shard evidence")
        backup = index >= primary_count
        if backup:
            if shard in seen_backups:
                raise Abstain("Duplicate backup benchmark shard evidence")
            seen_backups.add(shard)
        if shard in seen_shards:
            if not backup:
                raise Abstain("Foreign or duplicate benchmark shard evidence")
            original_path, original = checkpoints[shard]
            if result != original:
                raise Abstain("Conflicting primary and backup benchmark checkpoints")
            for row in result["rows"]:
                names = ("input.json", "infrastructure-failure.json") if row["prediction"] == INFRASTRUCTURE else (
                    "input.json", "report.json")
                if (row["prediction"] == INFRASTRUCTURE
                        and load(path.parent / row["id"] / "infrastructure-failure.json").get("report_sha256")):
                    names += ("report.json",)
                for name in names:
                    if load(path.parent / row["id"] / name) != load(original_path.parent / row["id"] / name):
                        raise Abstain("Conflicting primary and backup benchmark audit evidence")
            continue
        seen_shards.add(shard)
        checkpoints[shard] = (path, result)
        if backup:
            recovered.append(shard)
        errors.extend(str(error)[:1000] for error in result["errors"])
        shard_ids = set()
        for row in result["rows"]:
            key = row["id"]
            if key not in expected or key in rows or expected[key]["shard"] != shard:
                raise Abstain("Unknown, duplicated or misplaced benchmark result")
            shard_ids.add(key)
            directory = path.parent / key
            if load(directory / "input.json") != inputs[key]:
                raise Abstain("Captured benchmark input changed")
            if row["prediction"] == INFRASTRUCTURE:
                validate_infrastructure_failure(directory, inputs[key], run)
                if row["status"] != "infrastructure failure":
                    raise Abstain("Infrastructure failure has a property-analysis status")
                rows[key] = {**expected[key], **row}
                continue
            report = load(directory / "report.json")
            if report["limits"] != run["limits"]:
                raise Abstain("Recorded audit budgets disagree with the frozen run")
            if report.get("inference") != run.get("inference"):
                raise Abstain("Recorded inference settings disagree with the frozen run")
            label = prediction(report, inputs[key], backend=run_backend(run))
            if row["prediction"] != label or row["status"] != report["properties"][0]["status"]:
                raise Abstain("Recorded prediction disagrees with native proof evidence")
            for field in ("failure_kind", "diagnostic"):
                if (row.get("failure_kind") == "verifier_crash"
                        or report["properties"][0].get("failure_kind") == "verifier_crash"):
                    if row.get(field) != report["properties"][0].get(field):
                        raise Abstain("Recorded verifier crash disagrees with native diagnostics")
            rows[key] = {**expected[key], **row}
        assigned = {key for key, case in expected.items() if case["shard"] == shard}
        if result.get("completed") is not True or shard_ids != assigned:
            errors.append(f"Shard {shard} is incomplete")
        for transcript in path.parent.rglob("model-transcript.json"):
            for response in load(transcript):
                responses += 1
                for field in USAGE_FIELDS:
                    value = response.get(field)
                    valid = type(value) is int and value >= 0
                    if field == "nano_aiu" and type(value) is float:
                        valid = math.isfinite(value) and value >= 0
                    if valid:
                        usage[field] += value
                        observed_usage[field] += 1
    for key, case in expected.items():
        if key not in rows:
            rows[key] = {**case, "prediction": "abstain", "status": "not evaluated"}
    for shard in sorted(set(range(shards)) - seen_shards):
        errors.append(f"Shard {shard} has no result checkpoint")
    matrix = {label: dict.fromkeys(PREDICTIONS, 0) for label in LABELS}
    for row in rows.values():
        matrix[row["label"]][row["prediction"]] += 1
    decisive = sum(row["prediction"] in LABELS for row in rows.values())
    matched = sum(row["prediction"] == row["label"] for row in rows.values())
    infrastructure = sum(row["prediction"] == INFRASTRUCTURE for row in rows.values())
    attempted = sum(row["status"] != "not evaluated" for row in rows.values())
    evaluated = attempted - infrastructure
    completed = attempted == total and len(seen_shards) == shards and not errors
    finished = now()
    elapsed = (datetime.fromisoformat(finished) - datetime.fromisoformat(run["started_at"])).total_seconds()
    summary = {"schema": 1, "run": run, "completed": completed, "finished_at": finished,
               "elapsed_seconds": elapsed,
               "evaluated": evaluated, "attempted": attempted, "infrastructure_failures": infrastructure,
               "not_evaluated": total - attempted,
               "predictions": {label: sum(row["prediction"] == label for row in rows.values())
                               for label in PREDICTIONS},
               "matrix": matrix, "matched": matched, "decisive": decisive,
               "accuracy": matched / total, "coverage": decisive / total,
               "answered_accuracy": matched / decisive if decisive else None,
               "abstention_reasons": dict(Counter(row["status"] for row in rows.values()
                                                   if row["prediction"] == "abstain")),
               "recorded_usage": {field: value if observed_usage[field] == responses else None
                                  for field, value in usage.items()} if responses else None,
               "recorded_responses": responses,
               "errors": errors, "rows": list(rows.values())}
    crashes = sum(row.get("failure_kind") == "verifier_crash" for row in rows.values())
    if crashes:
        summary["verifier_crashes"] = crashes
    if recovered:
        summary["recovered_shards"] = sorted(recovered)
    if usage_directory is not None:
        summary["ai_credits"] = credit_usage(usage_directory, run["shards"])
    output = Path(output)
    save(output / "summary.json", summary)
    (output / "report.md").write_text(render(summary), encoding="utf-8", newline="\n")
    return summary


def render(summary):
    run = summary["run"]
    total = run["total"]
    kind = "five-entry pilot" if total == 5 else "sweep"
    local = run.get("execution") == "local"
    url = f"https://github.com/{run['repository']}/actions/runs/{run['run_id']}"
    answered = summary["answered_accuracy"]
    lines = [f"<!-- nfv-micro-bench:{run['repository']}:{run['run_id']} -->",
             "# nfv-micro-bench " + ("five-entry pilot" if total == 5 else "local" if local else "nightly") + " statistics", "",
             (f"**Complete {kind}" + (" with infrastructure failures.**" if summary.get("infrastructure_failures")
                                      else ".**")) if summary["completed"]
             else f"**PARTIAL {kind}; interrupted or unevaluated entries remain.**",
             f"Attempted **{summary.get('attempted', summary['evaluated'])}/{total}** entries; "
             f"native outcomes **{summary['evaluated']}**, infrastructure failures "
             f"**{summary.get('infrastructure_failures', 0)}**. "
             + ("Evidence is retained in the local run directory." if local
                else f"[Run and evidence artifacts]({url})."), "",
             f"NFV `{text(run['release_sha'])}`; backend `{text(run.get('backend', 'dafny'))}`; "
             f"model `{text(run['model'])}`; personal PAT billing.",
             f"Dataset SHA-256: `{text(run['dataset_sha256'])}`.",
             f"Started: {text(run['started_at'])}; finished: {text(summary['finished_at'])}.", "",
             f"Elapsed wall time, including worker queueing: **{summary['elapsed_seconds']:.0f} seconds**.", "",
             "| Ground-truth label | Predicted correct | Predicted incorrect | Abstain / not evaluated | Infra failure |",
             "|---|---:|---:|---:|---:|"]
    for label in LABELS:
        cells = summary["matrix"][label]
        lines.append(f"| {label} | {cells['correct']} | {cells['incorrect']} | {cells['abstain']} | "
                     f"{cells.get(INFRASTRUCTURE, 0)} |")
    lines += ["", f"**Overall accuracy:** {summary['accuracy']:.2%} ({summary['matched']}/{total}).",
              f"**Coverage:** {summary['coverage']:.2%} ({summary['decisive']}/{total}).",
              "**Accuracy among decisive results:** " + ("N/A." if answered is None else f"{answered:.2%}."),
              "", "Verification proof -> correct; otherwise witnessed refutation proof -> incorrect; otherwise abstain.",
              "Infrastructure failures are terminal operational results, not formal verdicts or proof-search abstentions; "
              "they remain in the full denominator and do not prevent later entries from running.",
              "Repository-context collection, assumption/failure minimization, shorter-property generation and candidate-fix generation are disabled.",
              "This evaluates the shared PR classifier with supplied specifications, not PR intent extraction or the paper pipeline.",
              "Results concern translated models under stated assumptions, not confirmed source bugs or source-correctness proofs. "
              "Ground-truth labels are the original benchmark labels; disagreements require triage.", ""]
    if "publication_run_created_at" in summary:
        lines += [f"Actions run created (UTC): {text(summary['publication_run_created_at'])}.", ""]
    if total == 5:
        lines += ["Five-entry pilot only; this is not a full-dataset accuracy estimate.", ""]
    crashes = summary.get("verifier_crashes", 0)
    if crashes:
        lines += [f"**Isolated verifier crashes: {crashes}.** These entries count as abstentions, "
                  "not proofs or refutations; their diagnostics remain in the native evidence. "
                  "Other entries were allowed to continue.", ""]
    if run.get("continuation"):
        continuation = run["continuation"]
        source_url = (f"https://github.com/{run['repository']}/actions/runs/"
                      f"{continuation['source_run_id']}")
        lines += [f"Checkpoint continuation of [the original run]({source_url}): "
                  f"retains {continuation['reused']} completed entries and retries only "
                  f"{continuation['pending']} unfinished entries with the original reviewer "
                  "revision, model and budgets. Credits include both attempts; the original "
                  "run and its failures remain unchanged.", ""]
    if summary.get("recovered_shards"):
        lines += [f"Recovered **{len(summary['recovered_shards'])} shard checkpoints** from backup agent artifacts "
                  "without rerunning inference; the same native evidence checks apply.", ""]
    credits = summary.get("ai_credits")
    if credits is not None:
        def amount(value):
            return "unavailable" if value is None else f"{value:.5f}"

        lines += ["**Recorded AI credits (AIC; not an invoice):** "
                  f"total={amount(credits['total'])}; "
                  f"benchmark inference={amount(credits['inference'])}; "
                  f"threat detection={amount(credits['threat_detection'])}.",
                  "Source: gh-aw per-response proxy usage ledgers; cumulative counters and usage-cache snapshots are not summed.", ""]
        if not credits["complete"]:
            lines += [f"**Incomplete credit accounting:** {credits['shards_observed']}/{credits['shards_expected']} "
                      f"shard artifacts; recorded subtotal={amount(credits['recorded_subtotal'])} AIC. "
                      "Missing credits are unavailable, not zero.", ""]
    elif local:
        nano_aiu = (summary.get("recorded_usage") or {}).get("nano_aiu")
        amount = "unavailable" if nano_aiu is None else f"{nano_aiu / 1e9:.5f}"
        lines += [f"**Recorded inference AI credits (AIC; not an invoice):** {amount}.",
                  "Source: per-response Copilot SDK credit usage; missing values are unavailable, not zero.", ""]
    if summary["abstention_reasons"]:
        lines += ["| Abstention reason | Entries |", "|---|---:|"]
        lines += [f"| {text(reason)} | {count} |" for reason, count in sorted(summary["abstention_reasons"].items())]
    lines += ["", "**Verdict counts:** " + ", ".join(
        f"{label}={summary['predictions'].get(label, 0)}" for label in PREDICTIONS) + "."]
    if summary["errors"]:
        lines += ["", "**Operational failures:**"]
        lines += [f"- {text(error)}" for error in summary["errors"]]
    lines += ["", "**Recorded inference usage (not an invoice):** " + (
        ", ".join(f"{key}={value if value is not None else 'unavailable'}"
                  for key, value in summary["recorded_usage"].items())
        if summary["recorded_usage"] is not None else "unavailable."),
        f"Missing entries remain in the denominator of {total}. Runtime and usage may be incomplete after interruption."]
    return "\n".join(lines) + "\n"


def publication_target(api, repo, category):
    repo = repository(repo)
    if api.request(f"repos/{repo}").get("has_discussions") is not True:
        raise Abstain("Enable Discussions in the benchmark host before starting paid inference")
    owner, name = repo.split("/")
    data = api.graphql("""
      query($owner:String!,$name:String!){
        repository(owner:$owner,name:$name){
          id discussionCategories(first:100){nodes{id name}}
        }
      }""", {"owner": owner, "name": name})["repository"]
    matches = [item for item in data["discussionCategories"]["nodes"] if item["name"] == category]
    if len(matches) != 1:
        raise Abstain("Configure an existing NFV_DISCUSSION_CATEGORY before starting paid inference")
    return data["id"], matches[0]["id"]


def publication_pages(api, query, variables, field, root="repository"):
    rows, cursor = [], None
    for _ in range(100):
        page = api.graphql(query, {**variables, "cursor": cursor})[root][field]
        rows.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            return rows
        cursor = page["pageInfo"]["endCursor"]
    raise Abstain("Discussion pagination exhausted; refusing incomplete publication")


def actions_owned(item):
    author = item.get("author") or {}
    if (author.get("__typename") != "Bot"
            or author.get("login") not in ("github-actions", "github-actions[bot]")):
        raise Abstain("Benchmark marker belongs to a non-Actions author; refusing to overwrite")


def marked_item(items, marker):
    matches = [item for item in items if marker in item["body"].splitlines()]
    for item in matches:
        actions_owned(item)
    if len(matches) > 1:
        raise Abstain("Duplicate benchmark markers; refusing ambiguous publication")
    return matches[0] if matches else None


def create_discussion(api, repo_id, category_id, title, body):
    if len(body) > 60000:
        raise Abstain("Benchmark Discussion exceeds publication size budget")
    result = api.graphql("""
      mutation($repo:ID!,$category:ID!,$title:String!,$body:String!){
        createDiscussion(input:{repositoryId:$repo,categoryId:$category,title:$title,body:$body}){discussion{id url}}
      }""", {"repo": repo_id, "category": category_id, "title": title, "body": body})
    return result["createDiscussion"]["discussion"]


def discussion_comments(api, discussion_id):
    return publication_pages(api, """
      query($id:ID!,$cursor:String){
        node(id:$id){... on Discussion{
          comments(first:100,after:$cursor){
            nodes{id body url author{login __typename}}
            pageInfo{hasNextPage endCursor}
          }
        }}
      }""", {"id": discussion_id}, "comments", "node")


def append_comment(api, discussion_id, body):
    if len(body) > 60000:
        raise Abstain("Benchmark comment exceeds publication size budget")
    return api.graphql("""
      mutation($id:ID!,$body:String!){
        addDiscussionComment(input:{discussionId:$id,body:$body}){comment{id url}}
      }""", {"id": discussion_id, "body": body})["addDiscussionComment"]["comment"]


def utc_date(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise Abstain("Benchmark publication dates must include a timezone")
    return stamp.astimezone(timezone.utc)


def publication_attempt(summary):
    run = summary["run"]
    match = re.fullmatch(re.escape(str(run["run_id"])) + r"-([1-9]\d*)", run["sweep_id"])
    if match is None:
        raise Abstain("Invalid benchmark Actions run attempt")
    return int(match[1])


def statistics_marker(summary):
    publication_attempt(summary)
    # Rescoring saved evidence changes wall-clock timestamps, not its statistics.
    saved = {key: value for key, value in summary.items()
             if key not in ("rows", "finished_at", "elapsed_seconds")}
    fingerprint = digest(saved)
    run = summary["run"]
    return f"<!-- nfv-benchmark-attempt:{run['repository']}:{run['sweep_id']}:{fingerprint} -->"


def statistics_body(summary):
    saved = {key: value for key, value in summary.items() if key != "rows"}
    encoded = base64.b64encode(json.dumps(saved, sort_keys=True).encode()).decode("ascii")
    return (render(summary) + f"\nPublication attempt: `{summary['run']['sweep_id']}`.\n"
            + statistics_marker(summary) + f"\n<!-- nfv-benchmark-statistics:{encoded} -->\n")


def saved_statistics(comment, repo):
    actions_owned(comment)
    matches = re.findall(r"^<!-- nfv-benchmark-statistics:([A-Za-z0-9+/=]+) -->$", comment["body"], re.M)
    if len(matches) != 1:
        raise Abstain("Archived benchmark statistics are missing or ambiguous")
    summary = json.loads(base64.b64decode(matches[0], validate=True))
    run = summary["run"]
    if run["repository"] != repo or render(summary).splitlines()[0] != comment["body"].splitlines()[0]:
        raise Abstain("Archived benchmark statistics disagree with their run marker")
    sha(run["release_sha"])
    utc_date(summary["publication_run_created_at"])
    expected = statistics_marker(summary)
    markers = [line for line in comment["body"].splitlines()
               if line.startswith("<!-- nfv-benchmark-attempt:")]
    if markers and markers != [expected]:
        raise Abstain("Archived benchmark attempt marker disagrees with its statistics")
    return summary


def selected_records(records):
    latest = {}
    for record in records:
        summary = record[0]
        key = str(summary["run"]["run_id"])
        previous = latest.get(key)
        priority = (summary["completed"] is True, publication_attempt(summary))
        if previous is None or priority >= (
                previous[0]["completed"] is True, publication_attempt(previous[0])):
            latest[key] = record
    records = list(latest.values())

    def order(record):
        summary = record[0]
        return utc_date(summary["publication_run_created_at"]), int(summary["run"]["run_id"])

    return sorted(records, key=order, reverse=True)


def completed_full_records(records):
    return [record for record in selected_records(records) if record[0]["completed"] is True
            and record[0]["run"]["total"] == TOTAL
            and record[0].get("attempted", record[0]["evaluated"]) == TOTAL and not record[0]["errors"]]


def percentage(value):
    return "N/A" if value is None else f"{value:.2%}"


def dashboard_body(repo, records, archives, legacy):
    records = selected_records(records)
    complete = completed_full_records(records)
    lines = [f"<!-- nfv-benchmark-dashboard:{repo} -->", f"# {DASHBOARD_TITLE}", "",
             "Latest completed full **206-entry** run; pilots and interrupted sweeps never replace it. "
             "Completed runs retain explicit infrastructure failures in the denominator.",
             "Precision means accuracy among decisive results, not incorrect-class precision.", ""]

    def row(record):
        summary, url = record
        run = summary["run"]
        revision = sha(run["release_sha"])
        date = utc_date(summary["publication_run_created_at"]).strftime("%Y-%m-%d")
        status = ("Complete" if summary["completed"] else "PARTIAL / failed") + f" ({run['total']})"
        status += f"; infra={summary.get('infrastructure_failures', 0)}"
        precision = summary["answered_accuracy"]
        credits = summary.get("ai_credits")
        aic = credits.get("total") if credits is not None else None
        return (f"| [{date}]({url}) | {status} | {summary['accuracy']:.2%} | "
                + percentage(precision)
                + f" | {summary['coverage']:.2%} | "
                + ("unavailable" if aic is None else f"{aic:.5f}")
                + f" | {text(run['model'])} | {text(run.get('backend', 'dafny'))}"
                + f" | [{revision[:10]}](https://github.com/{repo}/commit/{revision})"
                + f" | [Run / evidence](https://github.com/{repo}/actions/runs/{run['run_id']}) |")

    header = ["| Date (UTC) / statistics | Status (entries) | Accuracy | Precision | Coverage | AIC | Model | Backend | NFV SHA | Evidence |",
              "|---|---|---:|---:|---:|---:|---|---|---|---|"]
    lines += ["## Latest completed full run", ""]
    lines += header + [row(complete[0])] if complete else ["No completed full run has been archived yet."]
    lines += ["", "## Recent runs", "", *header]
    lines += [row(record) for record in records[:12]]
    lines += ["", "## Monthly archives", "",
              "Full statistics persist in immutable run/attempt comments, independently of expiring artifacts.",
              "Months use the Actions run creation date in UTC; retries stay with that run.", ""]
    lines += [f"- [{month}]({url})" for month, url in sorted(archives.items(), reverse=True)]
    if legacy:
        lines += ["", "## Legacy per-run reports", "", "Existing reports are preserved unchanged.", ""]
        lines += [f"- [{text(item['title'])}]({item['url']})" for item in legacy]
    lines += ["", "Results concern translated models under stated assumptions, not confirmed source bugs "
              "or proofs of source correctness. AIC is recorded usage, not an invoice.",
              "Evidence artifacts expire; the statistics above and monthly comments do not."]
    return "\n".join(lines) + "\n"


def archived_statistics(api, repo):
    repo = repository(repo)
    owner, name = repo.split("/")
    discussions = publication_pages(api, """
          query($owner:String!,$name:String!,$cursor:String){
            repository(owner:$owner,name:$name){
              discussions(first:100,after:$cursor,orderBy:{field:UPDATED_AT,direction:DESC}){
                nodes{id title body url author{login __typename}}
                pageInfo{hasNextPage endCursor}
              }
            }
          }""", {"owner": owner, "name": name}, "discussions")
    archives, records, archived = {}, [], set()
    legacy = []
    for discussion in discussions:
        markers = re.findall(r"^<!-- nfv-benchmark-archive:" + re.escape(repo)
                             + r":(\d{4}-\d{2}) -->$", discussion["body"], re.M)
        if markers:
            actions_owned(discussion)
            if len(markers) != 1 or markers[0] in archives:
                raise Abstain("Duplicate benchmark archive month")
            archives[markers[0]] = discussion["url"]
            comments = discussion_comments(api, discussion["id"])
            for comment in comments:
                if not comment["body"].startswith(f"<!-- nfv-micro-bench:{repo}:"):
                    continue
                saved = saved_statistics(comment, repo)
                identity = statistics_marker(saved)
                if identity in archived:
                    raise Abstain("Duplicate benchmark attempt statistics")
                if utc_date(saved["publication_run_created_at"]).strftime("%Y-%m") != markers[0]:
                    raise Abstain("Changed benchmark archive date")
                archived.add(identity)
                records.append((saved, comment["url"]))
        elif discussion["body"].startswith(f"<!-- nfv-micro-bench:{repo}:"):
            actions_owned(discussion)
            legacy.append(discussion)
    return discussions, archives, records, archived, legacy


def benchmark_card(api, repo, output):
    _, _, records, _, _ = archived_statistics(api, repo)
    write_card(records, output)


def write_card(records, output):
    complete = completed_full_records(records)
    if not complete:
        raise Abstain("No completed full benchmark run is archived; refusing to replace the card")
    summary, _ = complete[0]
    run = summary["run"]
    date = utc_date(summary["publication_run_created_at"]).strftime("%Y-%m-%d")
    lines = [
        ("nfv-micro-bench | Latest completed full run", 24, 21, "#f0f6fc"),
        (f"{date} UTC | {run.get('backend', 'dafny')} | {run['model']} | {TOTAL} entries"
         f" | Infra: {summary.get('infrastructure_failures', 0)}", 55, 15, "#c9d1d9"),
        (f"Accuracy: {percentage(summary['accuracy'])}    "
         f"Precision (decisive accuracy): {percentage(summary['answered_accuracy'])}",
         86, 15, "#79c0ff"),
    ]
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="112" viewBox="0 0 800 112"'
        ' role="img" aria-labelledby="title description">',
        "<title id=\"title\">nfv-micro-bench: latest completed full run</title>",
        '<desc id="description">' + escape(". ".join(line[0] for line in lines)) + "</desc>",
        '<rect width="800" height="112" rx="8" fill="#0d1117"/>',
    ]
    for label, y, size, color in lines:
        svg.append(f'<text x="20" y="{y + 10}" fill="{color}" font-family="sans-serif"'
                   f' font-size="{size}">{escape(label)}</text>')
    svg.append("</svg>")
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(svg) + "\n", encoding="utf-8", newline="\n")


def publish(summary, api, repo, category):
    run_backend(summary["run"])
    if summary["run"]["repository"] != repository(repo):
        raise Abstain("Benchmark publication repository changed")
    repo_id, category_id = publication_target(api, repo, category)
    discussions, archives, records, archived, legacy = archived_statistics(api, repo)
    dashboard = marked_item(discussions, f"<!-- nfv-benchmark-dashboard:{repo} -->")
    run = summary["run"]
    run_id = run["run_id"]
    if not re.fullmatch(r"[1-9]\d*", str(run_id)):
        raise Abstain("Invalid benchmark Actions run ID")
    publication_attempt(summary)
    created = api.request(f"repos/{repo}/actions/runs/{run_id}")["created_at"]
    date = utc_date(created)
    summary = {**summary, "publication_run_created_at": date.isoformat()}
    month = date.strftime("%Y-%m")
    archive_marker = f"<!-- nfv-benchmark-archive:{repo}:{month} -->"
    archive = marked_item(discussions, archive_marker)
    if archive is None:
        archive = create_discussion(
            api, repo_id, category_id,
            f"{ARCHIVE_TITLE} - {date.strftime('%B %Y')}",
            f"{archive_marker}\n# {ARCHIVE_TITLE} - {date.strftime('%B %Y')}\n\n"
            "Persistent full statistics appear below in immutable run/attempt comments. Dates use UTC.\n")
    archives[month] = archive["url"]
    if statistics_marker(summary) not in archived:
        comment = append_comment(api, archive["id"], statistics_body(summary))
        records.append((summary, comment["url"]))
    body = dashboard_body(repo, records, archives, legacy)
    if dashboard is None:
        dashboard = create_discussion(
            api, repo_id, category_id, DASHBOARD_TITLE,
            f"<!-- nfv-benchmark-dashboard:{repo} -->\n# {DASHBOARD_TITLE}\n\n"
            "Generated dashboard snapshots are appended in the comments below. "
            "The original post and earlier snapshots are never edited.\n")
    marker = f"<!-- nfv-benchmark-dashboard-snapshot:{repo}:{run['sweep_id']}:{digest(body)} -->"
    if marked_item(discussion_comments(api, dashboard["id"]), marker) is None:
        append_comment(api, dashboard["id"], marker + "\n" + body)
    return dashboard["url"]


def refresh_dashboard(api, repo):
    repo = repository(repo)
    discussions, archives, records, _, legacy = archived_statistics(api, repo)
    dashboard = marked_item(discussions, f"<!-- nfv-benchmark-dashboard:{repo} -->")
    if dashboard is None:
        raise Abstain("No benchmark dashboard exists to refresh")
    body = dashboard_body(repo, records, archives, legacy)
    marker = f"<!-- nfv-benchmark-dashboard-refresh:{repo}:{digest(body)} -->"
    if marked_item(discussion_comments(api, dashboard["id"]), marker) is None:
        append_comment(api, dashboard["id"], marker + "\n" + body)
    return dashboard["url"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("prepare")
    for flag in ("dataset", "out", "release-sha", "model", "repository", "run-id", "attempt"):
        p.add_argument("--" + flag, required=True)
    p.add_argument("--entries", type=int, choices=ENTRY_COUNTS, default=TOTAL)
    p.add_argument("--sample-seed", default="")
    p.add_argument("--backend", choices=BACKENDS, default="dafny")
    p = commands.add_parser("select")
    for flag in ("prepared", "out", "release-sha", "model", "sweep"):
        p.add_argument("--" + flag, required=True)
    p.add_argument("--shard", type=int, required=True)
    p.add_argument("--backend", choices=BACKENDS, default="dafny")
    p = commands.add_parser("worker")
    p.add_argument("--payload", required=True)
    p.add_argument("--out", required=True)
    p = commands.add_parser("summarize")
    for flag in ("prepared", "evidence", "out"):
        p.add_argument("--" + flag, required=True)
    p.add_argument("--workers-succeeded", choices=("true", "false"), default="true")
    p.add_argument("--usage")
    p.add_argument("--fallback", help="Directory containing backup gh-aw agent artifacts")
    p = commands.add_parser("account")
    for flag in ("summary", "usage", "out"):
        p.add_argument("--" + flag, required=True)
    p = commands.add_parser("card", help="Render archived statistics without inference or publication")
    p.add_argument("--repository", required=True)
    p.add_argument("--out", required=True)
    p = commands.add_parser("dashboard", help="Append an updated dashboard from saved statistics; no inference")
    p.add_argument("--repository", required=True)
    p = commands.add_parser("site", help="Build the leaderboard and card from archived statistics")
    p.add_argument("--repository", required=True)
    p.add_argument("--dataset", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--hold-backend-until-merged", action="append", default=[], metavar="BACKEND=PR_NUMBER",
                   help="Withhold a backend from the site and card until this repository PR is merged")
    for name in ("check-publication", "publish"):
        p = commands.add_parser(name)
        p.add_argument("--repository", required=True)
        p.add_argument("--category", default="General")
        if name == "publish":
            p.add_argument("--summary", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            run = prepare(args.dataset, args.out, args.release_sha, args.model,
                          args.repository, args.run_id, args.attempt, count=args.entries,
                          sample_seed=args.sample_seed, backend=args.backend)
            if os.environ.get("GITHUB_OUTPUT"):
                with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8", newline="\n") as stream:
                    for field in ("release_sha", "model", "sweep_id", "backend"):
                        stream.write(f"{field}={run[field]}\n")
                    stream.write("matrix=" + json.dumps({"shard": list(range(run["shards"]))}) + "\n")
            print(json.dumps(run))
        elif args.command == "select":
            select(args.prepared, args.shard, args.out, args.release_sha, args.model, args.sweep,
                   backend=args.backend)
        elif args.command == "worker":
            worker(args.payload, args.out)
        elif args.command == "summarize":
            summary = summarize(args.prepared, args.evidence, args.out,
                                args.workers_succeeded == "true", args.usage, fallback=args.fallback)
            print(json.dumps({key: value for key, value in summary.items() if key != "rows"}))
        elif args.command == "account":
            summary = account(args.summary, args.usage, args.out)
            print(json.dumps(summary["ai_credits"]))
        elif args.command == "card":
            benchmark_card(GitHub(), args.repository, args.out)
        elif args.command == "dashboard":
            print(refresh_dashboard(GitHub(), args.repository))
        elif args.command == "site":
            from .leaderboard import build_site
            build_site(GitHub(), args.repository, args.dataset, args.out,
                       holds=args.hold_backend_until_merged)
        elif args.command == "check-publication":
            publication_target(GitHub(), args.repository, args.category)
        elif args.command == "publish":
            url = publish(load(args.summary), GitHub(), args.repository, args.category)
            save(Path(args.summary).with_name("publication.json"), {"url": url})
            print(url)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print(f"NFV benchmark {args.command} failed: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
