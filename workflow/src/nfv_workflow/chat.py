# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Workflow authentication policy around the unchanged NFV model client."""

import os

from copilot import CopilotClient, RuntimeConnection
from copilot.session import ModelCapabilitiesOverride, ModelLimitsOverride

from nfv.shared.copilot_client import CopilotChat, LLMResponse
from nfv.shared.account import Account, AccountError, check_account

from .github import Abstain
from .outcomes import InferenceFailure


def inference_policy():
    return {"requested_max_output_tokens": 64000, "reasoning_effort": "medium",
            "provider_policy": "configured-copilot-provider"}


class WorkflowChat(CopilotChat):
    def _session_config(self):
        policy = inference_policy()
        config = super()._session_config()
        if self._provider:
            config["provider"] = {**self._provider,
                                  "max_output_tokens": policy["requested_max_output_tokens"]}
        return {**config, "reasoning_effort": policy["reasoning_effort"],
                "model_capabilities": ModelCapabilitiesOverride(
                    limits=ModelLimitsOverride(max_output_tokens=policy["requested_max_output_tokens"]))}

    async def ask(self, system: str, prompt: str, timeout: float = 180.0) -> LLMResponse:
        try:
            response = await super().ask(system, prompt, timeout=timeout)
        except TimeoutError:
            raise
        except Exception as exc:
            raise InferenceFailure(f"Model inference failed: {exc}") from exc
        if not response.text.strip():
            raise InferenceFailure("Model inference failed: empty response")
        return response

    async def start(self):
        if not self._provider and os.environ.get("GITHUB_ACTIONS") != "true":
            return await super().start()
        options = {}
        if self._provider and os.environ.get("GITHUB_AW") == "true" and os.environ.get("COPILOT_SDK_URI"):
            token = os.environ.get("COPILOT_CONNECTION_TOKEN")
            if not token:
                raise Abstain("The gh-aw SDK sidecar requires its per-run connection token")
            options["connection"] = RuntimeConnection.for_uri(os.environ["COPILOT_SDK_URI"],
                                                              connection_token=token)
        self._client = CopilotClient(log_level="error", **options)
        await self._client.start()
        if self._provider:
            return
        # Do not fetch or print private entitlement/organization data in Actions.
        try:
            status = await self._client.get_auth_status()
            login = getattr(status, "login", None)
            if not status.isAuthenticated or not login:
                raise Abstain("Dedicated Copilot credential has no authenticated identity")
            self.account = Account(login=login)
            try:
                check_account(self.account, allow_emu=self._allow_emu)
            except AccountError:
                raise Abstain("Copilot identity violates NFV_EXPECTED_LOGIN / NFV_ALLOW_EMU policy") from None
            available = {model.id for model in await self._client.list_models()}
            if self._model not in available:
                raise Abstain("Configured NFV_MODEL is unavailable to the dedicated Copilot credential")
        except BaseException:
            await self.stop()
            raise
