# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Read hash-pinned ordered core Lean evidence, without rerunning inference or proofs."""

import gzip
import hashlib
import json
import math
from pathlib import Path
import re

from . import benchmark as bench
from .github import Abstain, repository, sha


def _require(condition, message):
    if not condition:
        raise Abstain("Retained Lean evidence: " + message)


def _hash(content):
    return hashlib.sha256(content).hexdigest()


def _proof(record):
    """Check saved acceptance bindings, not semantic equivalence or a new kernel replay."""
    from nfv.backends.lean import check_model, source_issues

    model, final = record["model_lean"], record["final_lean"]
    _require(record["translation_ok"] is True
             and not record["integrity_issues"] and not record["provenance_issues"],
             "decisive record has invalid translation")
    _require(_hash(model.encode("utf-8")) == record["freeze_hash"], "frozen model hash changed")
    _require(check_model(model, record["entry_point"]).ok and not source_issues(final),
             "unsupported model or proof construct")
    goal = "nfv_goal" if record["prediction"] == "correct" else "Not nfv_goal"
    prefix = model.rstrip() + f"\n\ntheorem nfv_proof : {goal} := by\n"
    _require(final.startswith(prefix), "proof changed the frozen model or goal")
    _require(not re.search(r"\b(?:def|theorem|lemma|example|import)\b", final[len(prefix):]),
             "proof appends extra declarations")
    stage = "verification" if record["prediction"] == "correct" else "refutation"
    attempt = record["attempt_log"][-1]
    proof = attempt[stage]
    _require(proof["proved"] is True and proof["model"] == final
             and attempt["translation"]["model"] == model, "accepted stage does not bind the proof")
    verifier = proof["transcript"][-1]["verifier"]
    _require(verifier["outcome"] == "verified" and verifier["exit_code"] == 0
             and verifier["mode"] == "unbounded" and not verifier["errors"]
             and set(verifier["axioms"]) <= {"propext", "Classical.choice", "Quot.sound"},
             "saved kernel check was not accepted")


