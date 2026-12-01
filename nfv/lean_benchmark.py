# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Offline preparation and scoring for the manual Lean micro-benchmark."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import random
import re
import subprocess
import sys

from nfv.metrics import ABSTAIN, CORRECT, INCORRECT, compute, render
from nfv.shared.config import MAX_PROOF_ROUNDS, validate_proof_rounds

PROFILES = {
    "standard": {
        "attempts": 1, "max_syntax_rounds": 3, "max_proof_rounds": MAX_PROOF_ROUNDS,
        "verify_budget": 60, "verify_timeout": 120, "llm_timeout": 600,
        "concurrency": 4,
    },
    "extended": {
        "attempts": 2, "max_syntax_rounds": 6, "max_proof_rounds": MAX_PROOF_ROUNDS,
        "verify_budget": 300, "verify_timeout": 120, "llm_timeout": 600,
        "concurrency": 4,
    },
}


def _write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8", newline="\n")


def prepare(dataset: Path, out: Path, *, entries: int, phase: str,
            model: str, revision: str, profile: str = "standard",
            concurrency: int | None = None,
            llm_timeout: int | None = None) -> dict:
    if entries not in (5, 10, 206) or phase not in ("both", "unbounded", "refute"):
        raise ValueError("choose 5, 10 or 206 entries and both, unbounded or refute")
    if not model.strip() or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("a model and immutable 40-hex NFV revision are required")
    if profile not in PROFILES:
        raise ValueError("unknown Lean budget profile")
    if concurrency is not None and not 1 <= concurrency <= 24:
        raise ValueError("Lean concurrency must be between 1 and 24")
    if llm_timeout is not None and not 1 <= llm_timeout <= 3600:
        raise ValueError("Lean model-response timeout must be between 1 and 3600")
    data = dataset.read_bytes()
    cases = json.loads(data)["entries"]
    if len(cases) != 206:
        raise ValueError("expected the complete 206-entry micro-benchmark")
    ids = [entry["entry_id"] for entry in cases]
    if len(set(ids)) != len(ids) or any(
            entry["label"] not in (CORRECT, INCORRECT) for entry in cases):
        raise ValueError("dataset IDs must be unique and labels valid")
    selected = (random.Random(0).sample(
        sorted(cases, key=lambda entry: entry["entry_id"]), 5)
        if entries == 5 else cases)
    if entries == 10:
        pairs = {}
        for case in cases:
            pairs.setdefault(case["task_id"], []).append(case)
        if any(len(pair) != 2 or {e["label"] for e in pair} != {CORRECT, INCORRECT}
               for pair in pairs.values()):
            raise ValueError("paired pilot requires complete reference/mutant pairs")
        selected = [
            case for task in random.Random(0).sample(sorted(pairs), 5)
            for case in sorted(pairs[task], key=lambda entry: entry["entry_id"])
        ]
    inputs = (json.dumps({"entries": selected}, indent=2) + "\n").encode("utf-8")
    config = {
        "backend": "lean", "phase": phase, "model": model, "revision": revision,
        "dataset_sha256": hashlib.sha256(data).hexdigest(),
        "inputs_sha256": hashlib.sha256(inputs).hexdigest(),
        "total": len(selected),
        "profile": profile, "budgets": dict(PROFILES[profile]),
    }
    if phase == "both":
        config["algorithm"] = "verify-then-refute"
        config["verify_budget_scope"] = "per-stage"
    if concurrency is not None:
        config["budgets"]["concurrency"] = concurrency
    if llm_timeout is not None:
        config["budgets"]["llm_timeout"] = llm_timeout
    out.mkdir(parents=True, exist_ok=True)
    (out / "inputs.json").write_bytes(inputs)
    _write_json(out / "config.json", config)
    return config


def evaluate(out: Path, *, resume: bool = False) -> int:
    config = json.loads((out / "config.json").read_text(encoding="utf-8"))
    validate_proof_rounds(config["budgets"]["max_proof_rounds"])
    inputs = out / "inputs.json"
    if hashlib.sha256(inputs.read_bytes()).hexdigest() != config["inputs_sha256"]:
        raise ValueError("prepared inputs changed before evaluation")
    if (config["backend"] != "lean"
            or config["phase"] not in ("both", "unbounded", "refute")
            or (config["phase"] == "both"
                and config.get("algorithm") != "verify-then-refute")):
        raise ValueError("invalid Lean benchmark configuration")
    command = [
        sys.executable, "-m", "nfv.run", "--backend", "lean",
        "--phase", config["phase"], "--model", config["model"],
        "--data", str(inputs), "--out", str(out / "results.jsonl"), "--no-log",
    ]
    if resume:
        if not (out / "results.jsonl").exists():
            raise ValueError("resume requires saved results")
        summarize(out, succeeded=False)
        command.append("--resume")
    for key in PROFILES["standard"]:
        value = config["budgets"][key]
        if not isinstance(value, int) or value <= 0:
            raise ValueError(f"invalid Lean benchmark budget: {key}")
        command.extend(["--" + key.replace("_", "-"), str(value)])
    return subprocess.run(command, check=False).returncode


