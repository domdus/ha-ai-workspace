# Notes for agents and release jobs

## Releases and versions

AI Workspace ships two things with **separate versions**:

| Part | Version lives in | Changelog |
|---|---|---|
| **Integration** (HACS, `custom_components/ai_workspace`, frontend in `www/`) | `custom_components/ai_workspace/manifest.json` (`const.VERSION` reads it; there is no separate integration `version.py`) | `CHANGELOG.md` (repo root) + GitHub release notes |
| **Runtime app** (Docker image / HA App, `ai_workspace/`) | `ai_workspace/config.yaml` **and** `ai_workspace/app/version.py` (`RUNTIME_VERSION`), always equal | `ai_workspace/CHANGELOG.md` (HA shows it in the App update dialog) |

Rules:

1. **Every release bumps the integration**: `manifest.json`, a `CHANGELOG.md` section, the git tag `vX.Y.Z[bN]` and the GitHub (pre-)release.
2. **The Runtime version is bumped only when the Runtime image changes**: files under `ai_workspace/` that end up in the image or the App definition – `app/**`, `Dockerfile`, `requirements.txt`, `run.sh`, `config.yaml` options/schema. Then set `config.yaml` and `app/version.py` to the release's version (e.g. `1.6.4b21`) and add a section to `ai_workspace/CHANGELOG.md`.
   Not a Runtime change: `ai_workspace/CHANGELOG.md`, `DOCS.md`, `README.md`, `translations/**`, `icon.png`, `logo.png`.
   A frontend- or integration-only release leaves the Runtime version alone, so Home Assistant does **not** offer an App update (no restart, no interrupted chats).
3. Consequently the Runtime version is usually **older than** the integration version (integration `1.6.4b18` + Runtime `1.6.4b17` is normal). Code must never require them to be equal.
4. **`MIN_RUNTIME`** (`custom_components/ai_workspace/discovery.py`) is the oldest Runtime the integration works with. When the integration needs a newer Runtime feature, raise `MIN_RUNTIME` to that Runtime version **in the same release** (that release then also bumps the Runtime). Runtimes below it get the "update the Runtime" notice; anything at or above it is fine. `MIN_RUNTIME` must never be above the Runtime version in `config.yaml`. (`TASK_RUNTIME_MIN` in `tasks.py` and the health flags for Claude/Codex are feature-level checks of the same kind.)
5. Image tags in GHCR are the **Runtime version** from `config.yaml` (plus `latest` on `main` and the short sha), never the integration tag.

Checks:

- `scripts/check_runtime_version.py` (CI job `runtime-version` in `.github/workflows/validate.yml`) compares with the previous `v*` tag: it fails when Runtime files changed without a Runtime version bump, when `MIN_RUNTIME` > Runtime version, or when `app/version.py` ≠ `config.yaml`; it warns when the Runtime version moved without Runtime changes. Run it locally before tagging: `python3 scripts/check_runtime_version.py`.
- `.github/workflows/runtime-image.yml` builds on a release tag only when Runtime files or the Runtime version changed (`--needs-image`).
- Tests: `tests/test_bps_key.py` (`MIN_RUNTIME <= Runtime <= integration`, notice logic), `tests/test_ui_version.py`.

Where users see both versions: the outdated-Runtime notice in the chat ("Runtime is X; AI Workspace Y needs Runtime Z or newer"), `/api/ai_workspace/health` (`integration_version`, `runtime_version`, `min_runtime`, `runtime_ok`) and the integration's **Download diagnostics**.

## Release steps (beta)

1. `git pull` on `beta`; never force-push, never touch `main` from a beta release.
2. Bump `manifest.json`; add the `CHANGELOG.md` section. Bump the Runtime only per rule 2.
3. `python3 scripts/check_runtime_version.py` and the tests (see `validate.yml`).
4. Commit "Ship X.Y.ZbN: …", push `beta`, annotated tag `vX.Y.ZbN`, GitHub pre-release; wait for CI.
