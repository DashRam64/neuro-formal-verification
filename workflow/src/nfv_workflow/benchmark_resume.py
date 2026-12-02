# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Trusted checkpoint continuation; inference still uses the frozen reviewer release."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from nfv_workflow import benchmark as bench
from nfv_workflow.github import Abstain, GitHub


def snapshot(source):
    source = Path(source)
    paths = [source / "run.json"]
    for name in ("prepared", "evidence", "usage"):
        paths.extend(sorted(p for p in (source / name).rglob("*") if p.is_file()))
    return bench.digest([(p.relative_to(source).as_posix(),
                          hashlib.sha256(p.read_bytes()).hexdigest())
                         for p in sorted(paths, key=lambda p: p.relative_to(source).as_posix())])


def fetch(repo, run_id, output):
    repo = bench.repository(repo)
    if not re.fullmatch(r"[1-9]\d*", str(run_id)):
        raise Abstain("Expected a positive source Actions run ID")
    metadata = GitHub().request(f"repos/{repo}/actions/runs/{run_id}")
    if (str(metadata["id"]) != str(run_id) or metadata["status"] != "completed"
            or metadata["path"] != ".github/workflows/nfv-micro-bench.yml"
            or metadata["head_repository"]["full_name"] != repo):
        raise Abstain("Continuation requires a completed same-repository benchmark workflow")
    attempt = metadata["run_attempt"]
    if type(attempt) is not int or attempt < 1:
        raise Abstain("Invalid source workflow attempt")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    bench.save(output / "run.json", metadata)
    sweep = f"{run_id}-{attempt}"
    for option, name, directory in (
            ("--name", f"nfv-bench-inputs-{sweep}", "prepared"),
            ("--pattern", f"nfv-bench-evidence-{sweep}-*", "evidence"),
            ("--pattern", "*-usage", "usage")):
        subprocess.run(["gh", "run", "download", str(run_id), "--repo", repo,
                        option, name, "--dir", str(output / directory)], check=True)


def source_summary(source, output):
    source = Path(source)
    manifest, _ = bench.prepared_cases(source / "prepared")
    run, metadata = manifest["run"], bench.load(source / "run.json")
    if (run.get("continuation") or run["release_sha"] != metadata["head_sha"]
            or run["repository"] != metadata["head_repository"]["full_name"]
            or run["run_id"] != str(metadata["id"])
            or run["sweep_id"] != f"{metadata['id']}-{metadata['run_attempt']}"):
        raise Abstain("Source checkpoint disagrees with its Actions snapshot")
    return bench.summarize(source / "prepared", source / "evidence", output,
                           workers_succeeded=False)


def prepare(source, output, repo, run_id, attempt, model, backend, control_sha, pending_count):
    source, output = Path(source), Path(output)
    bench.repository(repo)
    bench.sha(control_sha)
    if not all(re.fullmatch(r"[1-9]\d*", str(x)) for x in (run_id, attempt)):
        raise Abstain("Expected positive continuation run and attempt IDs")
    summary = source_summary(source, source / "validation")
    old = summary["run"]
    if (old["repository"], old["model"], bench.run_backend(old)) != (repo, model, backend):
        raise Abstain("Continuation cannot change repository, model or backend")
    pending = [row["id"] for row in summary["rows"] if row["status"] == "not evaluated"]
    if type(pending_count) is not int or pending_count < 1 or len(pending) != pending_count:
        raise Abstain("Unfinished entry count differs from the explicitly approved continuation")
    if str(run_id) == old["run_id"]:
        raise Abstain("Continuation must have its own Actions run")
    run = {**old, "run_id": str(run_id), "sweep_id": f"{run_id}-{attempt}",
           "started_at": bench.now(),
           "continuation": {"source_run_id": old["run_id"], "source_sweep_id": old["sweep_id"],
                            "source_sha256": snapshot(source), "control_sha": control_sha,
                            "reused": summary.get("attempted", summary["evaluated"]), "pending": len(pending),
                            "pending_sha256": bench.digest(pending)}}
    shutil.copytree(source / "prepared", output)
    manifest = bench.load(output / "manifest.json")
    manifest["run"] = run
    bench.save(output / "manifest.json", manifest)
    for shard in range(run["shards"]):
        path = output / "shards" / f"{shard}.json"
        payload = bench.load(path)
        payload["run"] = run
        bench.save(path, payload)
    shards = sorted({row["shard"] for row in summary["rows"] if row["id"] in pending})
    bench.save(output / "continuation.json", {"source_run": old, "pending": pending,
                                             "shards": shards})
    bench.prepared_cases(output)
    return run, shards


