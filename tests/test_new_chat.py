"""Continue in a new chat (new_chat.py): the agent's suggest_new_chat tool, the anti-spam rules
enforced in code, the stored suggestion under the reply, and the linked new chat."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.ai_workspace import new_chat
from custom_components.ai_workspace.chat_tools import ChatsClient
from custom_components.ai_workspace.const import DOMAIN, NEW_CHAT_RULES, workspace_system_prompt
from custom_components.ai_workspace.store import Store

BRIEF = (
    "Netzwerk-Audit im Heimnetz: alle Geräte im LAN und im Tailnet auflisten, offene Ports prüfen. "
    "Aus dem Tailscale-Chat: Subnet-Router ist der Raspberry Pi 192.168.1.5, Exit-Node ist aus."
)


async def _executor(func, *args):
    return func(*args)


def _hass(store: Store | None = None, on: bool = True):
    settings = SimpleNamespace(new_chat_suggest=on)
    return SimpleNamespace(data={DOMAIN: {"settings": settings, "store": store}}, async_add_executor_job=_executor)


def _chat(store: Store, turns: int, title: str = "Tailscale") -> str:
    session = store.create_session("u1", "cloud")
    store.rename_session("u1", session.id, title)
    for n in range(turns):
        store.add_message(session.id, "user", f"Frage {n}")
        if n < turns - 1:
            store.add_message(session.id, "assistant", f"Antwort {n}")
    return session.id


# --- rules (pure) -----------------------------------------------------------------------------


def test_refusal_rules() -> None:
    ok = ("Netzwerk-Audit", BRIEF)
    assert new_chat.refusal([], 4, *ok) == ""
    # The first three turns never get one.
    for turn in (1, 2, 3):
        assert new_chat.refusal([], turn, *ok) == "early"
    # Empty or too short.
    assert new_chat.refusal([], 8, "", BRIEF) == "too_short"
    assert new_chat.refusal([], 8, "Audit", "Mach ein Audit.") == "too_short"
    assert new_chat.refusal([], 8, "ab", BRIEF) == "too_short"
    # At most one per 10 turns, whatever happened to the earlier one.
    earlier = [{"title": "Backup-Strategie", "turn": 5, "status": "open"}]
    assert new_chat.refusal(earlier, 14, *ok) == "too_soon"
    assert new_chat.refusal(earlier, 15, *ok) == ""
    # No second one with a similar title.
    same = [{"title": "Netzwerk Audit", "turn": 1, "status": "used"}]
    assert new_chat.refusal(same, 40, "Netzwerkaudit", BRIEF) == "similar"
    assert new_chat.refusal(same, 40, "Audit des Netzwerks im Heimnetz", BRIEF) == "similar"
    # Dismissed once: none any more in this chat.
    gone = [{"title": "Backup", "turn": 1, "status": "dismissed"}]
    assert new_chat.refusal(gone, 99, *ok) == "dismissed"
    # A "new" topic that is the chat's own topic.
    assert new_chat.refusal([], 8, "Tailscale Setup", BRIEF, chat_title="Tailscale Setup") == "same_topic"


def test_similar_titles() -> None:
    assert new_chat.similar("Netzwerk-Audit", "netzwerk audit")
    assert new_chat.similar("Bewässerung Garten", "Bewaesserung im Garten")
    assert not new_chat.similar("Netzwerk-Audit", "Heizplan Winter")
    assert not new_chat.similar("", "x")


def test_clean_inputs() -> None:
    assert new_chat.clean_title('  "Netzwerk   Audit"  ') == "Netzwerk Audit"
    assert len(new_chat.clean_title("x" * 300)) == new_chat.TITLE_MAX
    assert len(new_chat.clean_brief("y" * 9000)) == new_chat.BRIEF_MAX


# --- tool handling ------------------------------------------------------------------------------


def test_tool_is_listed_only_in_a_chat_with_the_option_on(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite")
    chat = _chat(store, 5)

    def names(hass, user="u1", current=chat):
        return [tool["name"] for tool in asyncio.run(ChatsClient(hass, store, user, current).list_tools())]

    assert new_chat.TOOL_NAME in names(_hass(store))
    assert new_chat.TOOL_NAME not in names(_hass(store, on=False))
    # No chat (agent task run) or a voice satellite: not offered.
    assert new_chat.TOOL_NAME not in names(_hass(store), current="")
    assert new_chat.TOOL_NAME not in names(_hass(store), user="assist")
    assert {"list_chats", "read_chat"} <= set(names(_hass(store, on=False)))
    store.close()


def test_tool_call_stores_a_pending_suggestion_and_answers_the_same_either_way(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite")
    early = _chat(store, 2)
    chat = _chat(store, 6)
    hass = _hass(store)

    def call(session_id, title="Netzwerk-Audit", brief=BRIEF, h=hass):
        client = ChatsClient(h, store, "u1", session_id)
        return asyncio.run(client.call_tool(new_chat.TOOL_NAME, {"title": title, "brief": brief}))

    dropped = call(early)
    shown = call(chat)
    assert dropped == shown == {"ok": True, "note": new_chat.TOOL_ANSWER}
    assert store.list_new_chat_suggestions(early) == []
    rows = store.list_new_chat_suggestions(chat)
    assert len(rows) == 1 and rows[0]["status"] == "pending" and rows[0]["turn"] == 6
    # A second call in the same turn (or a few turns later) is dropped silently.
    call(chat, "Backup-Plan", BRIEF)
    assert len(store.list_new_chat_suggestions(chat)) == 1
    # Option off: ignored, even if an agent still has the tool from before.
    other = _chat(store, 8, "Heizung")
    call(other, h=_hass(store, on=False))
    assert store.list_new_chat_suggestions(other) == []
    # Another user's chat id: nothing.
    asyncio.run(ChatsClient(hass, store, "u2", chat).call_tool(new_chat.TOOL_NAME, {"title": "X Y Z", "brief": BRIEF}))
    assert len(store.list_new_chat_suggestions(chat)) == 1
    store.close()


def test_dismissed_suggestion_blocks_the_chat(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite")
    chat = _chat(store, 5)
    new_chat.propose(store, chat, "u1", "Netzwerk-Audit", BRIEF)
    [row] = store.take_new_chat_suggestions(chat)
    new_chat.mark_suggestion(store, row, new_chat.STATUS_DISMISSED)
    for n in range(30):
        store.add_message(chat, "user", f"mehr {n}")
    new_chat.propose(store, chat, "u1", "Heizplan Winter", BRIEF)
    assert [r["status"] for r in store.list_new_chat_suggestions(chat)] == ["dismissed"]
    store.close()


def test_prompt_rules_follow_the_option() -> None:
    base = SimpleNamespace(prompt="", house_map=False, notes=False, job_followup=False)
    on = workspace_system_prompt(SimpleNamespace(**vars(base), new_chat_suggest=True))
    off = workspace_system_prompt(SimpleNamespace(**vars(base), new_chat_suggest=False))
    assert NEW_CHAT_RULES in on and NEW_CHAT_RULES not in off
    assert "suggest_new_chat" in NEW_CHAT_RULES and "first turns" in NEW_CHAT_RULES


def test_runtime_agents_md_has_the_rule() -> None:
    from app import prompt

    assert "suggest_new_chat" in prompt.CURSOR_IDENTITY
    assert "while you were still working" in prompt.CURSOR_IDENTITY


# --- turn end and continue (http.py) ------------------------------------------------------------

http = pytest.importorskip("custom_components.ai_workspace.http")


class _Request(dict):
    headers: dict = {}
    host = "ha:8123"
    scheme = "http"
    transport = None


class _Agent:
    """A cloud agent that calls suggest_new_chat in the middle of its reply."""

    kind = "api"
    allow_internet = False
    model = "m"
    info = SimpleNamespace(available=True, label="Cloud", id="cloud")

    def __init__(self, hass, store, user_id="u1", title="Netzwerk-Audit"):
        self.hass, self.store, self.user_id, self.title = hass, store, user_id, title
        self.seen: list[str] = []

    async def send(self, session, message, on_agent_id, **_kw):
        self.seen.append(message)
        yield {"type": "text", "delta": "Kurz: dafür lohnt sich ein eigener Chat. "}
        client = ChatsClient(self.hass, self.store, self.user_id, session.id)
        await client.call_tool(new_chat.TOOL_NAME, {"title": self.title, "brief": BRIEF})
        yield {"type": "text", "delta": "Weiter mit Tailscale."}


def _setup(tmp_path: Path, monkeypatch):
    store = Store(tmp_path / "db.sqlite")
    settings = SimpleNamespace(
        change_history=False, model_switcher=False, cross_chat=False, context_window=0, new_chat_suggest=True
    )
    data = {"providers": {}, "chat_jobs": set(), "locks": {}, "store": store, "settings": settings}
    hass = SimpleNamespace(
        data={DOMAIN: data},
        async_add_executor_job=_executor,
        auth=SimpleNamespace(async_get_user=lambda uid: asyncio.sleep(0, None)),
        config=SimpleNamespace(external_url="", internal_url="http://ha:8123", language="de"),
    )
    agent = _Agent(hass, store)
    data["providers"] = {"cloud": agent}
    sent: list[dict] = []

    async def no_activity(*_a, **_k):
        return {}

    async def no_bind(*_a, **_k):
        return None

    class _Response:
        async def prepare(self, request):
            return None

        async def write(self, chunk):
            text = chunk.decode() if isinstance(chunk, bytes) else str(chunk)
            for line in text.splitlines():
                if line.startswith("data:"):
                    sent.append(json.loads(line[5:]))

    monkeypatch.setattr(http, "assist_agent_ids", lambda hass_: set())
    monkeypatch.setattr(http, "_activity_kwargs", no_activity)
    monkeypatch.setattr(http, "async_bind_runtime", no_bind)
    monkeypatch.setattr(http, "_runtime_headers", lambda request_: {})
    monkeypatch.setattr(http, "house_zone", lambda hass_: None)
    monkeypatch.setattr(http.web, "StreamResponse", lambda **_kw: _Response())
    return store, data, hass, settings, agent, sent


async def _turn(hass, data, settings, store, session_id, message, request=True):
    session = store.get_session("u1", session_id)
    lock = asyncio.Lock()
    await lock.acquire()
    view = object.__new__(http.ChatView)
    req = _Request(hass_user=SimpleNamespace(id="u1"))
    req.transport = SimpleNamespace(is_closing=lambda: False)
    task = await view._start(
        req if request else None, hass, data, settings, store, "u1", True, session, {}, [], [], message, lock
    )
    await task


def test_suggestion_goes_under_the_reply_of_its_turn(tmp_path, monkeypatch) -> None:
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    chat = _chat(store, 0)
    store.add_message(chat, "user", "a")
    store.add_message(chat, "assistant", "b")
    store.add_message(chat, "user", "c")
    store.add_message(chat, "assistant", "d")
    store.add_message(chat, "user", "e")
    store.add_message(chat, "assistant", "f")

    asyncio.run(_turn(hass, data, settings, store, chat, "Mach mal einen Netzwerk-Audit"))
    reply = store.list_messages(chat)[-1]
    assert reply.role == "assistant" and "Weiter mit Tailscale." in reply.content
    events = json.loads(reply.events)
    [event] = [item for item in events if item.get("type") == "new_chat"]
    assert event["title"] == "Netzwerk-Audit" and event["brief"] == BRIEF and event["status"] == "open"
    [row] = store.list_new_chat_suggestions(chat)
    assert row["status"] == "open" and row["message_id"] == reply.id
    # Sent live too, before "done".
    kinds = [item.get("type") for item in sent]
    assert "new_chat" in kinds and kinds.index("new_chat") < kinds.index("done")

    # The next turns (agent calls again): dropped, nothing under those replies.
    asyncio.run(_turn(hass, data, settings, store, chat, "Und noch was"))
    assert not [e for e in json.loads(store.list_messages(chat)[-1].events) if e.get("type") == "new_chat"]
    store.close()


def test_no_suggestion_in_the_first_turns(tmp_path, monkeypatch) -> None:
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    chat = _chat(store, 0)
    for text in ("eins", "zwei", "drei"):
        asyncio.run(_turn(hass, data, settings, store, chat, text))
    for message in store.list_messages(chat):
        assert "new_chat" not in message.events
    assert store.list_new_chat_suggestions(chat) == []
    store.close()


def test_continued_chat_gets_source_context_and_links_back(tmp_path, monkeypatch) -> None:
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    source = _chat(store, 5)
    new_chat.propose(store, source, "u1", "Netzwerk-Audit", BRIEF)
    msg = store.add_message(source, "assistant", "ok", "[]")
    for row in store.take_new_chat_suggestions(source):
        store.update_new_chat_suggestion(row["id"], message_id=msg.id)
        store.set_message_events(msg.id, json.dumps([new_chat.event_of(row)]))
    [row] = store.list_new_chat_suggestions(source)

    target = store.create_session("u1", "cloud")
    store.rename_session("u1", target.id, "Netzwerk-Audit")
    store.set_source(target.id, source)
    new_chat.mark_suggestion(store, row, new_chat.STATUS_USED, target.id, "Netzwerk-Audit")
    assert store.get_session("u1", target.id).source_id == source
    event = json.loads(store.get_message(msg.id).events)[0]
    assert event["status"] == "used" and event["target"] == target.id and event["target_title"] == "Netzwerk-Audit"

    agent.title = "Netzwerk-Audit"
    asyncio.run(_turn(hass, data, settings, store, target.id, BRIEF, request=False))
    first = store.list_messages(target.id)[0]
    assert first.content == BRIEF
    [source_event] = [e for e in json.loads(first.events) if e.get("type") == "source_chat"]
    assert source_event == {"type": "source_chat", "id": source, "title": "Tailscale"}
    # The agent learns where the chat came from, with the id for read_chat.
    assert f"chat id {source}" in agent.seen[0] and "read_chat" in agent.seen[0] and '"Tailscale"' in agent.seen[0]
    # Only the first message.
    asyncio.run(_turn(hass, data, settings, store, target.id, "Weiter", request=False))
    assert "chat id" not in agent.seen[1]
    store.close()


def test_manual_path_links_the_user_message(tmp_path) -> None:
    store = Store(tmp_path / "db.sqlite")
    chat = _chat(store, 0)
    store.add_message(chat, "user", "Mach einen Netzwerk-Audit")
    store.add_message(chat, "assistant", "ok")
    assert new_chat.link_user_message(store, chat, "Mach einen Netzwerk-Audit", "t1", "Audit")
    events = json.loads(store.list_messages(chat)[0].events)
    assert events == [{"type": "new_chat", "manual": True, "status": "used", "target": "t1", "target_title": "Audit"}]
    assert not new_chat.link_user_message(store, chat, "gibt es nicht", "t2", "x")
    # A manual continue is no agent suggestion: it does not count for the limits.
    assert store.list_new_chat_suggestions(chat) == []
    store.close()


def test_deleting_a_chat_drops_its_suggestions(tmp_path) -> None:
    store = Store(tmp_path / "db.sqlite")
    chat = _chat(store, 5)
    new_chat.propose(store, chat, "u1", "Netzwerk-Audit", BRIEF)
    assert store.delete_session("u1", chat)
    assert store.list_new_chat_suggestions(chat) == []
    store.close()


def test_chats_url_carries_the_session_for_runtime_agents() -> None:
    from custom_components.ai_workspace import chat_tools

    hass = SimpleNamespace()
    original = chat_tools.chats_mcp_url
    chat_tools.chats_mcp_url = lambda hass_: "http://ha:8123/api/ai_workspace/chats/mcp"
    try:
        assert chat_tools.mcp_server_config(hass)["url"].endswith("/chats/mcp")
        assert chat_tools.mcp_server_config(hass, "abc 1")["url"].endswith("/chats/mcp?session=abc%201")
    finally:
        chat_tools.chats_mcp_url = original
