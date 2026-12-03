# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Inference settings shared by preparation and the SDK runtime."""


def inference_policy():
    return {"requested_max_output_tokens": 64000, "reasoning_effort": "medium",
            "provider_policy": "configured-copilot-provider"}
