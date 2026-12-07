# Changelog (integration)

The integration and the Runtime app have separate versions from 1.6.4b18 on. This file lists integration releases; Runtime changes are in [ai_workspace/CHANGELOG.md](ai_workspace/CHANGELOG.md) (older releases of both are there too). See [AGENTS.md](AGENTS.md#releases-and-versions).

## 1.6.4b18

- **Runtime updates only when needed:** the Runtime app (App / Docker image) now has its own version and is only updated when the Runtime itself changes. Releases that only change the integration or the chat no longer offer an App update in Home Assistant – no restart, no interrupted chats. This release keeps Runtime **1.6.4b17**.
- An older Runtime than the integration is fine as long as it is at least the minimum Runtime the integration needs (currently 1.6.3); only then the chat shows the update hint, now naming both versions ("Runtime is X; AI Workspace Y needs Runtime Z or newer"). Translated in all 15 languages.
- Both versions side by side in **Download diagnostics** of the integration and in `/api/ai_workspace/health`.
- CI checks that the Runtime version moves exactly with Runtime changes; the Runtime image is built only when the Runtime changed.
