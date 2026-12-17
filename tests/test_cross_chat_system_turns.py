"""No excerpt from another chat for turns AI Workspace starts itself (1.6.5b18).

A Worker-Job notice named a chat ("... im Chat TV Licht geht nicht an ...") and got its excerpt:
naming a chat picks it even with Cross chat off, so ``cross and notice is None`` was not enough.
Now automatic notices, background turns, queued steer messages, task runs and Fallback handoffs
get none, neither a new one nor one carried over from an earlier turn; very short messages neither.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

http = pytest.importorskip("custom_components.ai_workspace.http")
from custom_components.ai_workspace import chat_scope as scope  # noqa: E402
from custom_components.ai_workspace import fallback  # noqa: E402
from custom_components.ai_workspace import job_followup, new_chat, steer  # noqa: E402
from custom_components.ai_workspace.chat_scope import CROSS_MARK, PRIOR_EXCERPT_LEAD  # noqa: E402
from test_cross_chat_payload import _Cloud, _Runtime, _setup, _turn  # noqa: E402

NOTICE = {"state": "completed", "job_id": "115cc5e5aa", "text": "Bewässerungschat geprüft, im Chat TV Licht geht nicht an"}


def _with_tv_chat(store):
    tv = store.create_session("u1", "cursor")
    store.rename_session("u1", tv.id, "TV Licht geht nicht an")
    store.add_message(tv.id, "user", "Warum geht das TV Licht nicht an?")
    store.add_message(tv.id, "assistant", "Die Steckdose light.tv_ambilight ist aus.")
    return tv


async def _server_turn(hass, data, settings, store, session_id, message, body):
    """A turn without a page, as start_notice_turn / start_continue_turn start it."""
    session = store.get_session("u1", session_id)
    lock = asyncio.Lock()
    await lock.acquire()
    view = object.__new__(http.ChatView)
    task = await view._start(None, hass, data, settings, store, "u1", True, session, body, [], [], message, lock)
    await task


def _server_env(tmp_path, monkeypatch, providers, cross=True):
    store, current, data, hass, settings, seen = _setup(tmp_path, monkeypatch, providers)
    settings.cross_chat = cross
    hass.config = SimpleNamespace(external_url="http://ha:8123", internal_url="", language="de")
    import custom_components.ai_workspace.conversation as conversation

    async def token(*_a, **_k):
        return "t"

    monkeypatch.setattr(conversation, "_login_token", token)
    _with_tv_chat(store)
    return store, current, data, hass, settings, seen


def _no_excerpt_stored(store, session_id) -> None:
    for row in store.list_messages(session_id):
        events = json.loads(row.events or "[]")
        assert not any(item.get("type") == scope.CROSS_EVENT for item in events if isinstance(item, dict))


def test_notice_turn_gets_no_excerpt_even_when_it_names_chats(tmp_path, monkeypatch) -> None:
    store, current, data, hass, settings, seen = _server_env(tmp_path, monkeypatch, {"claude": _Runtime("claude")})
    message = job_followup.notice_message([NOTICE], "de")
    # The bug: the notice text names chats, so the named-chat rule picked one despite notice turns.
    assert scope.other_chat_context(store, "u1", current.id, message, False)[0]
    body = {"language": "de", "notice": job_followup.notice_event([NOTICE], "de")}
    asyncio.run(_server_turn(hass, data, settings, store, current.id, message, body))
    assert CROSS_MARK not in seen[-1]["message"] and "ambilight" not in seen[-1]["message"]
    _no_excerpt_stored(store, current.id)
    store.close()


def test_notice_turn_does_not_carry_an_earlier_excerpt(tmp_path, monkeypatch) -> None:
    store, current, data, hass, settings, seen = _server_env(tmp_path, monkeypatch, {"claude": _Runtime("claude")})

    async def run():
        await _turn(hass, data, settings, store, current.id, "Schau in den Bewässerungschat und mach eine Tabelle daraus")
        message = job_followup.notice_message([{"state": "completed", "job_id": "abc", "text": "fertig"}], "de")
        body = {"language": "de", "notice": job_followup.notice_event([{"state": "completed", "job_id": "abc"}], "de")}
        await _server_turn(hass, data, settings, store, current.id, message, body)

    asyncio.run(run())
    assert CROSS_MARK in seen[0]["message"]
    assert PRIOR_EXCERPT_LEAD not in seen[-1]["handoff"] and "| Zone 2 | 6 min |" not in seen[-1]["handoff"]
    store.close()


def test_notice_history_for_cloud_agents_has_no_earlier_excerpt() -> None:
    note = f"{CROSS_MARK}\nRead-only excerpt from the chat \"Bewässerung\".\n\n| Zone 1 | 3 min |"
    event = json.dumps([scope.cross_chat_event(note, [{"id": "w", "title": "Bewässerung"}])])
    rows = [
        SimpleNamespace(role="user", content="Was war im Bewässerung chat?", events=event),
        SimpleNamespace(role="assistant", content="Zone 1 läuft 3 Minuten.", events="[]"),
        SimpleNamespace(role="user", content="[Worker-Job abc abgeschlossen]", events=json.dumps([{"type": "job_notice"}])),
    ]
    assert scope.prior_excerpt(rows) == ""
    assert scope.with_prior_excerpt([{"role": "user", "content": "x"}], rows, "[Worker-Job abc abgeschlossen]") == [
        {"role": "user", "content": "x"}
    ]
    assert PRIOR_EXCERPT_LEAD not in scope.handoff_note(rows, "Chat")


@pytest.mark.parametrize("continued", [False, True])
def test_background_turn_gets_no_excerpt(tmp_path, monkeypatch, continued) -> None:
    store, current, data, hass, settings, seen = _server_env(tmp_path, monkeypatch, {"claude": _Runtime("claude")})
    body = {"language": "de", "server_origin": "http://ha:8123"}
    if continued:
        source = store.create_session("u1", "claude")
        store.rename_session("u1", source.id, "Quelle")
        body["continued_from"] = source.id
    asyncio.run(
        _server_turn(hass, data, settings, store, current.id, "Schau in den Bewässerungschat und mach eine Tabelle", body)
    )
    assert CROSS_MARK not in seen[-1]["message"] and "| Zone 1 |" not in seen[-1]["handoff"]
    _no_excerpt_stored(store, current.id)
    store.close()


def test_queued_steer_message_gets_no_excerpt(tmp_path, monkeypatch) -> None:
    cloud = _Cloud()
    store, current, data, hass, settings, _seen = _setup(tmp_path, monkeypatch, {"cloud": cloud})
    settings.cross_chat = True
    asyncio.run(
        _turn(hass, data, settings, store, current.id, "Was war im Bewässerung chat?", {"steer_id": "s-1"})
    )
    assert CROSS_MARK not in cloud.seen[0]
    _no_excerpt_stored(store, current.id)
    store.close()


def test_system_turn_events_match_their_modules() -> None:
    assert job_followup.EVENT_TYPE in scope.SYSTEM_TURN_EVENTS
    assert new_chat.SOURCE_EVENT in scope.SYSTEM_TURN_EVENTS
    assert steer.stored_events(steer.SteerItem(text="x", state=steer.QUEUED))[0]["type"] in scope.SYSTEM_TURN_EVENTS
    prompt = fallback.handoff_prompt("x", fallback.TurnJournal(), failed_agent="A", reason="limit")
    assert prompt.startswith(scope.HANDOFF_HEAD)


@pytest.mark.parametrize("message", ["Status?", "weiter", "ja bitte", "TV Licht?"])
def test_very_short_messages_get_no_automatic_excerpt(tmp_path, monkeypatch, message) -> None:
    store, current, data, hass, settings, seen = _setup(tmp_path, monkeypatch, {"claude": _Runtime("claude")})
    settings.cross_chat = True
    _with_tv_chat(store)
    status = store.create_session("u1", "cursor")
    store.rename_session("u1", status.id, "Status")
    store.add_message(status.id, "assistant", "Alles läuft.")
    assert scope.other_chat_context(store, "u1", current.id, message, True) == ("", [])
    # Naming a chat stays explicit, short or not.
    assert scope.other_chat_context(store, "u1", current.id, "Bewässerungschat?", True)[0]
    store.close()


# --- Fallback handoff -----------------------------------------------------------------------------


def test_fallback_handoff_carries_no_excerpt(tmp_path, monkeypatch) -> None:
    from test_fallback_chat import LIMIT, _runtime_pair
    from test_fallback_chat import _setup as fallback_setup
    from test_fallback_chat import _turn as fallback_turn

    scripts = {"claude": [LIMIT], "cursor": [{"type": "text", "delta": "Fertig."}]}
    env = fallback_setup(tmp_path, monkeypatch, _runtime_pair(), scripts, chain=["a-claude", "a-cursor"])
    water = env.store.create_session("u1", "a-claude")
    env.store.rename_session("u1", water.id, "Bewässerung")
    env.store.add_message(water.id, "assistant", "| Zone | Dauer |\n| --- | --- |\n| Zone 1 | 3 min |")
    asyncio.run(fallback_turn(env, "Schau in den Bewässerungschat und mach eine Tabelle daraus"))
    first, handed = env.runtime_seen
    assert CROSS_MARK in first["message"]
    assert "[Agent handoff]" in handed["message"] and "Schau in den Bewässerungschat" in handed["message"]
    assert CROSS_MARK not in handed["message"] and "| Zone 1 |" not in handed["message"]
    assert PRIOR_EXCERPT_LEAD not in handed["handoff"] and "| Zone 1 |" not in handed["handoff"]
    env.store.close()


def test_handoff_prompt_history_gets_no_earlier_excerpt() -> None:
    note = f"{CROSS_MARK}\nexcerpt"
    event = json.dumps([scope.cross_chat_event(note, [])])
    rows = [
        SimpleNamespace(role="user", content="Was war im Bewässerung chat?", events=event),
        SimpleNamespace(role="assistant", content="ok", events="[]"),
        SimpleNamespace(role="user", content="Und Zone 2?", events="[]"),
    ]
    history = [{"role": "user", "content": "Was war im Bewässerung chat?"}]
    assert scope.with_prior_excerpt(history, rows, "[Agent handoff] You are taking over ...") == history


# --- Task runs ------------------------------------------------------------------------------------


def test_task_run_handoff_has_no_earlier_excerpt(monkeypatch) -> None:
    from custom_components.ai_workspace import tasks

    note = f"{CROSS_MARK}\nRead-only excerpt from the chat \"Bewässerung\".\n\n| Zone 1 | 3 min |"
    event = json.dumps([scope.cross_chat_event(note, [{"id": "w", "title": "Bewässerung"}])])
    rows = [
        SimpleNamespace(role="user", content="Was war im Bewässerung chat?", events=event),
        SimpleNamespace(role="assistant", content="Zone 1 läuft 3 Minuten.", events="[]"),
    ]

    class _Store:
        def list_messages(self, session_id):
            return list(rows)

        def add_message(self, *args):
            return None

    async def executor(fn, *args):
        return fn(*args)

    hass = SimpleNamespace(async_add_executor_job=executor, config=SimpleNamespace(language="de"))
    data = {"store": _Store(), "settings": SimpleNamespace(context_window=0)}
    seen = {}

    async def open_session(hass_, data_, provider, user_id, chat_id, title):
        return SimpleNamespace(id="task-chat", title=title)

    async def one_turn(hass_, data_, provider, session, user_id, outbound, question, handoff, policy, usage):
        seen["handoff"] = handoff
        seen["outbound"] = outbound
        return tasks._Turn(answer="ok")

    monkeypatch.setattr(tasks, "_open_session", open_session)
    monkeypatch.setattr(tasks, "_one_turn", one_turn)
    monkeypatch.setattr(tasks, "_not_ready", lambda data_, provider: "")
    import custom_components.ai_workspace.local_time as local_time

    monkeypatch.setattr(local_time, "house_zone", lambda hass_: None)
    provider = SimpleNamespace(kind="claude", model="", info=SimpleNamespace(id="c", label="Claude", title="Claude"))
    result = tasks.RunResult() if hasattr(tasks, "RunResult") else None
    asyncio.run(
        tasks._run_chain(
            hass, data, [provider], "u1", "Prüfe die Bewässerung", "Prüfe die Bewässerung",
            {"task": True, "read_only": True}, True, "task-chat", "Check", result,
        )
    )
    assert "Zone 1 läuft" in seen["handoff"]
    assert PRIOR_EXCERPT_LEAD not in seen["handoff"] and CROSS_MARK not in seen["handoff"]
    assert CROSS_MARK not in seen["outbound"]


def test_cloud_task_run_history_gets_no_earlier_excerpt(monkeypatch) -> None:
    from custom_components.ai_workspace import api_provider
    from test_force_tools import _settings

    note = f"{CROSS_MARK}\nexcerpt | Zone 1 | 3 min |"
    event = json.dumps([scope.cross_chat_event(note, [])])
    rows = [
        SimpleNamespace(role="user", content="Was war im Bewässerung chat?", events=event, created_at="", id="1"),
        SimpleNamespace(role="assistant", content="Zone 1 läuft.", events="[]", created_at="", id="2"),
        SimpleNamespace(role="user", content="Prüfe die Zonen", events="[]", created_at="", id="3"),
    ]

    async def executor(fn, *args):
        return fn(*args)

    store = SimpleNamespace(list_messages=lambda session_id: list(rows))
    hass = SimpleNamespace(async_add_executor_job=executor)
    monkeypatch.setattr(api_provider, "house_zone", lambda hass_: None)

    def run(policy):
        provider = api_provider.ApiProvider(hass, _settings("openai"), store)
        provider._http = lambda: None
        seen = {}

        async def loop(http_, history, sent, *args, **kwargs):
            seen["history"] = history
            yield {"type": "text", "delta": "ok"}

        provider._openai = loop

        async def collect():
            session = SimpleNamespace(id="s1", user_id="u1")
            return [e async for e in provider.send(session, "Prüfe die Zonen", lambda _id: None, tools=False, tool_policy=policy)]

        asyncio.run(collect())
        return json.dumps(seen["history"], ensure_ascii=False)

    assert "| Zone 1 | 3 min |" in run(None)
    assert "| Zone 1 | 3 min |" not in run({"task": True, "read_only": True})