def load_runs(index_path, dataset, repo):
    """Import only explicitly registered complete same-model verify-then-refute runs."""
    repo = repository(repo)
    index_path, dataset = Path(index_path), Path(dataset)
    index = json.loads(index_path.read_bytes())
    _require(index["schema"] == 1, "unsupported index")
    evidence_revision = sha(index["evidence_revision"])
    entries = json.loads(dataset.read_bytes())["entries"]
    expected = {entry["entry_id"]: entry for entry in entries}
    _require(len(expected) == bench.TOTAL, "expected the frozen 206-entry dataset")
    rows, seen = [], set()
    for registration in index["runs"]:
        run_id = registration["run_id"]
        _require(isinstance(run_id, str) and re.fullmatch(r"[1-9]\d*", run_id)
                 and run_id not in seen, "invalid or duplicate run ID")
        seen.add(run_id)
        directory = index_path.parent / "runs" / run_id
        manifest_bytes = (directory / "manifest.json").read_bytes()
        _require(_hash(manifest_bytes) == registration["manifest_sha256"], "manifest checksum mismatch")
        manifest = json.loads(manifest_bytes)
        contents = {}
        for name, binding in manifest["files"].items():
            path = Path(name)
            _require(not path.is_absolute() and "\\" not in name
                     and all(part not in ("", ".", "..") for part in name.split("/")),
                     "unsafe manifest path")
            raw = (directory / path).read_bytes()
            _require(_hash(raw) == binding["sha256"], f"file checksum mismatch: {name}")
            contents[name] = raw
        config, summary = (json.loads(contents[name]) for name in ("config.json", "summary.json"))
        raw = gzip.decompress(contents["results.jsonl.gz"])
        _require(_hash(raw) == manifest["files"]["results.jsonl.gz"]["uncompressed_sha256"],
                 "uncompressed result checksum mismatch")
        _require(config == summary["run"] and config["backend"] == "lean"
                 and config["phase"] == "both" and config["algorithm"] == "verify-then-refute"
                 and config["total"] == bench.TOTAL and summary["completed"] is True
                 and summary["evaluated"] == bench.TOTAL and summary["not_evaluated"] == 0
                 and not summary["errors"] and manifest["completed"] is True,
                 "expected a complete ordered run, not independent sweeps or a pilot")
        _require(config["dataset_sha256"] == _hash(dataset.read_bytes())
                 and config["inputs_sha256"] == _hash(contents["inputs.json"])
                 and json.loads(contents["inputs.json"])["entries"] == entries,
                 "inputs differ from the frozen benchmark")
        revision = sha(config["revision"])
        url = f"https://github.com/{repo}/actions/runs/{run_id}"
        _require(manifest["revision"] == revision and manifest["model"] == config["model"]
                 and manifest["run_url"] == url, "manifest identity mismatch")
        records = [json.loads(line) for line in raw.splitlines() if line.strip()]
        _require(len(records) == bench.TOTAL
                 and {record["entry_id"] for record in records} == set(expected), "missing or duplicate entries")
        matrix = {label: dict.fromkeys(bench.PREDICTIONS, 0) for label in bench.LABELS}
        usage = 0
        for record in records:
            entry = expected[record["entry_id"]]
            _require(record["backend"] == "lean" and record["model"] == config["model"]
                     and record["algorithm"] == "verify-then-refute"
                     and all(record[key] == entry[key] for key in ("label", "task_id", "entry_point"))
                     and record["prediction"] in bench.PREDICTIONS, "result identity mismatch")
            if record["prediction"] != "abstain":
                _proof(record)
            matrix[entry["label"]][record["prediction"]] += 1
            amount = record["nano_aiu"]
            _require(type(amount) in (int, float) and math.isfinite(amount) and amount >= 0,
                     "invalid saved usage")
            usage += amount
        predictions = {label: sum(cells[label] for cells in matrix.values()) for label in bench.PREDICTIONS}
        decisive = bench.TOTAL - predictions["abstain"]
        matched = sum(matrix[label][label] for label in bench.LABELS)
        _require(matrix == summary["matrix"] and predictions == manifest["predictions"]
                 and decisive == summary["decisive"] and matched == summary["matched"]
                 and predictions["abstain"] == summary["abstain"], "scores disagree with raw evidence")
        for field, value in (("accuracy", matched / bench.TOTAL), ("coverage", decisive / bench.TOTAL),
                             ("answered_accuracy", matched / decisive if decisive else None)):
            _require(summary[field] == value, f"invalid saved {field}")
        _require(math.isclose(usage, manifest["recorded_usage"]["nano_aiu"], rel_tol=1e-12),
                 "usage disagrees with raw evidence")
        from .leaderboard import f1_score
        elapsed = (bench.utc_date(registration["job_completed_at"])
                   - bench.utc_date(registration["job_started_at"])).total_seconds()
        _require(elapsed >= 0, "negative job elapsed time")
        bench.utc_date(registration["created_at"])
        # Retained files live in the publishing repository revision, not the evaluated NFV revision.
        evidence = f"https://github.com/{repo}/tree/{evidence_revision}/benchmarks/lean/runs/{run_id}"
        rows.append({
            **summary, "tool": "nfv-core", "backend": "lean", "pipeline": "core-ordered",
            "evidence_validation": "Hash-checked retained kernel logs; not a fresh proof replay",
            "run": {"repository": repo, "run_id": run_id, "release_sha": revision,
                    "model": config["model"], "limits": config["budgets"], "total": bench.TOTAL,
                    "dataset_sha256": config["dataset_sha256"], "backend": "lean", "tool": "nfv-core",
                    "profile": config["profile"], "algorithm": config["algorithm"],
                    "verify_budget_scope": config["verify_budget_scope"]},
            "statistics_url": evidence, "run_url": url,
            "publication_run_created_at": registration["created_at"], "elapsed_seconds": elapsed,
            "recall": summary["accuracy"], "precision": summary["answered_accuracy"], "f1": f1_score(summary),
            "ai_credits": {"total": usage / 1e9, "source": "Saved SDK nano_aiu; not proxy-ledger reconciled"},
            "estimated_cost_usd": usage / 1e11,
            "labels": {"verified": predictions["correct"], "refuted": predictions["incorrect"],
                       "abstain": predictions["abstain"]},
        })
    return rows
