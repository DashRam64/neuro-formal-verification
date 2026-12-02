# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Whole-property Lean review with immutable models and separate kernel proofs."""

from __future__ import annotations

import hashlib
import json
import re
import textwrap
import time
from dataclasses import asdict
from pathlib import Path

from nfv.backends import lean

from . import read_prompt
from .check import Verifier
from .general_gates import NAME, validate_metadata
from .github import Abstain
from .outcomes import INVALID, ResourcesExhausted
from .source_context import check_request, diagnostics, scoped_context

SCALARS = frozenset(("Int", "Nat", "Bool", "String"))
CONSTRUCTORS = {"List": 1, "Option": 1, "Prod": 2, "Sum": 2}
CONTRACT_MARKER = "-- synth: trusted whole-property contracts\n"
SRC = re.compile(r"^\s*--\s*src:\s*([^:]+):(\d+)\s*\|\s?(.*?)\s*$")
SYNTH = re.compile(r"^\s*--\s*synth:\s*(.+)$")
SYNTH_CODE = re.compile(r"(?:import Std|def nfv_(?:domain|property|goal)\b.*)")


def value_type(typ):
    if not isinstance(typ, str) or len(typ) > 160 or not re.fullmatch(r"[A-Za-z ()]+", typ):
        raise Abstain("Unsupported Lean value type")
    tokens = re.findall(r"[A-Za-z]+|[()]", typ)

    def parse(index, depth, atom=False):
        if index >= len(tokens) or depth > 8:
            raise Abstain("Invalid or excessively nested Lean value type")
        name, index = tokens[index], index + 1
        if name == "(":
            result, index = parse(index, depth + 1)
            if index >= len(tokens) or tokens[index] != ")":
                raise Abstain("Unbalanced Lean value type")
            return result, index + 1
        if name in SCALARS:
            return (name,), index
        if name not in CONSTRUCTORS or atom:
            raise Abstain("Unsupported Lean value constructor or missing type parentheses")
        children = []
        for _ in range(CONSTRUCTORS[name]):
            child, index = parse(index, depth + 1, atom=True)
            children.append(child)
        return (name, *children), index

    result, index = parse(0, 0)
    if index != len(tokens):
        raise Abstain("Unexpected tokens in Lean value type")
    return result


def parameters(translation):
    values = translation["parameters"]
    if not isinstance(values, list) or len(values) > 20:
        raise Abstain("Lean entry requires at most 20 explicit value parameters")
    names = []
    for item in values:
        if (not isinstance(item, dict) or set(item) != {"name", "type"}
                or not NAME.fullmatch(item["name"])
                or item["name"].startswith("nfv_") or item["name"] == "result"):
            raise Abstain("Unsupported Lean parameter; preserve source domains or report a modeling limitation")
        value_type(item["type"])
        names.append(item["name"])
    if len(set(names)) != len(names):
        raise Abstain("Duplicate Lean parameters")
    value_type(translation["result_type"])
    return values


