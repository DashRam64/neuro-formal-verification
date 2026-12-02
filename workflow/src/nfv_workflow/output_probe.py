# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Bounded replay of saved model requests; never produces benchmark outcomes."""

import argparse
import asyncio
import hashlib
import json
import time
from pathlib import Path

from copilot.generated.session_events import SessionEventType

from .chat import WorkflowChat
from .cli import awf_provider, load, save
from .general import json_answer
from .github import Abstain
from .lean_review import Lean, proof_source


def saved_request(directory, session_id, expected_hash):
    matches = list(Path(directory).glob(f"**/{session_id}/events.jsonl"))
    if len(matches) != 1:
        raise Abstain("Expected exactly one saved probe session")
    raw = matches[0].read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_hash:
        raise Abstain("Saved probe session hash changed")
    events = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
    users = [event["data"]["content"] for event in events if event["type"] == "user.message"]
    systems = [event["data"]["content"] for event in events
               if event["type"] == "system.message" and event["data"].get("role") == "system"]
    if len(users) != 1 or len(systems) != 1:
        raise Abstain("Probe requires a single fresh-session request and system message")
    request = json.loads(users[0])
    if not isinstance(request.get("frozen_model"), str) or request.get("proposition") != "nfv_goal":
        raise Abstain("Probe requires a saved whole-goal Lean proof request")
    return {"session_id": session_id, "events_sha256": expected_hash,
            "system": systems[0], "prompt": users[0],
            "system_sha256": hashlib.sha256(systems[0].encode()).hexdigest(),
            "prompt_sha256": hashlib.sha256(users[0].encode()).hexdigest()}


def validate_options(caps, timeout):
    if (not isinstance(caps, list) or not 1 <= len(caps) <= 2
            or any(type(cap) is not int or cap not in (16000, 32000, 64000) for cap in caps)
            or len(set(caps)) != len(caps)
            or type(timeout) is not int or not 240 <= timeout <= 600):
        raise Abstain("Probe permits one or two distinct 16k/32k/64k caps and a 240..600 second deadline")


async def replay(chat, request, cap, timeout):
    provider = {**chat._provider, "max_output_tokens": cap}
    session = await chat._client.create_session(
        model="claude-opus-5.5", reasoning_effort="medium", available_tools=[],
        system_message={"mode": "replace", "content": request["system"]}, provider=provider)
    text, usage = [], []

    def event_received(event):
        if event.type == SessionEventType.ASSISTANT_MESSAGE:
            content = getattr(event.data, "content", None)
            if content:
                text.append(content)
        elif event.type == SessionEventType.ASSISTANT_USAGE:
            usage.append({key: getattr(event.data, key, None) for key in
                          ("input_tokens", "output_tokens", "reasoning_tokens")})

    unsubscribe = session.on(event_received)
    started = time.monotonic()
    result = {"session_id": request["session_id"], "max_output_tokens": cap,
              "reasoning_effort": "medium", "timeout_seconds": timeout,
              "system_sha256": request["system_sha256"], "prompt_sha256": request["prompt_sha256"],
              "usage_events": usage, "error": None}
    try:
        await session.send_and_wait(request["prompt"], timeout=timeout)
    except Exception as exc:
        result["error"] = {"type": type(exc).__name__, "message": str(exc)}
        if isinstance(exc, TimeoutError):
            await session.abort()
    finally:
        result["elapsed_seconds"] = time.monotonic() - started
        unsubscribe()
        await session.disconnect()
    result["response"] = "\n".join(text).strip()
    return result


async def run(payload_path, output, caps, timeout):
    validate_options(caps, timeout)
    payload = load(payload_path)
    if payload.get("diagnostic_only") is not True or len(payload["requests"]) != 2:
        raise Abstain("Expected exactly two diagnostic requests")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    save(output / "requests.json", payload)
    summary = {"diagnostic_only": True, "completed": False, "model": "claude-opus-5.5",
               "caps": caps, "timeout_seconds": timeout, "rows": []}
    save(output / "summary.json", summary)
    async with WorkflowChat(model="claude-opus-5.5", concurrency=1, provider=awf_provider()) as chat:
        for index, request in enumerate(payload["requests"]):
            for cap in caps:
                result = await replay(chat, request, cap, timeout)
                directory = output / f"{index}-{cap}"
                save(directory / "response.json", result)
                if result["response"]:
                    try:
                        answer = json_answer(result["response"])
                        if set(answer) == {"tactics"} and isinstance(answer["tactics"], str):
                            frozen = json.loads(request["prompt"])
                            source = proof_source(frozen["frozen_model"], answer["tactics"], "nfv_goal")
                            result["proof_check"] = Lean(60).prove(source, directory / "proof", "nfv_goal")
                        elif (set(answer) == {"unproved"} and isinstance(answer["unproved"], str)
                              and answer["unproved"].strip()):
                            result["unproved"] = answer["unproved"]
                        else:
                            raise ValueError("Expected tactics or an explicit unproved response")
                    except (ValueError, TypeError) as exc:
                        result["response_error"] = str(exc)
                summary["rows"].append(result)
                save(output / "summary.json", summary)
                print(json.dumps({key: result[key] for key in
                                  ("session_id", "max_output_tokens", "elapsed_seconds", "usage_events", "error")}
                                 | {"response_characters": len(result["response"])}), flush=True)
    summary["completed"] = True
    save(output / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("--first", required=True)
    prepare.add_argument("--second", required=True)
    prepare.add_argument("--out", required=True)
    prepare.add_argument("--caps", required=True)
    prepare.add_argument("--timeout", type=int, required=True)
    execute = commands.add_parser("run")
    execute.add_argument("--payload", required=True)
    execute.add_argument("--out", required=True)
    execute.add_argument("--caps", required=True)
    execute.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    caps = json.loads(args.caps)
    validate_options(caps, args.timeout)
    if args.command == "prepare":
        first = saved_request(args.first, "b53d3018-f1e9-4bcb-a37a-097fa023689d",
                              "42910e78b927310ca7611dd0c013ff1487689bd3153ad1dcd887beac2720a30d")
        second = saved_request(args.second, "08068907-b438-41a5-81cf-ca86ce894455",
                               "c5ce96523fc639e2318995f12b525f89665f668e26c92cd1d587e315418c8d5e")
        save(args.out, {"diagnostic_only": True, "source_runs": [46814589545, 46841437537],
                        "requests": [first, second]})
        print(json.dumps(caps))
    else:
        asyncio.run(run(args.payload, args.out, caps, args.timeout))


if __name__ == "__main__":
    main()
