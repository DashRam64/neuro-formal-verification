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

from nfv.metrics import ABSTAIN, CORRECT, INCORRECT, compute, render


def _write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8", newline="\n")


def prepare(dataset: Path, out: Path, *, entries: int, phase: str,
            model: str, revision: str) -> dict:
    if entries not in (5, 206) or phase not in ("unbounded", "refute"):
        raise ValueError("choose 5 or 206 entries and unbounded or refute")
    if not model.strip() or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("a model and immutable 40-hex NFV revision are required")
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
    inputs = (json.dumps({"entries": selected}, indent=2) + "\n").encode("utf-8")
    config = {
        "backend": "lean", "phase": phase, "model": model, "revision": revision,
        "dataset_sha256": hashlib.sha256(data).hexdigest(),
        "inputs_sha256": hashlib.sha256(inputs).hexdigest(),
        "total": len(selected),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "inputs.json").write_bytes(inputs)
    _write_json(out / "config.json", config)
    return config


def summarize(out: Path, *, succeeded: bool) -> dict:
    config = json.loads((out / "config.json").read_text(encoding="utf-8"))
    if config["backend"] != "lean" or config["phase"] not in ("unbounded", "refute"):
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
            if record.get("prediction") not in (ABSTAIN, decisive):
                raise ValueError(f"invalid prediction for {config['phase']}: {entry_id}")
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
    report = (
        f"# Lean micro-benchmark: {config['phase']}\n\n"
        f"**{state}: {len(records)}/{len(expected)} entries evaluated.**\n\n"
        "Scores include unevaluated entries as abstentions. These are separate "
        "core verification/refutation sweeps, not the nightly PR classifier. "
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
    prep.add_argument("--entries", type=int, choices=(5, 206), required=True)
    prep.add_argument("--phase", choices=("unbounded", "refute"), required=True)
    prep.add_argument("--model", required=True)
    prep.add_argument("--revision", required=True)
    score = commands.add_parser("summarize")
    score.add_argument("--out", type=Path, required=True)
    score.add_argument("--succeeded", choices=("true", "false"), required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.dataset, args.out, entries=args.entries, phase=args.phase,
                model=args.model, revision=args.revision)
        return 0
    result = summarize(args.out, succeeded=args.succeeded == "true")
    return 0 if result["completed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
