# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Native Lean proofs for optional enrichments of accepted refutations."""

from pathlib import Path
import re

from nfv.backends import lean

from . import followups
from .general import require_tool
from .github import Abstain
from .lean_review import Lean, accepted, domain_goal, expression, literal, parameters, proof_source


def interface(finding):
    translation = finding["translation"]
    params = parameters(translation)
    binders = "".join(f" ({p['name']} : {p['type']})" for p in params)
    args = "".join(" " + p["name"] for p in params)
    witness = "".join(" " + literal(translation["witness"][p["name"]], p["type"]) for p in params)
    return translation, binders, args, witness


def projection(finding, value):
    goal = expression(value["goal"])
    if goal.strip() in ("True", "False") or re.search(r"\bnfv_\w+\b", lean._code(goal)):
        raise Abstain("Projection cannot be constant or refer to trusted NFV contracts")
    label = followups.bounded_text(value["property"], 1000)
    if len(label) >= len(finding["candidate"]["property"]):
        raise Abstain("Proposed property is not shorter")
    return label, goal, projection_goals(finding, goal)


def projection_goals(finding, goal):
    translation, binders, args, witness = interface(finding)
    result = f" (result : {translation['result_type']})"
    predicate = f"(fun{binders}{result} => ({goal}))"
    entry = translation["entry_point"]
    projected = f"({predicate}{args} ({entry}{args}))"
    whole = f"nfv_domain{args} → {projected}"
    if binders:
        whole = f"∀{binders}, {whole}"
    return {
        "entailment": f"∀{binders}{result}, nfv_domain{args} → nfv_property{args} result → ({goal})",
        "refutation": f"Not ({whole})",
        "input_domain": f"nfv_domain{witness} ∧ ¬ ({predicate}{witness} ({entry}{witness}))",
    }


def fix_goals(finding):
    translation, _, _, witness = interface(finding)
    return {
        "full_property": "nfv_goal",
        "input_domain": domain_goal(translation),
        "witness": f"nfv_domain{witness} ∧ nfv_property{witness} ({translation['entry_point']}{witness})",
        "witness_input_domain": f"nfv_domain{witness}",
    }


def body_span(model, translation):
    # Mask literals/comments without moving offsets or exposing declarations in strings.
    code = re.sub(
        r"""'(?:\\.|[^'\r\n\\])'|"(?:\\.|[^"\\])*"|--[^\n]*""",
        lambda match: "".join("\n" if c == "\n" else " " if match[0].startswith("--") else "x"
                              for c in match[0]),
        model,
    )
    signature = "def " + translation["entry_point"]
    signature += "".join(f" ({p['name']} : {p['type']})" for p in parameters(translation))
    signature += f" : {translation['result_type']} :="
    declaration = re.search(rf"(?m)^{re.escape(signature)}", code)
    if declaration is None:
        raise Abstain("Missing canonical Lean repair entry declaration")
    following = re.search(r"(?m)^def \w+\b", code[declaration.end():])
    limit = declaration.end() + following.start() if following else len(code)
    end = len(code[:limit].rstrip())
    if end <= declaration.end():
        raise Abstain("Missing Lean repair entry body")
    return declaration.end(), end


def repaired_model(finding, body):
    if (not isinstance(body, str) or not body.strip() or len(body) > 160000
            or any(ord(c) < 32 and c not in "\n\t" for c in body)
            or any(c in body for c in "\x85\u2028\u2029")):
        raise Abstain("Repair needs a bounded nonempty Lean entry body")
    code = lean._code(body)
    if (lean.source_issues(body) or not code.strip()
            or re.search(r"\b(?:def|theorem|lemma|example|import|mutual|where|nfv_\w*)\b", code)):
        raise Abstain("Lean repair cannot introduce declarations, proof escapes or trusted-contract references")
    translation = finding["translation"]
    original = translation["model"]
    first, last = body_span(original, translation)
    model = original[:first] + body.rstrip() + original[last:]
    new_first, new_last = body_span(model, translation)
    if original[:first] != model[:new_first] or original[last:] != model[new_last:]:
        raise Abstain("Lean repair changed a signature, goal, input domain or helper")
    issues = lean.check_model(model, translation["entry_point"])
    if not issues.ok:
        raise Abstain("Lean repair model-validation failure: " + "; ".join(issues.violations))
    return model


