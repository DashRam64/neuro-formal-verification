# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Deterministic Lean 4 checking, with fail-closed proof-axiom inspection.

Translation files contain definitions, including ``nfv_goal : Prop``, but no
proof holes. Proofs are appended separately to the immutable translation.
Only Lean's standard logical axioms are permitted in accepted proofs.
"""
from __future__ import annotations

import json
import re
import subprocess
import textwrap
import time
from dataclasses import dataclass, field
from pathlib import Path

from nfv.agent.integrity import IntegrityReport
from nfv.backends._scratch import scratch_dir
from nfv.backends.dafny import Outcome
from nfv.shared.config import LEAN_PATH

GOAL = "nfv_goal"
PROOF = "nfv_proof"
_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
_DECL = re.compile(r"(?m)^def ([A-Za-z_][A-Za-z_0-9]*)\b")
_FORBIDDEN = re.compile(
    r"\b(?:sorry|admit|axiom|opaque|unsafe|partial|extern|implemented_by|"
    r"native_decide|ofReduceBool|ofReduceNat|run_tac|run_elab|"
    r"elab|elab_rules|macro|macro_rules|syntax|declare_syntax_cat|"
    r"notation|infix|infixl|infixr|prefix|postfix|local|scoped|prelude|"
    r"initialize|builtin_initialize|"
    r"set_option|attribute|instance|deriving|namespace|section|"
    r"open|export|include|omit|end)\b|#|@\[|«|»|/\-"
)


def _code(source: str) -> str:
    """Remove line comments and literals before scanning Lean commands."""
    return re.sub(
        r"""'(?:\\.|[^'\r\n\\])'|"(?:\\.|[^"\\])*"|--[^\n]*""",
        lambda m: "" if m.group().startswith("--") else '""',
        source,
    )


def source_issues(source: str) -> list[str]:
    code = _code(source)
    issues = []
    match = _FORBIDDEN.search(code)
    if match:
        issues.append(f"unsupported Lean construct: {match.group()}")
    for line in code.splitlines():
        if re.match(r"\s*import\b", line) and line.strip() != "import Std":
            issues.append("only the bundled `import Std` is supported")
    return issues


def check_model(source: str, entry: str) -> IntegrityReport:
    """Check the supported definition-only translation format."""
    code = _code(source)
    issues = source_issues(source)
    names = _DECL.findall(code)
    if len(names) != len(set(names)):
        issues.append("duplicate model definitions")
    if entry not in names:
        issues.append(f"entry definition `{entry}` not found")
    if entry in (GOAL, PROOF):
        issues.append("entry name collides with a reserved NFV declaration")
    if not re.search(rf"(?m)^def {GOAL} : Prop :=\s*\S", code):
        issues.append(f"expected `def {GOAL} : Prop := ...`")
    if not names or names[-1] != GOAL:
        issues.append("nfv_goal must be the final model definition")
    if PROOF in names or re.search(r"\b(?:theorem|lemma|example)\b", code):
        issues.append("translation must contain definitions only, without proofs")
    goal = code.split(f"def {GOAL} : Prop :=", 1)[-1]
    if re.search(r"\bFalse\s*->", goal):
        issues.append("the goal has an explicitly empty input domain")
    if not re.search(rf"\b{re.escape(entry)}\b", goal):
        issues.append("the goal must refer to the modeled entry definition")
    if re.fullmatch(r"\s*(?:True|False)\s*", goal):
        issues.append("constant goal")
    return IntegrityReport(ok=not issues, violations=issues)


def install_proof(model: str, tactics: str, *, refutation: bool = False) -> str:
    """Append only a tactic body; no inference client is needed to replay it."""
    tactics = textwrap.dedent(tactics).strip()
    if not _code(tactics).strip():
        raise ValueError("empty Lean proof")
    if re.search(r"\b(?:def|theorem|lemma|example|import)\b", _code(tactics)):
        raise ValueError("proof response must contain tactics only")
    issues = source_issues(tactics)
    if issues:
        raise ValueError("; ".join(issues))
    goal = f"Not {GOAL}" if refutation else GOAL
    body = textwrap.indent(tactics, "  ")
    return model.rstrip() + f"\n\ntheorem {PROOF} : {goal} := by\n{body}\n"


@dataclass
class LeanResult:
    outcome: Outcome
    exit_code: int | None
    stdout: str
    stderr: str
    duration_s: float
    mode: str
    errors: list[str] = field(default_factory=list)
    axioms: list[str] = field(default_factory=list)

    @property
    def is_cex(self) -> bool:
        return False

    @property
    def has_witness(self) -> bool:
        return False

    def to_dict(self) -> dict:
        return {
            "outcome": self.outcome.value, "exit_code": self.exit_code,
            "stdout": self.stdout, "stderr": self.stderr,
            "duration_s": round(self.duration_s, 3), "mode": self.mode,
            "errors": self.errors, "axioms": self.axioms,
        }


