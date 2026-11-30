# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Lean proof search that cannot modify any part of the frozen model."""
from __future__ import annotations

import asyncio
import re
import textwrap

from nfv.agent.invariant_agent import ProofResult
from nfv.agent.translate import extract_code
from nfv.backends import lean
from nfv.backends.dafny import Outcome
from nfv.shared.copilot_client import CopilotChat

SYSTEM = """\
You are a Lean 4 proof engineer. The entire model below is immutable, including
all computation, helper definitions, input-domain restrictions and nfv_goal.
Produce only the indented tactic body for the supplied theorem, in a ```lean
block. Do not repeat the model, theorem header, or `by`.
Use bundled Std tactics such as simp, omega, induction, constructor, intro,
exact, apply, obtain, cases, and decide. No Mathlib.
Unfold nfv_goal before reasoning about its quantifiers. Unfold the relevant
entry and helper definitions explicitly; simp does not unfold arbitrary defs.
For recursive functions, prove a generalized loop invariant using induction
and local `have name : ... := by ...` subproofs inside the tactic body.
For a refutation, specialize the universally quantified property at concrete
inputs, then reduce those computations with `simp [definitions]` or `decide`.
Use `decide` only on closed decidable propositions, not on unbounded forall.
Never use sorry, admit, axioms, native_decide, run_tac, run_elab, commands,
macros, elaborators, attributes, options, or external code.
A failed proof is inconclusive, not evidence of a source bug. Do not weaken
the goal or introduce assumptions. For Not nfv_goal, prove the negation of the
complete property; typically supply a concrete violating input and discharge
its documented input-domain conditions.
"""


def install_proof(model: str, tactics: str, *, refutation: bool = False) -> str:
    """Only the tactic body is agent-authored; the model and goal are trusted."""
    tactics = textwrap.dedent(tactics).strip()
    if not lean._code(tactics).strip():
        raise ValueError("empty Lean proof")
    if re.search(r"\b(?:def|theorem|lemma|example|import)\b", lean._code(tactics)):
        raise ValueError("proof response must contain tactics only")
    issues = lean.source_issues(tactics)
    if issues:
        raise ValueError("; ".join(issues))
    goal = f"Not {lean.GOAL}" if refutation else lean.GOAL
    body = textwrap.indent(tactics, "  ")
    return model.rstrip() + f"\n\ntheorem {lean.PROOF} : {goal} := by\n{body}\n"


async def prove(
    chat: CopilotChat, frozen_model: str, entry_point: str, *,
    refutation: bool = False, max_rounds: int = 5,
    timeout: float = 600.0, verify_budget_s: float = 60.0,
    verify_timeout: float = 120.0,
) -> ProofResult:
    report = lean.check_model(frozen_model, entry_point)
    if not report.ok:
        return ProofResult(False, frozen_model, 0,
                           "model rejected: " + "; ".join(report.violations))
    if max_rounds < 0 or verify_budget_s <= 0 or verify_timeout <= 0:
        raise ValueError("Lean proof budgets must be positive and rounds nonnegative")
    goal = f"Not {lean.GOAL}" if refutation else lean.GOAL
    theorem = f"theorem {lean.PROOF} : {goal} := by"
    transcript = []
    rejected = []
    spent = 0.0
    current = install_proof(
        frozen_model, "simp [nfv_goal]\n  <;> omega", refutation=refutation)
    diagnostics = ""
    for round_i in range(max_rounds + 1):
        remaining = verify_budget_s - spent
        if remaining <= 0:
            break
        if round_i:
            response = await chat.ask(
                SYSTEM,
                f"Frozen model:\n```lean\n{frozen_model}```\n\n"
                f"Complete only the tactic body of:\n{theorem}\n\n"
                f"Previous candidate:\n```lean\n{current}```\n\n"
                f"Lean diagnostics:\n{diagnostics[:4000]}",
                timeout=timeout,
            )
            transcript.append({"round": round_i, "response": response.text,
                               "elapsed_s": response.elapsed_s})
            tactics = extract_code(response.text, dedent=True)
            try:
                if tactics is None:
                    raise ValueError("no Lean tactic block")
                current = install_proof(
                    frozen_model, tactics, refutation=refutation)
            except ValueError as exc:
                diagnostics = str(exc)
                rejected.append(f"round {round_i}: {exc}")
                continue
        result = await asyncio.to_thread(
            lean.run_lean, current, timeout=min(verify_timeout, remaining))
        spent += result.duration_s
        transcript.append({"round": round_i, "verifier": result.to_dict()})
        if result.outcome is Outcome.TOOL_ERROR:
            raise RuntimeError(
                "Lean verifier failed: " + (result.stderr or "; ".join(result.errors)))
        if result.outcome is Outcome.VERIFIED:
            return ProofResult(
                True, current, round_i, "kernel-checked refutation" if refutation
                else "kernel-checked verification", verify_seconds=spent,
                rejected_rounds=rejected, transcript=transcript)
        diagnostics = "\n".join(result.errors) or result.stdout or result.stderr
        if result.outcome is Outcome.TIMEOUT:
            diagnostics = "Lean verifier timed out"
    return ProofResult(
        False, current, min(round_i, max_rounds), "no Lean proof within the budget",
        verify_seconds=spent, rejected_rounds=rejected, transcript=transcript)