def expression(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 16000 or "\n" in value or "\r" in value:
        raise Abstain("Lean contracts require nonempty single-line expressions")
    if "--" in value or lean.source_issues(value) or re.search(r"\b(?:def|theorem|lemma|example|import)\b", value):
        raise Abstain("Unsupported command or comment in a Lean contract")
    return value


def contracts(translation):
    params = parameters(translation)
    binders = "".join(f" ({p['name']} : {p['type']})" for p in params)
    args = "".join(" " + p["name"] for p in params)
    assumptions = translation["assumptions"]
    if not isinstance(assumptions, list) or len(assumptions) > 20:
        raise Abstain("Too many Lean input conditions")
    clauses = []
    for item in assumptions:
        if (item.get("origin") != "inferred" or item.get("optional") is not False
                or not isinstance(item.get("description"), str) or not item["description"].strip()):
            raise Abstain("Lean conditions require inferred provenance; all remain frozen, not minimized")
        clauses.append(expression(item["clause"]))
    ensures = translation["original_ensures"]
    if not isinstance(ensures, list) or not 1 <= len(ensures) <= 20:
        raise Abstain("Missing complete Lean property")
    domain = " ∧ ".join(f"({clause})" for clause in clauses) or "True"
    prop = " ∧ ".join(f"({expression(clause)})" for clause in ensures)
    goal = f"nfv_domain{args} → nfv_property{args} ({translation['entry_point']}{args})"
    if params:
        goal = f"∀{binders}, {goal}"
    return (CONTRACT_MARKER + f"def nfv_domain{binders} : Prop := {domain}\n"
            "-- synth: complete selected property, never a child obligation\n"
            f"def nfv_property{binders} (result : {translation['result_type']}) : Prop := {prop}\n"
            "-- synth: universally quantified whole property under its documented domain\n"
            f"def nfv_goal : Prop := {goal}\n")


def assemble(translation):
    source = translation["model"]
    if not isinstance(source, str) or re.search(r"\bnfv_\w+\b", lean._code(source)):
        raise Abstain("Lean computation uses reserved NFV names")
    return source.rstrip() + "\n" + contracts(translation)


def validate_translation(translation, claim, bundle):
    source, entry = translation["model"], translation["entry_point"]
    if (not isinstance(source, str) or len(source) > 160000
            or any(ord(char) < 32 and char not in "\n\t" for char in source)
            or any(char in source for char in "\x85\u2028\u2029")
            or not isinstance(entry, str) or not NAME.fullmatch(entry) or entry.startswith("nfv_")):
        raise Abstain("Invalid or excessive Lean model")
    issues = lean.check_model(source, entry)
    if not issues.ok:
        raise Abstain("Lean model-validation failure: " + "; ".join(issues.violations))
    expected = contracts(translation)
    if source.count(CONTRACT_MARKER) != 1 or not source.endswith(expected):
        raise Abstain("Lean whole goal/domain differs from its trusted construction")
    computation = source.split(CONTRACT_MARKER)[0]
    if re.search(r"\bnfv_\w+\b", lean._code(computation)):
        raise Abstain("Lean computation shadows trusted contracts")
    params = parameters(translation)
    signature = "def " + entry + "".join(f" ({p['name']} : {p['type']})" for p in params)
    signature += f" : {translation['result_type']} :="
    if not any(line.startswith(signature) for line in lean._code(computation).splitlines()):
        raise Abstain("Lean entry signature differs from its recorded value parameters")
    names = set(re.findall(r"(?m)^def (\w+)\b", lean._code(computation))) - {entry}
    return validate_metadata(translation, claim, bundle, source, src=SRC, synth=SYNTH,
                             synth_code=SYNTH_CODE, comment="--", helper_names=names)


def literal(value, typ):
    remaining = 4096

    def text(tree):
        return tree[0] + "".join(" " + (text(child) if len(child) == 1 else f"({text(child)})")
                                for child in tree[1:])

    def encode(item, tree):
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise Abstain("Lean witness exceeds the concrete value-size budget")
        name = tree[0]
        if name == "Bool" and type(item) is bool:
            return "true" if item else "false"
        if name in ("Int", "Nat") and type(item) is int and abs(item) <= 2**128 and (name != "Nat" or item >= 0):
            return f"({item} : {name})"
        if name == "String" and isinstance(item, str) and len(item) <= 1000:
            if any(0xD800 <= ord(char) <= 0xDFFF for char in item):
                raise Abstain("Lean String witness contains a non-scalar Unicode code point")
            remaining -= len(item)
            if remaining < 0:
                raise Abstain("Lean witness exceeds the concrete value-size budget")
            return "(String.mk [" + ", ".join(f"Char.ofNat {ord(char)}" for char in item) + "])"
        if name == "List" and isinstance(item, list) and len(item) <= 100:
            return "([" + ", ".join(encode(child, tree[1]) for child in item) + f"] : {text(tree)})"
        if name == "Option":
            if item is None:
                return f"(none : {text(tree)})"
            if isinstance(item, dict) and set(item) == {"some"}:
                return f"(some {encode(item['some'], tree[1])} : {text(tree)})"
        if name == "Prod" and isinstance(item, list) and len(item) == 2:
            return f"({encode(item[0], tree[1])}, {encode(item[1], tree[2])})"
        if name == "Sum" and isinstance(item, dict) and len(item) == 1:
            for tag, child in zip(("inl", "inr"), tree[1:]):
                if tag in item:
                    return f"(Sum.{tag} {encode(item[tag], child)} : {text(tree)})"
        raise Abstain("Lean witness must give concrete type-correct JSON values, not expressions")

    return encode(value, value_type(typ))


def domain_goal(translation):
    params = parameters(translation)
    args = "".join(" " + p["name"] for p in params)
    binders = "".join(f" ({p['name']} : {p['type']})" for p in params)
    return f"∃{binders}, nfv_domain{args}" if params else "nfv_domain"


def witness_goal(translation):
    params, witness = parameters(translation), translation["witness"]
    if not isinstance(witness, dict) or set(witness) != {p["name"] for p in params}:
        raise Abstain("Lean witness must bind every input exactly once")
    args = "".join(" " + literal(witness[p["name"]], p["type"]) for p in params)
    return f"nfv_domain{args} ∧ ¬ nfv_property{args} ({translation['entry_point']}{args})"


def proof_source(model, tactics, proposition):
    source = lean.install_proof(model, tactics)
    return source.replace("\ntheorem nfv_proof : nfv_goal := by\n",
                          f"\ntheorem nfv_proof : {proposition} := by\n", 1)


class Lean(Verifier):
    extension = "lean"

    def resolve(self, source, directory):
        return self.run(source, Path(directory), operation="lean-resolve")

    def prove(self, source, directory, proposition):
        return self.run(source, Path(directory), operation="lean-prove", filter_symbol=proposition)


def accepted(result):
    return (result.get("outcome") == "verified" and result.get("exit_code") == 0
            and result.get("mode") == "unbounded" and isinstance(result.get("axioms"), list)
            and set(result["axioms"]) <= lean._AXIOMS)


async def run_property(claim, bundle, chat, directory, limits, verifier=None):
    from .general import LANGUAGE_GUIDES, ToolFailure, json_answer, save

    verifier = verifier or Lean(limits.verifier_timeout)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "translation.json").unlink(missing_ok=True)
    started = time.monotonic()
    transcript, proof_log, refutation_log = [], [], []
    counters = {"translation_calls": 1, "syntax_repairs": 0, "proof_repairs": 0,
                "verification_repairs": 0, "witness_attempts": 0}
    system = read_prompt("lean_prompt.txt")
    context = {"identity": bundle["identity"], "claim": claim,
               "language_semantics": LANGUAGE_GUIDES[claim["language"]], **scoped_context(bundle, claim)}
    save(directory / "source-context.json", context)

    def budget():
        remaining = limits.entry_seconds - (time.monotonic() - started)
        if remaining <= 0:
            raise ResourcesExhausted("Lean per-property wall-time budget exhausted")
        return remaining

    def tool(result):
        if result.get("outcome") == "tool_error":
            raise ToolFailure("Lean execution failed: " + str(result.get("stderr") or result.get("errors"))[:2000])

    async def ask(stage, request):
        prompt = json.dumps(request, ensure_ascii=False)
        check_request(system, prompt, stage)
        response = await chat.ask(system, prompt, timeout=min(limits.model_timeout, budget()))
        record = {"stage": stage, "response": response.text}
        for field in ("model", "input_tokens", "output_tokens", "api_calls", "nano_aiu"):
            if hasattr(response, field):
                record[field] = getattr(response, field)
        transcript.append(record)
        save(directory / "model-transcript.json", transcript)
        try:
            return json_answer(response.text, draft=stage in ("translation", "syntax-repair"))
        except json.JSONDecodeError as exc:
            diagnostic = "Response must be a single JSON object without surrounding prose: " + str(exc)
            save(directory / "response-errors" / f"{len(transcript)}.json",
                 {"stage": stage, "diagnostic": diagnostic})
            if stage in ("translation", "syntax-repair"):
                return {"response_error": diagnostic}
            raise

    declined = set()
    draft = await ask("translation", {"instruction": "Translate the whole selected property into Lean.",
                                      "source_context": context})
    for attempt in range(limits.syntax_rounds + 1):
        budget()
        repeated_refusal = False
        try:
            if isinstance(draft, dict) and set(draft) == {"response_error"}:
                raise Abstain(str(draft["response_error"]))
            if isinstance(draft, dict) and draft.get("failure") == INVALID:
                diagnostic = str(draft.get("diagnostic", "No usable model was produced"))
                repeated_refusal = diagnostic in declined
                declined.add(diagnostic)
                raise Abstain(diagnostic)
            translation = {**draft, "backend": "lean", "model": assemble(draft)}
            mapped = validate_translation(translation, claim, bundle)
            scope = context["source_scope"]
            if not scope["first"] <= translation["source_span"][0] <= translation["source_span"][1] <= scope["last"]:
                raise Abstain("Lean translation escapes the selected function")
            if any(path not in context["sources"] for path in translation["required_context"]):
                raise Abstain("Lean translation requires source outside its supplied context")
            anchors = [(row["path"], row["line"]) for row in mapped]
            anchors += [(item["source"]["path"], line) for item in translation["environment"]
                        for line in item["source"]["lines"]]
            for path, line in anchors:
                ranges = context["sources"].get(path, {}).get("ranges", [])
                if not any(low <= line <= high for low, high in ranges):
                    raise Abstain("Lean provenance escapes the supplied captured source ranges")
            if isinstance(verifier, Lean):
                verifier.timeout = min(limits.verifier_timeout, budget())
            result = verifier.resolve(translation["model"], directory / f"syntax-{attempt}")
            tool(result)
        except (Abstain, KeyError, TypeError, ValueError) as exc:
            result = {"outcome": "audit_failure", "stderr": str(exc)}
        save(directory / "drafts" / f"{attempt}.json", {"translation": draft, "typecheck": result})
        if repeated_refusal:
            raise Abstain("Repeated Lean translation refusal; no further draft calls: " + diagnostic[:2000])
        if result.get("outcome") == "verified" and result.get("exit_code") == 0 and result.get("mode") == "typecheck":
            break
        if result.get("outcome") == "timeout":
            raise ResourcesExhausted("Lean type checking exceeded its time budget")
        if attempt == limits.syntax_rounds:
            raise Abstain("Lean type-check/model-validation failure: " + str(
                result.get("errors") or result.get("stderr") or result.get("stdout"))[:2000])
        counters["syntax_repairs"] += 1
        draft = await ask("syntax-repair", {
            "instruction": "Return a complete corrected draft JSON. Preserve the immutable source property "
                           "and all its obligations; do not narrow inputs or replace unsupported semantics "
                           "by a successful abstraction. If translation was declined, reconsider the "
                           "specific limitation using the captured documented domain and a faithful supported "
                           "representation; return a complete translation or a specific explicit failure, "
                           "never invented semantics. If the same unsupported limitation remains, repeat "
                           "the earlier failure diagnostic verbatim, not a rephrasing. "
                           "This is the last stage allowed to change computation.",
            "source_context": context, "draft": draft, "typecheck": diagnostics(result)})
    model = translation["model"]
    save(directory / "translation.json", translation)
    definitions = ", ".join(re.findall(r"(?m)^def (\w+)\b", lean._code(model)))

    async def prove(stage, proposition, initial=None, *, repairs, verification=False, search=None):
        tactics = initial or f"simp [{definitions}]\n<;> omega"
        attempt = 0
        while True:
            budget()
            try:
                source = proof_source(model, tactics, proposition)
                if isinstance(verifier, Lean):
                    verifier.timeout = min(limits.verifier_timeout, budget())
                result = verifier.prove(source, directory / stage / str(attempt), proposition)
                tool(result)
            except ValueError as exc:
                raise Abstain("Invalid Lean proof repair: " + str(exc)) from exc
            proof_log.append({"stage": stage, "proposition": proposition, "source": source, "result": result})
            save(directory / "proof-log.json", proof_log)
            if verification:
                save(directory / "verification-search.json", [
                    record for record in proof_log if record["stage"] in ("verification", "input-domain")])
            if search is not None:
                search["checks"].append(proof_log[-1])
                search["last_check"] = diagnostics(result)
                save(directory / "refutation-search.json", refutation_log)
            if accepted(result):
                return {"proposition": proposition, "tactics": tactics, "source": source, "result": result,
                        "evidence": f"{claim['id']}/{stage}/{attempt}/model.lean",
                        "sha256": hashlib.sha256(source.encode()).hexdigest()}
            diagnostic = diagnostics(result)
            while attempt < repairs:
                counters["verification_repairs" if verification else "proof_repairs"] += 1
                attempt += 1
                try:
                    response = await ask("verification-repair" if verification else "proof-repair", {
                        "instruction": "Return ONLY {\"tactics\":\"indented Lean tactic body\"}, or "
                                       "{\"unproved\":\"specific reason\"} if this proof cannot be completed. "
                                       "An unproved response is inconclusive, not proof of the opposite. "
                                       "Never change the frozen model, whole property, domain, witness or "
                                       "theorem statement. Use bundled Std, no Mathlib, commands, sorry or "
                                       "extra axioms. No prose or Markdown outside the JSON object.",
                        "source_context": context, "frozen_model": model, "proposition": proposition,
                        "previous_tactics": tactics, "diagnostics": diagnostic})
                except json.JSONDecodeError as exc:
                    diagnostic = {"response_error": str(exc),
                                  "previous_response": transcript[-1]["response"][:2000]}
                    continue
                if (isinstance(response, dict) and set(response) == {"unproved"}
                        and isinstance(response["unproved"], str) and response["unproved"].strip()):
                    save(directory / stage / "unproved.json", {"diagnostic": response["unproved"]})
                    if search is not None:
                        search["diagnostic"] = response["unproved"]
                        save(directory / "refutation-search.json", refutation_log)
                    if result.get("outcome") == "timeout" and stage == "input-domain":
                        raise ResourcesExhausted(f"Lean {stage} exceeded its verifier budget")
                    return None
                if not isinstance(response, dict) or set(response) != {"tactics"} or not isinstance(response["tactics"], str):
                    raise Abstain("Lean proof repair attempted to replace frozen computation or metadata")
                tactics = response["tactics"]
                break
            else:
                if result.get("outcome") == "timeout" and stage == "input-domain":
                    raise ResourcesExhausted(f"Lean {stage} exceeded its verifier budget")
                return None

    positive = await prove("verification", "nfv_goal", repairs=limits.proof_rounds_verif, verification=True)
    if positive:
        domain = await prove("input-domain", domain_goal(translation),
                             repairs=limits.proof_rounds_verif - counters["verification_repairs"],
                             verification=True)
        if domain is None:
            raise Abstain("No feasible input was established for the frozen Lean domain")
        kind, proof, checks = "conditional-model-verification", positive, {"input_domain": domain}
    else:
        rounds, remainder = divmod(limits.proof_rounds, limits.num_refut)
        seen_witnesses, valid_candidates = set(), 0
        verification_result = diagnostics(proof_log[-1]["result"])
        for candidate in range(limits.num_refut):
            counters["witness_attempts"] += 1
            repair_budget = rounds + (candidate < remainder)
            try:
                response = await ask("witness", {
                    "instruction": "Return ONLY witness, explanation and optional presentation in one JSON "
                                   "object, without surrounding prose or Markdown. Bind EVERY input "
                                   "to a type-correct concrete JSON value using the supported value encodings, "
                                   "different from every previous witness. Do not change any frozen model metadata.",
                    "source_context": context, "translation": translation, "verification": verification_result,
                    "previous_attempts": [
                        {key: value for key, value in record.items()
                         if key in ("witness", "diagnostic", "last_check")} for record in refutation_log]})
            except json.JSONDecodeError as exc:
                refutation_log.append({"witness": None, "repair_budget": repair_budget, "checks": [],
                                       "diagnostic": "Malformed Lean witness JSON: " + str(exc)})
                save(directory / "refutation-search.json", refutation_log)
                continue
            if (not isinstance(response, dict) or not {"witness", "explanation"} <= set(response)
                    or set(response) - {"witness", "explanation", "presentation"}):
                raise Abstain("Lean witness response attempted to replace frozen translation metadata")
            candidate_translation = {**translation, **response}
            record = {"witness": response["witness"], "repair_budget": repair_budget, "checks": []}
            refutation_log.append(record)
            save(directory / "refutation-search.json", refutation_log)
            key = json.dumps(response["witness"], sort_keys=True)
            if key in seen_witnesses:
                record["diagnostic"] = "Repeated witness; no duplicate proof checks performed"
                save(directory / "refutation-search.json", refutation_log)
                continue
            seen_witnesses.add(key)
            try:
                statement = witness_goal(candidate_translation)
            except (Abstain, TypeError) as exc:
                record["diagnostic"] = str(exc)
                save(directory / "refutation-search.json", refutation_log)
                continue
            valid_candidates += 1
            repairs_before = counters["proof_repairs"]
            witness = await prove(f"witness-{candidate}", statement, repairs=repair_budget, search=record)
            if witness is None:
                continue
            args = "".join(" " + literal(response["witness"][p["name"]], p["type"])
                           for p in parameters(translation))
            tactics = ("intro h\nunfold nfv_goal at h\n"
                       f"have violation : {statement} := by\n"
                       + textwrap.indent(textwrap.dedent(witness["tactics"]).strip(), "  ")
                       + f"\nexact violation.2 (h{args} violation.1)")
            remaining = repair_budget - (counters["proof_repairs"] - repairs_before)
            negative = await prove(f"refutation-{candidate}", "Not nfv_goal", initial=tactics,
                                   repairs=remaining, search=record)
            if negative is None:
                continue
            translation = candidate_translation
            save(directory / "translation.json", translation)
            kind, proof, checks = "conditional-model-refutation", negative, {"witness": witness}
            break
        else:
            if not valid_candidates:
                raise Abstain("No type-correct Lean witness: " + refutation_log[-1]["diagnostic"])
            raise ResourcesExhausted("Lean witnessed whole-property refutation did not succeed")
    evidence = {"kind": kind, "backend": "lean", "candidate": claim, "translation": translation,
                "source_map": mapped, "model": proof["source"], "model_sha256": proof["sha256"],
                "proof": proof, "checks": checks, "result": proof["result"], "evidence": proof["evidence"],
                "retained_assumptions": list(range(len(translation["assumptions"]))),
                "counters": counters, "limits": asdict(limits),
                "verification_log": [record for record in proof_log
                                     if record["stage"] in ("verification", "input-domain")],
                "refutation_log": refutation_log}
    save(directory / ("verified.json" if positive else "finding.json"), evidence)
    return evidence


