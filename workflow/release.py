# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Publish a manually approved, CI-validated dev snapshot as a stable release."""

import json
import os
import re
import subprocess


REPOSITORY = "microsoft/neuro-formal-verification"


def api(path, payload=None, paginate=False, method="POST"):
    args = ["gh", "api", path]
    if paginate:
        args += ["--paginate", "--slurp"]
    if payload is not None:
        args += ["--method", method, "--input", "-"]
    result = subprocess.run(
        args, input=json.dumps(payload) if payload is not None else None,
        text=True, capture_output=True, timeout=120,
    )
    if result.returncode:
        raise RuntimeError(f"GitHub API request failed for {path}: {result.stderr.strip()}")
    return json.loads(result.stdout)


def next_tag(releases, bump):
    if bump not in ("patch", "minor", "major"):
        raise ValueError("Choose patch, minor or major")
    versions = []
    for release in releases:
        match = re.fullmatch(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)",
                             release["tag_name"])
        if match and not release["draft"] and not release["prerelease"]:
            versions.append(tuple(map(int, match.groups())))
    if not versions:
        raise ValueError("No published stable vMAJOR.MINOR.PATCH release found")
    version = list(max(versions))
    index = {"major": 0, "minor": 1, "patch": 2}[bump]
    version[index] += 1
    version[index + 1:] = [0] * (2 - index)
    return "v" + ".".join(map(str, version))


def verify_tag(prefix, tag, sha):
    resolved = api(f"{prefix}/git/ref/tags/{tag}")["object"]
    while resolved["type"] == "tag":
        resolved = api(f"{prefix}/git/tags/{resolved['sha']}")["object"]
    if resolved["type"] != "commit" or resolved["sha"] != sha:
        raise ValueError("Release tag does not resolve to the approved snapshot; inspect release manually")


def publish(environment):
    if (environment["GITHUB_REPOSITORY"] != REPOSITORY
            or environment["GITHUB_REF"] != "refs/heads/dev"
            or environment["GITHUB_EVENT_NAME"] != "workflow_dispatch"
            or environment["RELEASE_APPROVALS_COMPLETE"] != "true"):
        raise ValueError("Release requires an approved manual dispatch from this repository's dev branch")
    if environment["GITHUB_RUN_ATTEMPT"] != "1":
        raise ValueError("Release reruns are disabled; reconcile any existing tag/release before a new dispatch")
    sha = environment["GITHUB_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Release snapshot must be a full commit SHA")
    prefix = f"repos/{REPOSITORY}"
    if api(f"{prefix}/git/ref/heads/dev")["object"]["sha"] != sha:
        raise ValueError("dev advanced after dispatch; review the new snapshot and dispatch again")
    pages = api(
        f"{prefix}/actions/workflows/ci.yml/runs?branch=dev&event=push&head_sha={sha}&per_page=100",
        paginate=True,
    )
    runs = [run for page in pages for run in page["workflow_runs"]
            if run["head_sha"] == sha and run["head_branch"] == "dev" and run["event"] == "push"]
    latest = max(runs, key=lambda run: run["id"]) if runs else None
    if not latest or latest["status"] != "completed" or latest["conclusion"] != "success":
        raise ValueError("The latest push CI for this exact dev snapshot must complete successfully first")
    pages = api(f"{prefix}/releases?per_page=100", paginate=True)
    tag = next_tag([release for page in pages for release in page], environment["RELEASE_BUMP"])
    refs = api(f"{prefix}/git/matching-refs/tags/{tag}")
    if any(ref["ref"] == f"refs/tags/{tag}" for ref in refs):
        raise ValueError(f"{tag} already exists; refusing to reuse or move a release tag")
    if api(f"{prefix}/git/ref/heads/dev")["object"]["sha"] != sha:
        raise ValueError("dev advanced during release preparation; review and dispatch again")
    api(f"{prefix}/git/refs", {"ref": f"refs/tags/{tag}", "sha": sha})
    release = api(f"{prefix}/releases", {
        "tag_name": tag,
        "target_commitish": sha,
        "name": f"NFV {tag}",
        "draft": True,
        "prerelease": False,
        "generate_release_notes": True,
        "body": (
            f"Reviewed dev snapshot: `{sha}`.\n\n"
            "NFV proofs and refutations concern translated models under stated assumptions, "
            "not confirmed source bugs or source-correctness guarantees. Inference is billable. "
            f"See the [reviewer guide](https://github.com/{REPOSITORY}/blob/{tag}/workflow/README.md) "
            "for AW and Docker usage and runtime requirements."
        ),
    })
    verify_tag(prefix, tag, sha)
    release = api(f"{prefix}/releases/{release['id']}",
                  {"draft": False, "make_latest": "true"}, method="PATCH")
    verify_tag(prefix, tag, sha)
    print(release["html_url"])
    with open(environment["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"Published [{tag}]({release['html_url']}) from `{sha}`.\n")
    return release


if __name__ == "__main__":
    try:
        publish(os.environ)
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Release failed: {error}") from error
