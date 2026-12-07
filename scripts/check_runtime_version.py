#!/usr/bin/env python3
"""Release rule check: the Runtime app version moves only with the Runtime image.

Compares HEAD with the previous v* release tag (the highest v* tag reachable from HEAD that
does not point at HEAD itself):

* fails when files under ai_workspace/ that end up in the image (app code, Dockerfile,
  requirements, run scripts, config.yaml schema) changed but ai_workspace/config.yaml's version
  did not,
* fails when MIN_RUNTIME (custom_components/ai_workspace/discovery.py) is above the Runtime
  version in ai_workspace/config.yaml,
* fails when ai_workspace/app/version.py differs from config.yaml,
* warns when the Runtime version changed without image changes (an update for nothing).

With --base TAG it compares with that tag instead. With --needs-image it only prints "true" or
"false": whether the runtime-image workflow has to build (Runtime files or version changed).
Needs the full git history and tags (actions/checkout with fetch-depth: 0).
See AGENTS.md, "Releases and versions".
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = "ai_workspace/config.yaml"
VERSION_PY = "ai_workspace/app/version.py"
DISCOVERY = "custom_components/ai_workspace/discovery.py"
# Under ai_workspace/ but not part of the image: docs, store texts and images, translations of
# the app options. Everything else there counts as a Runtime change.
NOT_IMAGE = re.compile(r"^ai_workspace/(CHANGELOG\.md|DOCS\.md|README\.md|icon\.png|logo\.png|translations/.*)$")
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:b(\d+))?")


def version_key(text: str) -> tuple[int, int, int, int] | None:
    found = _VERSION.search(str(text or ""))
    if not found:
        return None
    major, minor, patch, beta = found.groups()
    return int(major), int(minor), int(patch), int(beta) if beta else 1_000_000


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def config_version(text: str) -> str:
    found = re.search(r'^version:\s*"?([^"\s]+)"?', text, re.M)
    return found.group(1) if found else ""


def without_version(text: str) -> str:
    return re.sub(r'^(version:|RUNTIME_VERSION\s*=).*$', "", text, flags=re.M)


def previous_tag() -> str | None:
    here = set(git("tag", "--points-at", "HEAD").split())
    tags = [tag for tag in git("tag", "--merged", "HEAD", "--list", "v*").split() if tag not in here]
    tags = [tag for tag in tags if version_key(tag) is not None]
    return max(tags, key=version_key) if tags else None


def image_files_changed(base: str) -> list[str]:
    # Against the working tree: the same as HEAD in CI, and local edits count before a commit.
    changed = git("diff", "--name-only", base, "--", "ai_workspace/").split()
    files = []
    for name in changed:
        if NOT_IMAGE.match(name):
            continue
        if name in (CONFIG, VERSION_PY) and (ROOT / name).exists():
            # Only the version line changed: not a Runtime change by itself.
            try:
                old = git("show", f"{base}:{name}")
            except subprocess.CalledProcessError:
                old = ""
            if without_version(old) == without_version((ROOT / name).read_text()):
                continue
        files.append(name)
    return files


def runtime_version_now() -> str:
    return config_version((ROOT / CONFIG).read_text())


def runtime_version_at(ref: str) -> str:
    try:
        return config_version(git("show", f"{ref}:{CONFIG}"))
    except subprocess.CalledProcessError:
        return ""


def main() -> int:
    args = sys.argv[1:]
    # --base TAG compares with another release than the previous one.
    base = args[args.index("--base") + 1] if "--base" in args else previous_tag()
    if "--needs-image" in args:
        # A new image when Runtime files changed or the Runtime version moved (an image tag for
        # every version in config.yaml must exist, or the App update cannot pull it).
        print("true" if base is None or image_files_changed(base) or runtime_version_at(base) != runtime_version_now() else "false")
        return 0

    errors: list[str] = []
    runtime = runtime_version_now()
    min_found = re.search(r'^MIN_RUNTIME\s*=\s*"([^"]+)"', (ROOT / DISCOVERY).read_text(), re.M)
    min_runtime = min_found.group(1) if min_found else ""
    py_found = re.search(r'RUNTIME_VERSION\s*=\s*"([^"]+)"', (ROOT / VERSION_PY).read_text())
    print(f"Runtime version (config.yaml): {runtime}; MIN_RUNTIME: {min_runtime}; previous tag: {base}")

    if py_found is None or py_found.group(1) != runtime:
        errors.append(f"{VERSION_PY} must equal {CONFIG} ({runtime}).")
    if version_key(runtime) is None or version_key(min_runtime) is None:
        errors.append("Could not read the Runtime version or MIN_RUNTIME.")
    elif version_key(min_runtime) > version_key(runtime):
        errors.append(f"MIN_RUNTIME {min_runtime} is newer than the Runtime version {runtime} in {CONFIG}.")

    if base is not None:
        old_runtime = runtime_version_at(base)
        changed = image_files_changed(base)
        bumped = runtime != old_runtime
        if changed and not bumped:
            errors.append(
                f"Runtime files changed since {base} but the Runtime version in {CONFIG} is still "
                f"{runtime}. Bump it (and {VERSION_PY}, ai_workspace/CHANGELOG.md): "
                + ", ".join(changed[:10])
            )
        if bumped and not changed:
            message = (
                f"Runtime version changed {old_runtime} -> {runtime} without Runtime file changes since "
                f"{base}: users get an app update (restart) for nothing."
            )
            print(f"::warning::{message}" if os.environ.get("GITHUB_ACTIONS") else f"warning: {message}")
        if bumped and version_key(old_runtime) and version_key(runtime) <= version_key(old_runtime):
            errors.append(f"The Runtime version must go up: {old_runtime} -> {runtime}.")

    for error in errors:
        print(f"::error::{error}" if os.environ.get("GITHUB_ACTIONS") else f"error: {error}")
    if not errors:
        print("Runtime version check passed.")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