def prove_checks(model, goals, value, directory, verifier):
    tactics = value.get("tactics")
    if not isinstance(tactics, dict) or set(tactics) != set(goals):
        raise Abstain("Lean follow-up requires tactic bodies for every trusted proof obligation")
    checks = {}
    for name, goal in goals.items():
        body = followups.bounded_text(tactics[name], 16000)
        source = proof_source(model, body, goal)
        result = verifier.prove(source, directory / name, goal)
        require_tool(result)
        checks[name] = {"proposition": goal, "tactics": body, "source": source,
                        "sha256": followups.sha256(source), "result": result}
    return checks


def validate_checks(model, goals, value):
    checks, tactics = value["checks"], value["tactics"]
    if (not isinstance(tactics, dict) or set(tactics) != set(goals)
            or set(checks) != set(goals)):
        raise Abstain("Lean follow-up is missing a trusted proof obligation")
    for name, goal in goals.items():
        body = followups.bounded_text(tactics[name], 16000)
        source = proof_source(model, body, goal)
        proof = checks[name]
        if (proof.get("proposition") != goal or proof.get("tactics") != body
                or proof.get("source") != source or proof.get("sha256") != followups.sha256(source)
                or not isinstance(proof.get("result"), dict) or not accepted(proof["result"])):
            raise Abstain("Lean follow-up lacks bound theorem, frozen-model or kernel-axiom evidence")


def check_simplification(finding, value, directory, verifier):
    label, goal, goals = projection(finding, value)
    checks = prove_checks(finding["translation"]["model"], goals, value, directory, verifier)
    return {
        "status": "checked" if all(accepted(p["result"]) for p in checks.values()) else "not-established",
        "property": label, "goal": goal, "tactics": value["tactics"], "checks": checks,
        "model_sha256": checks["refutation"]["sha256"],
        "entailment_sha256": checks["entailment"]["sha256"],
    }


def check_fix(finding, bundle, value, directory, verifier):
    model = repaired_model(finding, value["body"])
    description = followups.bounded_text(value["description"])
    caveat = followups.bounded_text(value["caveat"])
    patch, original_hash, patched_hash = followups.source_patch(finding, bundle, value)
    checks = prove_checks(model, fix_goals(finding), value, directory, verifier)
    Path(directory).mkdir(parents=True, exist_ok=True)
    (directory / "candidate.patch").write_text(patch, encoding="utf-8", newline="\n")
    return {
        "status": "checked" if all(accepted(p["result"]) for p in checks.values()) else "not-established",
        "description": description, "caveat": caveat, "body": value["body"],
        "old": value["old"], "new": value["new"], "tactics": value["tactics"], "checks": checks,
        "patch": patch, "patch_sha256": followups.sha256(patch), "model_sha256": followups.sha256(model),
        "source_sha256": original_hash, "patched_source_sha256": patched_hash,
    }


def validate_simplification(finding, value):
    _, _, goals = projection(finding, value)
    validate_checks(finding["translation"]["model"], goals, value)
    if (value.get("model_sha256") != value["checks"]["refutation"]["sha256"]
            or value.get("entailment_sha256") != value["checks"]["entailment"]["sha256"]):
        raise Abstain("Shorter Lean property differs from its checked evidence")


def validate_fix(finding, bundle, value):
    model = repaired_model(finding, value["body"])
    patch, original_hash, patched_hash = followups.source_patch(finding, bundle, value)
    followups.bounded_text(value["description"])
    followups.bounded_text(value["caveat"])
    validate_checks(model, fix_goals(finding), value)
    if (value.get("model_sha256") != followups.sha256(model) or value.get("patch") != patch
            or value.get("patch_sha256") != followups.sha256(patch)
            or value.get("source_sha256") != original_hash or value.get("patched_source_sha256") != patched_hash):
        raise Abstain("Lean fix differs from its unchanged-property and non-vacuous witness evidence")


def context(finding):
    translation = finding["translation"]
    return {
        "entry_point": translation["entry_point"], "parameters": translation["parameters"],
        "result_type": translation["result_type"], "fix_goals": fix_goals(finding),
        "simplification_goal_templates": projection_goals(finding, "PROJECTED_PROPERTY"),
    }
