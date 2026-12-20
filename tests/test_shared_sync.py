import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / "ai_workspace"
RUNTIME = ROOT / "ai_workspace" / "app"

# The integration and the runtime ship separately, so these files are copied, not imported.
SHARED = [
    "tool_result.py",
    "titles.py",
    "files.py",
    "small_talk.py",
    "redact.py",
    "worker_usage.py",
    "plan_quota.py",
    "elicitation_form.py",
    "workspace_seed/AGENTS.md",
]


# Leftovers still in the runtime copy that the integration copy already dropped. Removing them from
# the runtime copy is a Runtime change (needs a Runtime bump, see AGENTS.md), so they wait for the
# next Runtime release; then delete them from ai_workspace/app and drop the entry here.
RUNTIME_ONLY_LEFTOVERS = {
    "plan_quota.py": [
        # /api/oauth/usage parser, unused since 1.6.6b2 (removed from the integration in 1.6.6b3).
        (re.compile(r"def normalize_oauth_usage\(.*?\n\n\n(?=def )", re.S), ""),
        ("already percent (/api/oauth/usage).", "already percent (Codex)."),
    ],
}


def _runtime_text(name: str) -> str:
    text = (RUNTIME / name).read_text()
    for old, new in RUNTIME_ONLY_LEFTOVERS.get(name, []):
        text = old.sub(new, text, count=1) if isinstance(old, re.Pattern) else text.replace(old, new, 1)
    return text


@pytest.mark.parametrize("name", SHARED)
def test_shared_copies_match(name: str) -> None:
    assert (INTEGRATION / name).read_text() == _runtime_text(name), (
        f"{name} differs between custom_components/ai_workspace and ai_workspace/app; edit both"
    )
