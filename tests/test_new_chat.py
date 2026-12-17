"""Continue in a new chat (new_chat.py): the agent's suggest_new_chat tool, the anti-spam rules
enforced in code, the stored suggestion under the reply, and the linked new chat."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.ai_workspace import new_chat
from custom_components.ai_workspace import titles as new_chat_titles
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


def test_explicit_request_bypasses_the_timing_and_title_limits() -> None:
    ok = ("Netzwerk-Audit", BRIEF)
    earlier = [{"title": "Netzwerk Audit", "turn": 5, "status": "dismissed"}]
    assert new_chat.refusal(earlier, 7, *ok) == "dismissed"
    assert new_chat.refusal(earlier, 7, *ok, asked=True) == ""
    assert new_chat.refusal([{"title": "Backup", "turn": 5, "status": "open"}], 7, *ok, asked=True) == ""
    assert new_chat.refusal([], 2, *ok, asked=True) == ""
    assert new_chat.refusal([], 8, "Tailscale", BRIEF, chat_title="Tailscale", asked=True) == ""
    # Still: a real title and brief, and one suggestion per turn.
    assert new_chat.refusal([], 8, "ab", BRIEF, asked=True) == "too_short"
    assert new_chat.refusal([{"title": "Backup", "turn": 8, "status": "pending"}], 8, *ok, asked=True) == "same_turn"


@pytest.mark.parametrize(
    "text",
    [
        "Mach dafür bitte einen neuen Chat auf",
        "Lass uns das in einem eigenen Chat weitermachen.",
        "Neuer Chat dafür?",
        "Können wir in einer separaten Unterhaltung weitermachen?",
        "Please start a new chat for this",
        "Let's move this to a separate conversation.",
    ],
)
def test_user_asked_for_a_new_chat(text: str) -> None:
    assert new_chat.user_asked(text)


@pytest.mark.parametrize(
    "text",
    ["Was ist neu im Chat-Verlauf?", "Wie im anderen Chat besprochen", "Neue Chatgpt Integration", "", None],
)
def test_user_did_not_ask_for_a_new_chat(text) -> None:
    assert not new_chat.user_asked(text)


def test_asked_new_chat_is_shown_despite_spacing_and_similar_title(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite")
    chat = _chat(store, 6)
    assert new_chat.propose(store, chat, "u1", "Netzwerk-Audit", BRIEF)["shown"] is True
    store.take_new_chat_suggestions(chat)
    store.add_message(chat, "assistant", "Antwort")
    # Two turns later, a similar title: dropped by the limits ...
    store.add_message(chat, "user", "Und das Netzwerk-Audit, wie weiter?")
    assert new_chat.propose(store, chat, "u1", "Audit Netzwerk", BRIEF)["shown"] is False
    store.add_message(chat, "assistant", "Antwort")
    # ... unless the user asks for a new chat.
    store.add_message(chat, "user", "Mach dafür bitte einen neuen Chat auf.")
    answer = new_chat.propose(store, chat, "u1", "Audit Netzwerk", BRIEF)
    assert answer == {"ok": True, "shown": True, "note": new_chat.TOOL_ANSWER}
    # Still one per turn.
    assert new_chat.propose(store, chat, "u1", "Backup-Plan", BRIEF)["shown"] is False
    assert len(store.list_new_chat_suggestions(chat)) == 2
    store.close()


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


def test_tool_call_stores_a_pending_suggestion_and_tells_the_truth(tmp_path: Path) -> None:
    store = Store(tmp_path / "db.sqlite")
    early = _chat(store, 2)
    chat = _chat(store, 6)
    hass = _hass(store)

    def call(session_id, title="Netzwerk-Audit", brief=BRIEF, h=hass):
        client = ChatsClient(h, store, "u1", session_id)
        return asyncio.run(client.call_tool(new_chat.TOOL_NAME, {"title": title, "brief": brief}))

    dropped = call(early)
    shown = call(chat)
    # Field case "Tailscale-Netze verbinden": a dropped call must not read like a shown hint.
    assert shown == {"ok": True, "shown": True, "note": new_chat.TOOL_ANSWER}
    assert dropped == {"ok": True, "shown": False, "note": new_chat.TOOL_DROPPED}
    assert store.list_new_chat_suggestions(early) == []
    rows = store.list_new_chat_suggestions(chat)
    assert len(rows) == 1 and rows[0]["status"] == "pending" and rows[0]["turn"] == 6
    # A second call in the same turn (or a few turns later) is dropped, and says so.
    assert call(chat, "Backup-Plan", BRIEF)["note"] == new_chat.TOOL_DROPPED
    assert len(store.list_new_chat_suggestions(chat)) == 1
    # Option off: ignored, even if an agent still has the tool from before.
    other = _chat(store, 8, "Heizung")
    assert call(other, h=_hass(store, on=False))["shown"] is False
    assert store.list_new_chat_suggestions(other) == []
    # Another user's chat id: nothing.
    foreign = asyncio.run(
        ChatsClient(hass, store, "u2", chat).call_tool(new_chat.TOOL_NAME, {"title": "X Y Z", "brief": BRIEF})
    )
    assert foreign["shown"] is False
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


def _shift_rules(text: str) -> None:
    """The 1.6.4b13 rules: unrelated topic + offered follow-up work, title and length, wording, explicit request."""
    assert "same turn as your answer" in text
    assert "chat title and the recent" in text and "100+ turns" in text
    assert "offers or leads to follow-up work" in text and "set up an integration" in text
    assert "into the brief" in text
    assert "pure one-off fact with no follow-up" in text and "Tokyo" in text
    assert "asks for a new chat, always call it" in text
    assert "hint below" in text
    assert "additive" in text and "never reply with only a pointer to the hint" in text
    assert "no hint will be shown, do not mention one" in text
    assert "already exists" in text and "was started" in text
    assert "Never for a small side question" not in text


def test_topic_shift_rules_in_every_prompt() -> None:
    from app import prompt

    _shift_rules(NEW_CHAT_RULES)
    _shift_rules(prompt.CURSOR_IDENTITY)
    assert "Unten kannst du dafür einen eigenen Chat starten." in NEW_CHAT_RULES
    assert "Unten kannst du dafür einen eigenen Chat starten." in prompt.CURSOR_IDENTITY
    # The old rule told the agent to keep quiet about the suggestion.
    assert "do not mention the suggestion" not in NEW_CHAT_RULES
    assert "do not mention the suggestion" not in prompt.CURSOR_IDENTITY


def test_tool_description_and_answer_follow_the_rules() -> None:
    description = new_chat.tool_definition()["description"]
    _shift_rules(description.replace("Always call it when the user asks for a new chat", "asks for a new chat, always call it"))
    assert "Always call it when the user asks for a new chat" in description
    assert "follow-up work your answer offered" in new_chat.tool_definition()["inputSchema"]["properties"]["brief"]["description"]
    assert "real short answer" in description and "never reply with only a pointer to the hint" in description
    assert "silently ignore" not in description
    answer = new_chat.TOOL_ANSWER
    assert answer.startswith("Hint shown below your answer.")
    assert "Nothing is created until the user clicks it" in answer and "real short answer" in answer
    assert "already exists" in answer and "Do not mention the link" not in answer
    # Dropped: plainly no hint, nothing to retry, no "noted"/"if it fits" that reads like success.
    dropped = new_chat.TOOL_DROPPED
    assert dropped.startswith("No hint will be shown.")
    assert "Do not mention a hint" in dropped and "do not call this tool again in this turn" in dropped
    assert "answer normally" in dropped and "Noted" not in dropped and "below your answer" not in dropped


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


def test_manual_path_links_the_reply(tmp_path) -> None:
    """1.6.4b15: the button in a reply's row; the reply (not the user's message) shows "Continued in"."""
    store = Store(tmp_path / "db.sqlite")
    chat = _chat(store, 0)
    store.add_message(chat, "user", "Welche Ports sind offen?")
    first = store.add_message(chat, "assistant", "Drei Ports.")
    store.add_message(chat, "user", "Und jetzt?")
    store.add_message(chat, "assistant", "Teil eins.")
    last = store.add_message(chat, "assistant", "Teil zwei.")
    used = {"type": "new_chat", "manual": True, "status": "used", "target": "t1", "target_title": "Ports"}
    # By id (the page knew it).
    assert new_chat.link_reply(store, chat, first.id, "egal", "t1", "Ports")
    assert json.loads(store.get_message(first.id).events) == [used]
    # By text: a steered turn's joined text ends with its last part.
    assert new_chat.link_reply(store, chat, "", "Teil eins.\n\nTeil zwei.", "t2", "Weiter")
    assert json.loads(store.get_message(last.id).events)[0]["target"] == "t2"
    # Unknown id falls back to the text; nothing matching: no link.
    assert new_chat.link_reply(store, chat, "999999", "Drei Ports.", "t3", "x")
    assert not new_chat.link_reply(store, chat, "", "gibt es nicht", "t4", "x")
    # The user's messages stay as they were; a manual continue is no agent suggestion.
    assert all(json.loads(m.events or "[]") == [] for m in store.list_messages(chat) if m.role == "user")
    assert store.list_new_chat_suggestions(chat) == []
    assert not hasattr(new_chat, "link_user_message")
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


# --- existing chat (1.6.4b11) ---------------------------------------------------------------------


def _existing_setup(tmp_path: Path):
    store = Store(tmp_path / "db.sqlite")
    source = _chat(store, 5)
    other = store.create_session("u1", "cloud")
    store.rename_session("u1", other.id, "Heimnetz Audit")
    return store, source, other.id


def test_tool_offers_existing_chat_id_and_the_prompt_says_when() -> None:
    schema = new_chat.tool_definition()["inputSchema"]
    assert "existing_chat_id" in schema["properties"]
    assert schema["required"] == ["title", "brief"]
    for text in (NEW_CHAT_RULES,):
        assert "existing_chat_id" in text and "list_chats" in text and "read_chat" in text
        assert "never the current chat" in text
    from app import prompt

    assert "existing_chat_id" in prompt.CURSOR_IDENTITY


def test_propose_keeps_a_valid_existing_chat(tmp_path: Path) -> None:
    store, source, other = _existing_setup(tmp_path)
    new_chat.propose(store, source, "u1", "Netzwerk-Audit", BRIEF, "Tailscale", other)
    [row] = store.list_new_chat_suggestions(source)
    assert row["existing_id"] == other
    existing = new_chat.existing_of(store, row)
    event = new_chat.event_of(row, existing)
    assert event["existing"]["id"] == other and event["existing"]["title"] == "Heimnetz Audit"
    assert event["existing"]["updated_at"]
    store.close()


@pytest.mark.parametrize("which", ["current", "other_user", "unknown", "deleted", "blank"])
def test_invalid_existing_chat_is_silently_a_plain_suggestion(tmp_path: Path, which: str) -> None:
    store, source, other = _existing_setup(tmp_path)
    foreign = store.create_session("u2", "cloud").id
    if which == "deleted":
        store.delete_session("u1", other)
    wanted = {"current": source, "other_user": foreign, "unknown": "nope", "deleted": other, "blank": "  "}[which]
    answer = new_chat.propose(store, source, "u1", "Netzwerk-Audit", BRIEF, "Tailscale", wanted)
    # The suggestion itself is shown (as a plain one): the answer says so.
    assert answer == {"ok": True, "shown": True, "note": new_chat.TOOL_ANSWER}
    [row] = store.list_new_chat_suggestions(source)
    assert row["existing_id"] == ""
    assert "existing" not in new_chat.event_of(row, new_chat.existing_of(store, row))
    store.close()


def test_existing_chat_does_not_bypass_the_limits(tmp_path: Path) -> None:
    store, source, other = _existing_setup(tmp_path)
    early = _chat(store, 2, "Frisch")
    new_chat.propose(store, early, "u1", "Netzwerk-Audit", BRIEF, "Frisch", other)
    assert store.list_new_chat_suggestions(early) == []
    new_chat.propose(store, source, "u1", "Netzwerk-Audit", BRIEF, "Tailscale", other)
    new_chat.propose(store, source, "u1", "Backup Strategie", BRIEF, "Tailscale", other)
    assert len(store.list_new_chat_suggestions(source)) == 1
    store.close()


def test_tool_call_passes_existing_chat_id(tmp_path: Path) -> None:
    store, source, other = _existing_setup(tmp_path)
    client = ChatsClient(_hass(store), store, "u1", source)
    asyncio.run(
        client.call_tool(new_chat.TOOL_NAME, {"title": "Netzwerk-Audit", "brief": BRIEF, "existing_chat_id": other})
    )
    [row] = store.list_new_chat_suggestions(source)
    assert row["existing_id"] == other
    store.close()


def test_store_migrates_the_existing_column(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "old.sqlite"
    store = Store(path)
    store.close()
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE new_chat_suggestions")
    conn.execute(
        "CREATE TABLE new_chat_suggestions (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, user_id TEXT NOT NULL, "
        "title TEXT NOT NULL, brief TEXT NOT NULL, turn INTEGER NOT NULL DEFAULT 0, message_id INTEGER NOT NULL "
        "DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending', target TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)"
    )
    conn.commit()
    conn.close()
    store = Store(path)
    store.add_new_chat_suggestion("x1", "s", "u1", "T", BRIEF, 5, "e1")
    assert store.get_new_chat_suggestion("x1")["existing_id"] == "e1"
    store.close()


def test_turn_end_shows_the_existing_chat_in_the_one_hint(tmp_path, monkeypatch) -> None:
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    chat = _chat(store, 4)
    other = store.create_session("u1", "cloud")
    store.rename_session("u1", other.id, "Heimnetz Audit")

    async def send(self, session, message, on_agent_id, **_kw):
        client = ChatsClient(hass, store, "u1", session.id)
        await client.call_tool(
            new_chat.TOOL_NAME, {"title": "Netzwerk-Audit", "brief": BRIEF, "existing_chat_id": other.id}
        )
        yield {"type": "text", "delta": "Weiter mit Tailscale."}

    monkeypatch.setattr(_Agent, "send", send)
    asyncio.run(_turn(hass, data, settings, store, chat, "Mach mal einen Netzwerk-Audit"))
    events = [e for e in json.loads(store.list_messages(chat)[-1].events) if e.get("type") == "new_chat"]
    assert len(events) == 1
    assert events[0]["existing"]["id"] == other.id and events[0]["existing"]["title"] == "Heimnetz Audit"
    store.close()


def _view_request():
    req = _Request(hass_user=SimpleNamespace(id="u1", is_admin=True))
    req.headers = {}
    return req


def test_continue_in_an_idle_existing_chat_sends_the_brief_and_links_both(tmp_path, monkeypatch) -> None:
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    source = _chat(store, 5)
    other = store.create_session("u1", "cloud")
    store.rename_session("u1", other.id, "Heimnetz Audit")
    store.add_message(other.id, "user", "Audit planen")
    store.add_message(other.id, "assistant", "ok")
    new_chat.propose(store, source, "u1", "Netzwerk-Audit", BRIEF, "Tailscale", other.id)
    msg = store.add_message(source, "assistant", "ok", "[]")
    [row] = store.take_new_chat_suggestions(source)
    store.update_new_chat_suggestion(row["id"], message_id=msg.id)
    row = store.get_new_chat_suggestion(row["id"])
    store.set_message_events(msg.id, json.dumps([new_chat.event_of(row)]))

    async def run():
        view = object.__new__(http.NewChatContinueView)
        response = await view._existing(
            _view_request(), hass, store, "u1", store.get_session("u1", source), row, other.id, "Neue Aufgabe " + BRIEF, {}
        )
        await asyncio.gather(*list(data["chat_jobs"]))
        return json.loads(response.body)

    body = asyncio.run(run())
    assert body["id"] == other.id and body["existing"] is True and body["state"] == "started"
    sent_msg = [m for m in store.list_messages(other.id) if m.role == "user"][-1]
    assert sent_msg.content.startswith("Neue Aufgabe")
    [source_event] = [e for e in json.loads(sent_msg.events) if e.get("type") == "source_chat"]
    assert source_event["id"] == source
    assert f"chat id {source}" in agent.seen[-1]
    # No second chat was created; the source shows "Continued in: <existing chat>".
    assert len(store.list_sessions("u1")) == 2
    event = json.loads(store.get_message(msg.id).events)[0]
    assert event["status"] == "used" and event["target"] == other.id and event["target_kind"] == "existing"
    assert event["target_title"] == "Heimnetz Audit"
    store.close()


def test_continue_in_a_new_chat_titles_it_like_any_new_chat(tmp_path, monkeypatch) -> None:
    """1.6.4b14: no title from the page; the first turn names the chat from the brief (the agent's
    suggested title only named the topic in the confirm dialog)."""
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    source = _chat(store, 5)
    new_chat.propose(store, source, "u1", "Spritpreise & Tankerkönig", BRIEF)
    msg = store.add_message(source, "assistant", "ok", "[]")
    [row] = store.take_new_chat_suggestions(source)
    store.update_new_chat_suggestion(row["id"], message_id=msg.id)
    row = store.get_new_chat_suggestion(row["id"])
    store.set_message_events(msg.id, json.dumps([new_chat.event_of(row)]))
    body = {"suggestion_id": row["id"], "brief": BRIEF, "start": True, "background": True, "language": "de"}

    async def body_of(_request):
        return dict(body)

    async def create(_hass, request, provider, model):
        return store.create_session("u1", provider)

    monkeypatch.setattr(http, "_hass", lambda request: hass)
    monkeypatch.setattr(http, "_json_body", body_of)
    monkeypatch.setattr(http, "_create_chat", create)

    async def run():
        view = object.__new__(http.NewChatContinueView)
        response = await view.post(_view_request(), source)
        await asyncio.gather(*list(data["chat_jobs"]))
        return json.loads(response.body)

    created = asyncio.run(run())
    title = store.get_session("u1", created["id"]).title
    assert title == new_chat_titles.title_from_prompt(BRIEF) and title != "Spritpreise & Tankerkönig"
    assert created["title"] == title
    first = store.list_messages(created["id"])[0]
    assert first.role == "user" and first.content == BRIEF
    event = json.loads(store.get_message(msg.id).events)[0]
    assert event["status"] == "used" and event["target"] == created["id"] and event["target_title"] == title
    # No brief: refused.
    body["brief"] = " "
    with pytest.raises(http.web.HTTPBadRequest):
        asyncio.run(object.__new__(http.NewChatContinueView).post(_view_request(), source))
    store.close()


def test_continue_rejects_an_existing_chat_that_is_gone(tmp_path, monkeypatch) -> None:
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    source = _chat(store, 5)
    foreign = store.create_session("u2", "cloud").id
    view = object.__new__(http.NewChatContinueView)
    for wanted in (foreign, source, "nope"):
        with pytest.raises(http.web.HTTPNotFound):
            asyncio.run(
                view._existing(_view_request(), hass, store, "u1", store.get_session("u1", source), None, wanted, BRIEF, {})
            )
    store.close()


def test_busy_existing_chat_queues_and_the_server_sends_it_after_the_reply(tmp_path, monkeypatch) -> None:
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    settings.busy_input = "queue"
    other = store.create_session("u1", "cloud")
    store.rename_session("u1", other.id, "Heimnetz Audit")
    waits: list = []
    monkeypatch.setattr(http, "_wait_and_send", lambda *args: waits.append(args))

    async def run():
        lock = data["locks"].setdefault(other.id, asyncio.Lock())
        await lock.acquire()
        state = await http.deliver_to_chat(hass, "u1", True, other, BRIEF, "de", "", continued_from="")
        box = http.steer_box(hass, other.id)
        [item] = box.items
        assert item.state == "queued" and item.text == BRIEF
        assert store.list_messages(other.id) == []
        # The reply ends; no page sends it: the server does.
        task = asyncio.create_task(
            http._send_when_free(hass, "u1", True, other.id, item.id, "de", "", "", wait=5, grace=0.05, poll=0.01)
        )
        await asyncio.sleep(0.05)
        assert not task.done()
        lock.release()
        sent_it = await task
        await asyncio.gather(*list(data["chat_jobs"]))
        return state, sent_it

    state, sent_it = asyncio.run(run())
    assert state == "queued" and sent_it is True and len(waits) == 1
    assert [m.content for m in store.list_messages(other.id) if m.role == "user"] == [BRIEF]
    assert http.steer_box(hass, other.id) is None
    store.close()


def test_queued_message_a_page_already_sent_is_not_sent_twice(tmp_path, monkeypatch) -> None:
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    other = store.create_session("u1", "cloud")
    box = http.steer_box(hass, other.id, create=True)
    item = box.add(BRIEF, "queued")

    async def run():
        task = asyncio.create_task(
            http._send_when_free(hass, "u1", True, other.id, item.id, "de", "", "", wait=5, grace=0.2, poll=0.01)
        )
        await asyncio.sleep(0.05)
        assert box.claim(item.id) is not None  # a page that follows the chat sent it
        return await task

    assert asyncio.run(run()) is False
    assert store.list_messages(other.id) == []
    store.close()


def test_busy_existing_chat_with_steering_goes_into_the_running_reply(tmp_path, monkeypatch) -> None:
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    settings.busy_input = "steer"
    other = store.create_session("u1", "cloud")
    told: list = []
    turn = SimpleNamespace(steer_kind="boundary", publish=told.append)
    monkeypatch.setattr(http, "live_turn", lambda hass_, sid: turn if sid == other.id else None)
    monkeypatch.setattr(http, "_wait_and_send", lambda *args: pytest.fail("no server wait for a steered message"))
    state = asyncio.run(http.deliver_to_chat(hass, "u1", True, other, BRIEF, "de", ""))
    assert state == "pending"
    [item] = http.steer_box(hass, other.id).items
    assert item.state == "pending" and told and told[-1]["state"] == "pending"
    store.close()


def test_continue_a_reply_in_a_new_chat(tmp_path, monkeypatch) -> None:
    """1.6.4b15: the reply row's button. The page sends question + quoted reply as the brief and the reply's
    text; the new chat starts with it, gets the source context, and the reply shows "Continued in"."""
    store, data, hass, settings, agent, sent = _setup(tmp_path, monkeypatch)
    source = _chat(store, 5)
    store.add_message(source, "user", "Welche Ports sind offen?")
    reply = store.add_message(source, "assistant", "Die Fritzbox hat 3 offene Ports.", "[]")
    brief = (
        "Welche Ports sind offen?\n\nAntwort aus dem Chat „Tailscale“:\n> Die Fritzbox hat 3 offene Ports."
        "\n\nLass uns hier damit weitermachen."
    )
    body = {"brief": brief, "reply_text": "Die Fritzbox hat 3 offene Ports.", "start": True, "background": True}

    async def body_of(_request):
        return dict(body)

    async def create(_hass, request, provider, model):
        return store.create_session("u1", provider)

    monkeypatch.setattr(http, "_hass", lambda request: hass)
    monkeypatch.setattr(http, "_json_body", body_of)
    monkeypatch.setattr(http, "_create_chat", create)

    async def run():
        view = object.__new__(http.NewChatContinueView)
        response = await view.post(_view_request(), source)
        await asyncio.gather(*list(data["chat_jobs"]))
        return json.loads(response.body)

    created = asyncio.run(run())
    first = store.list_messages(created["id"])[0]
    assert first.role == "user" and first.content == brief
    # Titled from its first message like every new chat: the question.
    assert store.get_session("u1", created["id"]).title == new_chat_titles.title_from_prompt(brief)
    assert created["title"].startswith("Welche Ports")
    # The agent gets the source chat's title and id for read_chat.
    assert f"chat id {source}" in agent.seen[-1] and "read_chat" in agent.seen[-1]
    [event] = json.loads(store.get_message(reply.id).events)
    assert event == {
        "type": "new_chat",
        "manual": True,
        "status": "used",
        "target": created["id"],
        "target_title": created["title"],
    }
    # No agent suggestion involved: the limits are untouched.
    assert store.list_new_chat_suggestions(source) == []
    store.close()


def test_new_chat_button_option_defaults_on() -> None:
    from custom_components.ai_workspace import const
    from custom_components.ai_workspace.models import Settings

    assert const.CONF_NEW_CHAT_BUTTON == "new_chat_button"
    assert Settings.__dataclass_fields__["new_chat_button"].default is True
    base = Path(__file__).resolve().parents[1] / "custom_components" / "ai_workspace"
    files = [base / "strings.json", *sorted((base / "translations").glob("*.json"))]
    assert len(files) == 16
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        for step in (data["config"]["step"]["user"], data["options"]["step"]["init"]):
            chat = step["sections"]["chat"]
            assert chat["data"]["new_chat_button"], path.name
            assert chat["data_description"]["new_chat_button"], path.name
            # The suggestion's text no longer points to the removed ⋯ menu.
            assert "⋯" not in chat["data_description"]["new_chat_suggest"], path.name
