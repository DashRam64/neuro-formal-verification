# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import asyncio
import hashlib
import io
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from copilot.generated.session_events import SessionEventType

from nfv_workflow.github import Abstain
from nfv_workflow.output_probe import replay, replay_http, saved_request, validate_options


class OutputProbeTests(unittest.TestCase):
    def test_extracts_exact_request_and_rejects_changed_or_multiturn_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session" / "events.jsonl"
            path.parent.mkdir()
            prompt = json.dumps({"frozen_model": "def nfv_goal : Prop := True", "proposition": "nfv_goal"})
            events = [{"type": "user.message", "data": {"content": prompt}},
                      {"type": "system.message", "data": {"role": "system", "content": "exact system"}}]
            raw = "\n".join(json.dumps(event) for event in events).encode()
            path.write_bytes(raw)
            request = saved_request(directory, "session", hashlib.sha256(raw).hexdigest())
            self.assertEqual((request["system"], request["prompt"]), ("exact system", prompt))
            path.write_bytes(raw + b"\n")
            with self.assertRaisesRegex(Abstain, "hash changed"):
                saved_request(directory, "session", hashlib.sha256(raw).hexdigest())
            raw += b"\n" + json.dumps(events[0]).encode()
            path.write_bytes(raw)
            with self.assertRaisesRegex(Abstain, "single fresh-session"):
                saved_request(directory, "session", hashlib.sha256(raw).hexdigest())

    def test_caps_are_bounded_before_inference(self):
        for caps, timeout in [([16000, 32000], 600), ([64000], 240)]:
            validate_options(caps, timeout)
        for caps, timeout in [([16000] * 2, 600), ([16000, 32000, 64000], 600),
                              ([True], 600), ([[16000]], 600), ([128000], 600),
                              ([16000], 601)]:
            with self.subTest(caps=caps, timeout=timeout), self.assertRaises(Abstain):
                validate_options(caps, timeout)

    def test_replays_unchanged_prompts_once_per_cap_and_retains_failed_usage(self):
        class Session:
            def on(self, callback):
                self.callback = callback
                return lambda: None
            async def send_and_wait(self, prompt, timeout):
                self.callback(SimpleNamespace(type=SessionEventType.ASSISTANT_USAGE,
                                               data=SimpleNamespace(output_tokens=16000)))
                raise RuntimeError("No response was returned")
            disconnect = AsyncMock()
        client = SimpleNamespace(create_session=AsyncMock(side_effect=lambda **kwargs: Session()))
        provider = {"type": "openai", "base_url": "http://api-proxy:10002"}
        chat = SimpleNamespace(_client=client, _provider=provider)
        request = {"session_id": "original", "system": "exact system", "prompt": "exact prompt",
                   "system_sha256": "system-hash", "prompt_sha256": "prompt-hash"}
        for cap in (16000, 32000):
            result = asyncio.run(replay(chat, request, cap, 600))
            self.assertEqual(result["response"], "")
            self.assertEqual(result["error"]["type"], "RuntimeError")
            self.assertEqual(result["usage_events"][0]["output_tokens"], 16000)
        self.assertEqual(client.create_session.await_count, 2)
        for call, cap in zip(client.create_session.await_args_list, (16000, 32000)):
            self.assertEqual(call.kwargs["provider"], {**provider, "max_output_tokens": cap})
            self.assertEqual(call.kwargs["reasoning_effort"], "medium")
            self.assertEqual(call.kwargs["system_message"], {"mode": "replace", "content": "exact system"})
            self.assertEqual(call.kwargs["available_tools"], [])
        self.assertNotIn("max_output_tokens", provider)

    def test_native_sdk_override_keeps_the_same_prompt_and_explicit_cap(self):
        events = []
        class Session:
            def on(self, callback):
                events.append(callback)
                return lambda: None
            async def send_and_wait(self, prompt, timeout):
                self.prompt, self.timeout = prompt, timeout
            async def disconnect(self):
                pass
        session = Session()
        client = SimpleNamespace(create_session=AsyncMock(return_value=session))
        provider = {"type": "openai", "base_url": "http://api-proxy:10002",
                    "wire_api": "responses", "api_key": "placeholder"}
        chat = SimpleNamespace(_provider=provider, _client=client)
        request = {"session_id": "original", "system": "system", "prompt": "prompt",
                   "system_sha256": "system-hash", "prompt_sha256": "prompt-hash"}
        asyncio.run(replay(chat, request, 32000, 240, "anthropic-sdk"))
        passed = client.create_session.call_args.kwargs
        self.assertEqual(passed["provider"], {"type": "anthropic",
                         "base_url": "http://api-proxy:10002", "api_key": "placeholder",
                         "max_output_tokens": 32000})
        self.assertEqual(passed["reasoning_effort"], "medium")
        self.assertEqual(session.prompt, request["prompt"])
        self.assertEqual(session.timeout, 240)
        self.assertEqual(provider["type"], "openai")

    def test_wire_probe_changes_only_the_limit_field_and_makes_one_http_request(self):
        body = {"model": "claude-opus-5.5", "messages": [
            {"role": "system", "content": "system"}, {"role": "user", "content": "prompt"}],
                "max_tokens": 32000, "reasoning_effort": "medium"}
        request = {"session_id": "original", "system_sha256": "system-hash",
                   "prompt_sha256": "prompt-hash", "wire_sha256": "wire-hash", "wire_request": body}
        class Response(io.StringIO):
            status = 200
        response = Response(json.dumps({"choices": [{"message": {"content": '{"unproved":"bounded"}'},
                                                     "finish_reason": "stop"}],
                                        "usage": {"completion_tokens": 400}}))
        with patch("nfv_workflow.output_probe.awf_provider", return_value={
                "base_url": "http://api-proxy:10002", "api_key": "placeholder"}), \
                patch("urllib.request.urlopen", return_value=response) as send:
            result = replay_http(request, 32000, 600)
        send.assert_called_once()
        sent = json.loads(send.call_args.args[0].data)
        self.assertEqual(sent, {key: value for key, value in body.items() if key != "max_tokens"}
                         | {"max_completion_tokens": 32000})
        self.assertEqual(body["max_tokens"], 32000)
        self.assertEqual(result["response"], '{"unproved":"bounded"}')
        self.assertIsNone(result["error"])

    def test_native_probe_preserves_visible_prompts_effort_and_ignores_thinking_blocks(self):
        body = {"model": "claude-opus-5.5", "messages": [
            {"role": "system", "content": "system"}, {"role": "user", "content": "prompt"}],
                "max_tokens": 32000, "reasoning_effort": "medium"}
        request = {"session_id": "original", "system_sha256": "system-hash",
                   "prompt_sha256": "prompt-hash", "wire_sha256": "wire-hash", "wire_request": body}
        class Response(io.StringIO):
            status = 200
        response = Response(json.dumps({"content": [
            {"type": "thinking", "thinking": "not a visible answer"},
            {"type": "text", "text": '{"unproved":"bounded"}'}],
                                        "stop_reason": "end_turn", "usage": {"output_tokens": 400}}))
        with patch("nfv_workflow.output_probe.awf_provider", return_value={
                "base_url": "http://api-proxy:10002", "api_key": "placeholder"}), \
                patch("urllib.request.urlopen", return_value=response) as send:
            result = replay_http(request, 32000, 600, "anthropic")
        send.assert_called_once()
        sent = json.loads(send.call_args.args[0].data)
        self.assertEqual(send.call_args.args[0].full_url, "http://api-proxy:10002/v1/messages")
        self.assertEqual(sent["system"], "system")
        self.assertEqual(sent["messages"], body["messages"][1:])
        self.assertEqual(sent["max_tokens"], 32000)
        self.assertEqual(sent["output_config"], {"effort": "medium"})
        self.assertEqual(sent["thinking"], {"type": "adaptive"})
        self.assertEqual(result["response"], '{"unproved":"bounded"}')
        self.assertIsNone(result["error"])


if __name__ == "__main__":
    unittest.main()