def validated_plan(prepared):
    manifest, _ = bench.prepared_cases(prepared)
    plan = bench.load(Path(prepared) / "continuation.json")
    run = manifest["run"]
    original = {key: value for key, value in run.items()
                if key not in ("run_id", "sweep_id", "started_at", "continuation")}
    expected = {key: value for key, value in plan["source_run"].items()
                if key not in ("run_id", "sweep_id", "started_at")}
    pending = set(plan["pending"])
    shards = sorted({case["shard"] for case in manifest["cases"] if case["id"] in pending})
    if (original != expected or len(pending) != run["continuation"]["pending"]
            or bench.digest(plan["pending"]) != run["continuation"]["pending_sha256"]
            or not pending <= {case["id"] for case in manifest["cases"]}
            or shards != plan["shards"]
            or run["continuation"]["reused"] + len(pending) != run["total"]):
        raise Abstain("Invalid continuation selection")
    return manifest, plan


def select(prepared, shard, output, release, model, sweep, backend):
    _, plan = validated_plan(prepared)
    if shard not in plan["shards"]:
        raise Abstain("Continuation shard has no unfinished entries")
    bench.select(prepared, shard, output, release, model, sweep, backend=backend)
    payload = bench.load(output)
    payload["cases"] = [case for case in payload["cases"] if case["id"] in plan["pending"]]
    if not payload["cases"]:
        raise Abstain("Continuation shard has no unfinished entries")
    bench.save(output, payload)


