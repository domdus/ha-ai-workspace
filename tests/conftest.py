import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ai_workspace"))

import pytest


class FakeClaudeStatus:
    """What `claude auth status` says in tests: not signed in unless a test signs in."""

    def __init__(self) -> None:
        self.status: dict = {"logged_in": False, "method": "none"}
        self.calls: list = []
        self.cache = None

    def _changed(self) -> None:
        if self.cache is not None:
            self.cache.invalidate()

    def sign_in(self, email: str = "me@example.com", plan: str = "max", method: str = "claude.ai") -> None:
        self.status = {"logged_in": True, "method": method, "email": email, "plan": plan}
        self._changed()

    def sign_out(self) -> None:
        self.status = {"logged_in": False, "method": "none"}
        self._changed()

    def read(self, cli, config):
        self.calls.append((cli, str(config)))
        return dict(self.status)


@pytest.fixture(autouse=True)
def claude_cli(monkeypatch):
    """Tests never run the real Claude Code CLI for its sign-in status; they set it here."""
    fake = FakeClaudeStatus()
    try:
        from app import claude_login
    except ImportError:  # pragma: no cover - runtime package not importable
        yield fake
        return
    status = claude_login.StatusCache(cli_finder=lambda: "/fake/claude", reader=fake.read)
    fake.cache = status
    monkeypatch.setattr(claude_login, "STATUS", status)
    yield fake