def _messages(output: str) -> list[dict]:
    messages = []
    for line in output.splitlines():
        if not line.strip():
            continue
        message = json.loads(line)
        if (not isinstance(message, dict)
                or message.get("severity") not in {"information", "warning", "error"}
                or not isinstance(message.get("data"), str)):
            raise ValueError("unexpected Lean diagnostic")
        messages.append(message)
    return messages


def _check(
    source: str, *, mode: str, timeout: float,
    workdir: str | Path | None, proof: bool,
) -> LeanResult:
    issues = source_issues(source)
    if issues:
        return LeanResult(Outcome.TYPE_ERROR, None, "", "", 0.0, mode, issues)
    if LEAN_PATH is None:
        raise RuntimeError("lean not found; install Lean 4 or set NFV_LEAN_PATH")
    if proof:
        source += f"\n#print axioms {PROOF}\n"
    with scratch_dir(workdir, "nfv_lean_") as directory:
        directory = directory.resolve()
        path = directory / "model.lean"
        path.write_text(source, encoding="utf-8", newline="\n")
        started = time.monotonic()
        try:
            proc = subprocess.run(
                [LEAN_PATH, "--json", str(path)], cwd=directory,
                capture_output=True, text=True, encoding="utf-8",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return LeanResult(
                Outcome.TIMEOUT, None, "", "", time.monotonic() - started, mode)
        except OSError as exc:
            return LeanResult(
                Outcome.TOOL_ERROR, None, "", str(exc),
                time.monotonic() - started, mode, [str(exc)])
        result = LeanResult(
            Outcome.TOOL_ERROR, proc.returncode, proc.stdout, proc.stderr,
            time.monotonic() - started, mode)
        try:
            messages = _messages(proc.stdout)
        except ValueError as exc:
            result.errors = [f"invalid Lean diagnostics: {exc}"]
            return result
        result.errors = [
            str(m.get("data", "")) for m in messages if m["severity"] == "error"]
        if proc.returncode != 0 or result.errors:
            if result.errors:
                result.outcome = (
                    Outcome.VERIFICATION_FAILED if proof else Outcome.TYPE_ERROR)
            return result
        if any(m["severity"] == "warning" and "sorry" in str(m.get("data", ""))
               for m in messages):
            result.outcome = Outcome.TYPE_ERROR
            result.errors = ["Lean admitted a proof using sorry"]
            return result
        if proof:
            reports = [str(m.get("data", "")) for m in messages
                       if m["severity"] == "information"
                       and str(m.get("data", "")).startswith(f"'{PROOF}' ")]
            if len(reports) != 1:
                result.errors = ["missing or ambiguous Lean proof-axiom report"]
                return result
            report = reports[0]
            if report == f"'{PROOF}' does not depend on any axioms":
                result.axioms = []
            else:
                match = re.fullmatch(
                    rf"'{PROOF}' depends on axioms:\s*\[([^\]]*)\]", report)
                if not match:
                    result.errors = ["unrecognized Lean proof-axiom report"]
                    return result
                result.axioms = [a.strip() for a in match[1].split(",") if a.strip()]
            unexpected = set(result.axioms) - _AXIOMS
            if unexpected:
                result.outcome = Outcome.TYPE_ERROR
                result.errors = ["untrusted proof axioms: " + ", ".join(sorted(unexpected))]
                return result
        result.outcome = Outcome.VERIFIED
        return result


def type_check(
    source: str, *, timeout: float = 60.0,
    workdir: str | Path | None = None,
) -> LeanResult:
    """Elaborate definitions without asserting or attempting the NFV goal."""
    return _check(source, mode="typecheck", timeout=timeout,
                  workdir=workdir, proof=False)


def run_lean(
    source: str, *, mode: str = "unbounded", unroll: int | None = None,
    timeout: float = 120.0, workdir: str | Path | None = None,
    proposition: str | None = None,
) -> LeanResult:
    """Check the exact theorem selected by trusted code, inspecting its axioms.

    The default accepts only the core whole-property goal or its negation.
    Review callers can additionally check frozen-model input-domain and witness
    propositions without replacing any model definitions.
    """
    if mode != "unbounded":
        raise ValueError("Lean supports unbounded kernel checking only")
    if unroll is not None:
        raise ValueError("Lean does not support loop unrolling")
    code = _code(source)
    expected = re.escape(proposition) if proposition is not None else rf"(?:{GOAL}|Not {GOAL})"
    proofs = list(re.finditer(
        rf"(?m)^theorem {PROOF} : {expected} := by\s*\n", code))
    if len(proofs) != 1 or re.search(
            r"\b(?:def|theorem|lemma|example|import)\b",
            code[proofs[0].end():] if proofs else ""):
        return LeanResult(
            Outcome.TYPE_ERROR, None, "", "", 0.0, mode,
            ["expected exactly one proof of nfv_goal or Not nfv_goal"])
    return _check(source, mode=mode, timeout=timeout,
                  workdir=workdir, proof=True)