def finish(prepared, source, evidence, usage, output, workers_succeeded=True):
    prepared, source, evidence, output = map(Path, (prepared, source, evidence, output))
    manifest, plan = validated_plan(prepared)
    _, inputs = bench.prepared_cases(prepared)
    run = manifest["run"]
    if snapshot(source) != run["continuation"]["source_sha256"]:
        raise Abstain("Source checkpoint changed after continuation preparation")
    old_summary = source_summary(source, output / "source-validation")
    expected_pending = {row["id"] for row in old_summary["rows"] if row["status"] == "not evaluated"}
    if (set(plan["pending"]) != expected_pending or plan["source_run"] != old_summary["run"]
            or run["continuation"]["reused"] != old_summary.get("attempted", old_summary["evaluated"])):
        raise Abstain("Continuation changed the set of already completed entries")
    old_paths = {bench.load(p)["shard"]: p for p in (source / "evidence").rglob("results.json")}
    new_paths = {}
    for path in evidence.rglob("results.json"):
        result = bench.load(path)
        shard = result["shard"]
        if (result.get("schema") != 1 or result["run"] != run or type(shard) is not int
                or shard not in plan["shards"] or shard in new_paths):
            raise Abstain("Foreign or duplicate continuation checkpoint")
        new_paths[shard] = path
    history = []
    for shard, old_path in sorted(old_paths.items()):
        old = bench.load(old_path)
        target = output / "evidence" / f"shard-{shard}"
        shutil.copytree(old_path.parent, target)
        rows = list(old["rows"])
        errors = []
        if shard in new_paths:
            path = new_paths[shard]
            result = bench.load(path)
            seen = set()
            for row in result["rows"]:
                key = row["id"]
                if key not in expected_pending or key in seen or key not in inputs:
                    raise Abstain("Continuation repeated an already completed or unknown entry")
                if next(case["shard"] for case in manifest["cases"] if case["id"] == key) != shard:
                    raise Abstain("Continuation entry moved between shards")
                seen.add(key)
                case_dir = path.parent / key
                if bench.load(case_dir / "input.json") != inputs[key]:
                    raise Abstain("Continuation result changed its captured input")
                if row["prediction"] == bench.INFRASTRUCTURE:
                    bench.validate_infrastructure_failure(case_dir, inputs[key], run)
                    if row["status"] != "infrastructure failure":
                        raise Abstain("Infrastructure failure has a property-analysis status")
                    continue
                report = bench.load(case_dir / "report.json")
                if (report["limits"] != run["limits"]
                        or report.get("inference") != run.get("inference")
                        or bench.prediction(report, inputs[key], backend=bench.run_backend(run))
                        != row["prediction"]
                        or report["properties"][0]["status"] != row["status"]):
                    raise Abstain("Continuation result disagrees with its frozen native evidence")
            for child in path.parent.iterdir():
                if not child.is_dir():
                    continue
                if (not bench.CASE_ID.fullmatch(child.name) or child.name not in expected_pending
                        or next(case["shard"] for case in manifest["cases"]
                                if case["id"] == child.name) != shard):
                    raise Abstain("Unexpected continuation evidence directory")
                destination = target / child.name
                if destination.exists():
                    for transcript in destination.rglob("model-transcript.json"):
                        retained = target / "previous-transcripts" / child.name / transcript.relative_to(destination)
                        retained.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(transcript, retained)
                    shutil.rmtree(destination)
                shutil.copytree(child, destination)
            rows.extend(result["rows"])
            errors.extend(result["errors"])
            if result.get("completed") is not True:
                errors.append(f"Continuation shard {shard} is incomplete")
        assigned = {case["id"] for case in manifest["cases"] if case["shard"] == shard}
        complete = {row["id"] for row in rows} == assigned and not errors
        bench.save(target / "results.json", {"schema": 1, "run": run, "shard": shard,
                                            "completed": complete, "rows": rows, "errors": errors})
        history.append({"shard": shard, "source_errors": old["errors"],
                        "source_completed": old["completed"]})
    summary = bench.summarize(prepared, output / "evidence", output / "statistics",
                              workers_succeeded=workers_succeeded)
    for prefix, root in (("source", source / "usage"), ("continuation", Path(usage))):
        artifacts = sorted(p for p in root.glob("*-usage") if p.is_dir())
        if any((root / stage).is_dir() for stage in ("agent", "detection")):
            if artifacts:
                raise Abstain("Mixed continuation credit-accounting layouts")
            artifacts = [root]
        for index, artifact in enumerate(artifacts):
            shutil.copytree(artifact, output / "usage" / f"{prefix}-{index}-usage")
    summary["ai_credits"] = bench.credit_usage(output / "usage", run["shards"] + len(plan["shards"]))
    bench.save(output / "statistics" / "summary.json", summary)
    (output / "statistics" / "report.md").write_text(bench.render(summary), encoding="utf-8", newline="\n")
    bench.save(output / "source-history.json", {"continuation": run["continuation"], "shards": history})
    shutil.copytree(prepared, output / "prepared")
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command, flags in (
            ("fetch", ("repository", "source-run-id", "out")),
            ("prepare", ("source", "out", "repository", "run-id", "attempt", "model",
                         "backend", "control-sha")),
            ("select", ("prepared", "out", "release-sha", "model", "sweep", "backend")),
            ("finish", ("prepared", "source", "evidence", "usage", "out"))):
        sub = commands.add_parser(command)
        for flag in flags:
            sub.add_argument("--" + flag, required=True)
        if command in ("prepare", "select"):
            sub.add_argument("--pending-count" if command == "prepare" else "--shard",
                             type=int, required=True)
        if command == "finish":
            sub.add_argument("--workers-succeeded", choices=("true", "false"), required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "fetch":
            fetch(args.repository, args.source_run_id, args.out)
        elif args.command == "prepare":
            run, shards = prepare(args.source, args.out, args.repository, args.run_id,
                                  args.attempt, args.model, args.backend, args.control_sha,
                                  args.pending_count)
            if os.environ.get("GITHUB_OUTPUT"):
                with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8", newline="\n") as stream:
                    for key in ("release_sha", "model", "backend", "sweep_id"):
                        stream.write(f"{key}={run[key]}\n")
                    stream.write(f"control_sha={args.control_sha}\n")
                    stream.write("matrix=" + json.dumps({"shard": shards}) + "\n")
            print(json.dumps({"run": run, "shards": shards}))
        elif args.command == "select":
            select(args.prepared, args.shard, args.out, args.release_sha, args.model,
                   args.sweep, args.backend)
        else:
            summary = finish(args.prepared, args.source, args.evidence, args.usage,
                             args.out, args.workers_succeeded == "true")
            print(json.dumps({key: value for key, value in summary.items() if key != "rows"}))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        print(f"NFV benchmark continuation failed: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
