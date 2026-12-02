// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

"use strict";

const { spawn } = require("node:child_process");

for (const name of ["NFV_PYTHON", "NFV_PROBE_PAYLOAD", "NFV_PROBE_OUT", "NFV_PROBE_CAPS", "NFV_PROBE_TIMEOUT"]) {
  if (!process.env[name]) throw new Error(`Trusted probe setup must configure ${name}`);
}
const environment = { ...process.env };
for (const name of ["COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"]) delete environment[name];
const child = spawn(process.env.NFV_PYTHON, [
  "-u", "-m", "nfv_workflow.output_probe", "run",
  "--payload", process.env.NFV_PROBE_PAYLOAD, "--out", process.env.NFV_PROBE_OUT,
  "--caps", process.env.NFV_PROBE_CAPS, "--timeout", process.env.NFV_PROBE_TIMEOUT,
  "--protocol", process.env.NFV_PROBE_PROTOCOL || "sdk",
], { stdio: "inherit", env: environment });
const heartbeat = setInterval(() => console.log('{"event":"nfv_output_probe_running"}'), 60000);
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => child.kill(signal));
child.once("error", (error) => {
  clearInterval(heartbeat);
  console.error(error.message);
  process.exitCode = 1;
});
child.once("close", (code) => {
  clearInterval(heartbeat);
  process.exitCode = code ?? 1;
});
