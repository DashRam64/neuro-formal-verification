# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import asyncio
from contextlib import redirect_stdout
import io
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, call, patch


class WorkflowChatTests(unittest.TestCase):
    def test_transient_service_error_retries_without_changing_the_request(self):
        from nfv.shared.copilot_client import LLMResponse, usage_scope
        from nfv_workflow.chat import WorkflowChat
        chat = WorkflowChat(model="test-model")
        chat._client = object()
        error = RuntimeError("CAPIError: 503 Service unavailable")
        response = LLMResponse(text="checked response", model="test-model", elapsed_s=1)
        with patch.object(chat, "_ask_once", new=AsyncMock(side_effect=[error, response])) as ask, \
                patch("asyncio.sleep", new=AsyncMock()) as sleep, usage_scope() as usage:
            self.assertIs(asyncio.run(chat.ask("system", "property", timeout=240)), response)
        self.assertEqual(ask.await_args_list, [
            call("system", "property", 240),
            call("system", "property", 240)])
        sleep.assert_awaited_once_with(2)
        self.assertEqual(chat.usage.transport_retries, 1)
        self.assertEqual(usage.transport_retries, 1)

    def test_empty_provider_response_fails_without_automatic_paid_retries(self):
        from nfv_workflow.chat import WorkflowChat
        from nfv_workflow.outcomes import InferenceFailure
        chat = WorkflowChat(model="test-model")
        chat._client = object()
        error = RuntimeError(
            "Session error: No response was returned. Send your message again to retry.")
        with patch.object(chat, "_ask_once", new=AsyncMock(side_effect=error)) as ask, \
                patch("asyncio.sleep", new=AsyncMock()) as sleep:
            with self.assertRaisesRegex(InferenceFailure, "No response was returned"):
                asyncio.run(chat.ask("system", "property"))
        ask.assert_awaited_once()
        sleep.assert_not_awaited()
        self.assertEqual(chat.usage.transport_retries, 0)

    def test_blank_success_response_is_an_infrastructure_failure(self):
        from nfv.shared.copilot_client import LLMResponse
        from nfv_workflow.chat import WorkflowChat
        from nfv_workflow.outcomes import InferenceFailure
        chat = WorkflowChat(model="test-model")
        chat._client = object()
        with patch.object(chat, "_ask_once", new=AsyncMock(
                return_value=LLMResponse(text=" \n ", model="test-model", elapsed_s=1))) as ask:
            with self.assertRaisesRegex(InferenceFailure, "empty response"):
                asyncio.run(chat.ask("system", "property"))
        ask.assert_awaited_once()

    def test_provider_errors_fail_infrastructure_without_retrying_a_denial(self):
        from nfv_workflow.chat import WorkflowChat
        from nfv_workflow.outcomes import InferenceFailure
        chat = WorkflowChat(model="test-model")
        chat._client = object()
        error = RuntimeError("Authentication failed with provider (HTTP 403)")
        with patch.object(chat, "_ask_once", new=AsyncMock(side_effect=error)) as ask:
            with self.assertRaisesRegex(InferenceFailure, "HTTP 403"):
                asyncio.run(chat.ask("system", "property"))
        ask.assert_awaited_once()

    def test_request_timeouts_remain_property_resource_exhaustion(self):
        from nfv_workflow.chat import WorkflowChat
        chat = WorkflowChat(model="test-model")
        chat._client = object()
        with patch.object(chat, "_ask_once", new=AsyncMock(side_effect=TimeoutError("model deadline"))):
            with self.assertRaisesRegex(TimeoutError, "model deadline"):
                asyncio.run(chat.ask("system", "property"))

    def test_sandbox_clients_connect_to_the_harness_owned_sidecar_without_spawning_cli(self):
        from nfv_workflow.chat import WorkflowChat
        client = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
        environment = {"GITHUB_AW": "true", "COPILOT_SDK_URI": "http://127.0.0.1:3002",
                       "COPILOT_CONNECTION_TOKEN": "per-run-test-token"}
        provider = {"type": "openai", "base_url": "http://api-proxy:12345", "api_key": "placeholder"}
        async def exercise():
            async with WorkflowChat(model="test-model", provider=provider):
                pass
        with patch.dict(os.environ, environment, clear=True), \
                patch("nfv_workflow.chat.CopilotClient", return_value=client) as constructor:
            asyncio.run(exercise())
        connection = constructor.call_args.kwargs["connection"]
        self.assertEqual(connection.url, environment["COPILOT_SDK_URI"])
        self.assertEqual(connection.connection_token, environment["COPILOT_CONNECTION_TOKEN"])
        client.start.assert_awaited_once()
        client.stop.assert_awaited_once()

    def test_sidecar_without_connection_token_fails_before_startup(self):
        from nfv_workflow.chat import WorkflowChat
        from nfv_workflow.github import Abstain
        with patch.dict(os.environ, {"GITHUB_AW": "true", "COPILOT_SDK_URI": "http://127.0.0.1:3002"},
                        clear=True), patch("nfv_workflow.chat.CopilotClient") as constructor:
            with self.assertRaisesRegex(Abstain, "connection token"):
                asyncio.run(WorkflowChat(model="test-model", provider={"type": "openai"}).start())
        constructor.assert_not_called()

    def test_actions_direct_auth_checks_identity_without_private_entitlement_probes(self):
        from nfv_workflow.chat import WorkflowChat
        client = SimpleNamespace(start=AsyncMock(), stop=AsyncMock(),
                                 get_auth_status=AsyncMock(return_value=SimpleNamespace(
                                     login="test-user", isAuthenticated=True)),
                                 list_models=AsyncMock(return_value=[SimpleNamespace(id="test-model")]))
        stream = io.StringIO()
        async def exercise():
            async with WorkflowChat(model="test-model") as chat:
                self.assertEqual(chat.account.login, "test-user")
                self.assertIsNone(chat.account.copilot_plan)
                self.assertEqual(chat.account.orgs, [])
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=True), \
                patch("nfv_workflow.chat.CopilotClient", return_value=client), \
                patch("nfv.shared.account.detect_account", side_effect=AssertionError("Private metadata")), \
                redirect_stdout(stream):
            asyncio.run(exercise())
        self.assertEqual(stream.getvalue(), "")
        client.get_auth_status.assert_awaited_once()
        client.list_models.assert_awaited_once()
        client.stop.assert_awaited_once()

    def test_actions_auth_failure_stops_client_and_does_not_expose_identity(self):
        from nfv_workflow.chat import WorkflowChat
        from nfv_workflow.github import Abstain
        for login, authenticated, policy in (("", False, {}),
                                             ("test-user", True, {"NFV_EXPECTED_LOGIN": "different"})):
            with self.subTest(login=login):
                client = SimpleNamespace(start=AsyncMock(), stop=AsyncMock(),
                                         get_auth_status=AsyncMock(return_value=SimpleNamespace(
                                             login=login, isAuthenticated=authenticated)))
                with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", **policy}, clear=True), \
                        patch("nfv_workflow.chat.CopilotClient", return_value=client):
                    with self.assertRaises(Abstain) as error:
                        asyncio.run(WorkflowChat(model="test-model").start())
                self.assertNotIn("test-user", str(error.exception))
                client.stop.assert_awaited_once()

    def test_proxy_requests_use_fresh_tool_free_sessions_without_copilot_auth_probes(self):
        try:
            from copilot.generated.session_events import SessionEventType
            from nfv_workflow.chat import WorkflowChat
        except ImportError:
            self.skipTest("Copilot SDK is not installed")

        sessions, requests = [], []
        class Session:
            def on(self, callback):
                self.callback = callback
                return lambda: None
            async def send_and_wait(self, prompt, timeout):
                self.callback(SimpleNamespace(type=SessionEventType.ASSISTANT_MESSAGE,
                                               data=SimpleNamespace(content=prompt)))
            async def disconnect(self):
                self.closed = True
        class Client:
            start = AsyncMock()
            stop = AsyncMock()
            get_auth_status = AsyncMock(side_effect=AssertionError("Not a Copilot-authenticated client"))
            list_models = AsyncMock(side_effect=AssertionError("Not a Copilot-authenticated client"))
            async def create_session(self, **kwargs):
                requests.append(kwargs)
                session = Session()
                sessions.append(session)
                return session
        client = Client()
        provider = {"type": "openai", "base_url": "http://api-proxy:10002",
                    "api_key": "placeholder"}
        async def exercise():
            async with WorkflowChat(model="test-model", concurrency=1, provider=provider) as chat:
                first = await chat.ask("first system", "first property")
                second = await chat.ask("second system", "second property")
                self.assertEqual(first.text, "first property")
                self.assertEqual(second.text, "second property")
        with patch("nfv_workflow.chat.CopilotClient", return_value=client):
            asyncio.run(exercise())
        self.assertEqual(len(sessions), 2)
        self.assertIsNot(sessions[0], sessions[1])
        self.assertTrue(all(session.closed for session in sessions))
        self.assertEqual([request["system_message"]["content"] for request in requests],
                         ["first system", "second system"])
        for request in requests:
            self.assertEqual(request["system_message"]["mode"], "replace")
            self.assertEqual(request["available_tools"], [])
            self.assertEqual(request["provider"], {**provider, "max_output_tokens": 64000})
            self.assertEqual(request["reasoning_effort"], "medium")
            self.assertEqual(request["model_capabilities"].limits.max_output_tokens, 64000)
        client.get_auth_status.assert_not_called()
        client.list_models.assert_not_called()