def validate_evidence(evidence, bundle):
    """Static trusted-publisher replay; never starts proof search or executes PR code."""
    from .general import select_properties

    claim, translation = evidence["candidate"], evidence["translation"]
    if select_properties([claim], bundle)[0]["id"] != claim["id"]:
        raise Abstain("Lean property identity changed")
    mapped = validate_translation(translation, claim, bundle)
    if translation.get("backend") != "lean" or mapped != evidence["source_map"]:
        raise Abstain("Lean backend or source provenance changed")
    verified = evidence["kind"] == "conditional-model-verification"
    if not verified and evidence["kind"] != "conditional-model-refutation":
        raise Abstain("Unexpected Lean evidence kind")
    expected = {"input_domain": domain_goal(translation)} if verified else {"witness": witness_goal(translation)}
    if set(evidence["checks"]) != set(expected):
        raise Abstain("Missing Lean input-domain or witness proof")
    records = [(evidence["proof"], "nfv_goal" if verified else "Not nfv_goal")]
    records += [(evidence["checks"][name], goal) for name, goal in expected.items()]
    for proof, goal in records:
        source = proof_source(translation["model"], proof["tactics"], goal)
        if (proof["proposition"] != goal or proof["source"] != source
                or proof["sha256"] != hashlib.sha256(source.encode()).hexdigest()
                or not accepted(proof["result"])):
            raise Abstain("Lean frozen model, theorem, hash or kernel-axiom evidence changed")
    if (evidence["model"] != evidence["proof"]["source"]
            or evidence["model_sha256"] != evidence["proof"]["sha256"]
            or evidence["result"] != evidence["proof"]["result"]
            or evidence["evidence"] != evidence["proof"]["evidence"]
            or evidence["retained_assumptions"] != list(range(len(translation["assumptions"])))):
        raise Abstain("Lean publication differs from its accepted whole-property evidence")
    return mapped
