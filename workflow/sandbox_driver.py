# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Supervise NFV using the protocol-3 Python SDK harness."""

import json
import os
import signal
import subprocess


def main():
    python = os.environ.get("NFV_PYTHON")
    if not python:
        raise RuntimeError("Trusted setup must configure NFV_PYTHON")
    # Keep sidecar connection credentials, not platform auth or the harness SDK.
    environment = {key: value for key, value in os.environ.items()
                   if key not in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "PYTHONPATH")}
    child = subprocess.Popen([python, "-u", "-m", "nfv_workflow.sandbox"], env=environment)

    def forward(number, _frame):
        if child.poll() is None:
            child.send_signal(number)

    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, forward)
    while True:
        try:
            result = child.wait(timeout=60)
            return result if result >= 0 else 1
        except subprocess.TimeoutExpired:
            print(json.dumps({"event": "nfv_running"}), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