def summarize(out: Path, *, succeeded: bool) -> dict:
    config = json.loads((out / "config.json").read_text(encoding="utf-8"))
    if (config["backend"] != "lean"
            or config["phase"] not in ("both", "unbounded", "refute")
            or (config["phase"] == "both"
                and config.get("algorithm") != "verify-then-refute")):
        raise ValueError("invalid Lean benchmark configuration")
    inputs = (out / "inputs.json").read_bytes()
    if hashlib.sha256(inputs).hexdigest() != config["inputs_sha256"]:
        raise ValueError("prepared inputs changed after configuration was frozen")
    expected = json.loads(inputs)["entries"]
    if len(expected) != config["total"]:
        raise ValueError("prepared entry count does not match configuration")
    labels = {entry["entry_id"]: entry["label"] for entry in expected}
    if len(labels) != len(expected):
        raise ValueError("duplicate prepared entry IDs")
    records = {}
    results = out / "results.jsonl"
    if results.exists():
        for line in results.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            entry_id = record["entry_id"]
            if entry_id not in labels or entry_id in records:
                raise ValueError(f"unexpected or duplicate result: {entry_id}")
            if (record.get("backend") != "lean"
                    or record.get("model") != config["model"]
                    or record.get("label") != labels[entry_id]):
                raise ValueError(f"result configuration mismatch: {entry_id}")
            decisive = CORRECT if config["phase"] == "unbounded" else INCORRECT
            allowed = ((ABSTAIN, CORRECT, INCORRECT) if config["phase"] == "both"
                       else (ABSTAIN, decisive))
            if record.get("prediction") not in allowed:
                raise ValueError(f"invalid prediction for {config['phase']}: {entry_id}")
            if (config["phase"] == "both"
                    and record.get("algorithm") != "verify-then-refute"):
                raise ValueError(f"missing ordered-pipeline evidence: {entry_id}")
            records[entry_id] = record
    scored = [records.get(entry["entry_id"], {
        "entry_id": entry["entry_id"], "task_id": entry.get("task_id"),
        "label": entry["label"], "prediction": ABSTAIN, "reason": "not evaluated",
    }) for entry in expected]
    metrics = compute(scored)
    completed = succeeded and len(records) == len(expected)
    summary = {
        "run": config, "completed": completed,
        "evaluated": len(records), "not_evaluated": len(expected) - len(records),
        "matched": metrics.tp + metrics.tn, "decisive": metrics.covered,
        "abstain": metrics.abstains,
        "accuracy": metrics.accuracy_overall, "coverage": metrics.coverage,
        "answered_accuracy": metrics.accuracy_covered if metrics.covered else None,
        "matrix": {
            "correct": {"correct": metrics.tn, "incorrect": metrics.fp,
                        "abstain": metrics.abstain_correct},
            "incorrect": {"correct": metrics.fn, "incorrect": metrics.tp,
                          "abstain": metrics.abstain_incorrect},
        },
        "errors": [] if succeeded else ["evaluation job did not succeed"],
    }
    _write_json(out / "summary.json", summary)
    state = "Complete" if completed else "PARTIAL"
    protocol = (
        "Verification runs first; only inconclusive properties proceed to "
        "refutation using the same frozen model. "
        if config["phase"] == "both" else
        "These are separate core verification/refutation sweeps, not the nightly PR classifier. "
    )
    report = (
        f"# Lean micro-benchmark: {config['phase']}\n\n"
        f"**{state}: {len(records)}/{len(expected)} entries evaluated.**\n\n"
        "| Backend | Model | Phase |\n|---|---|---|\n"
        f"| lean | {config['model']} | {config['phase']} |\n\n"
        "Scores include unevaluated entries as abstentions. " + protocol +
        "Results are model-conditional and dataset labels are not proved facts.\n\n"
        "```text\n" + render(metrics, title="Lean micro-benchmark",
                            phase=config["phase"]) + "\n```\n"
    )
    (out / "report.md").write_text(report, encoding="utf-8", newline="\n")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--dataset", type=Path, required=True)
    prep.add_argument("--out", type=Path, required=True)
    prep.add_argument("--entries", type=int, choices=(5, 10, 206), required=True)
    prep.add_argument("--phase", choices=("both", "unbounded", "refute"), required=True)
    prep.add_argument("--model", required=True)
    prep.add_argument("--revision", required=True)
    prep.add_argument("--profile", choices=PROFILES, default="standard")
    prep.add_argument("--concurrency", type=int)
    prep.add_argument("--llm-timeout", type=int)
    run = commands.add_parser("evaluate")
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--resume", action="store_true")
    score = commands.add_parser("summarize")
    score.add_argument("--out", type=Path, required=True)
    score.add_argument("--succeeded", choices=("true", "false"), required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.dataset, args.out, entries=args.entries, phase=args.phase,
                model=args.model, revision=args.revision, profile=args.profile,
                concurrency=args.concurrency, llm_timeout=args.llm_timeout)
        return 0
    if args.command == "evaluate":
        return evaluate(args.out, resume=args.resume)
    result = summarize(args.out, succeeded=args.succeeded == "true")
    return 0 if result["completed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
