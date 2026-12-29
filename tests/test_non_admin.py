"""Users who are not administrators (option "Allow non-admin users", floating chat), 1.6.8.

Administrator vs. non-admin vs. no user: a non-admin chat only reads Home Assistant, with the
user's own rights; chats are strictly per user, also when a foreign chat id is sent; Usage,
Change History, approval cards and tasks stay with administrators.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web

http = pytest.importorskip("custom_components.ai_workspace.http")
from custom_components.ai_workspace import approvals, house_read  # noqa: E402
from custom_components.ai_workspace.chat_scope import other_chat_context  # noqa: E402
from custom_components.ai_workspace.const import (  # noqa: E402
    DOMAIN,
    NEW_CHAT_RULES,
    READ_ONLY_USER_RULES,
    TASK_RULES,
    workspace_system_prompt,
)
from custom_components.ai_workspace.store import Store  # noqa: E402

ADMIN = SimpleNamespace(id="admin", is_admin=True, name="Admin", system_generated=False, is_active=True)
KID = SimpleNamespace(id="kid", is_admin=False, name="Kid", system_generated=False, is_active=True)


class _Req(dict):
    def __init__(self, hass, user, body=None, query=None):
        super().__init__()
        if user is not None:
            self["hass_user"] = user
        self.app = {"hass": hass}
        self.query = dict(query or {})
        self.headers = {}
        self.host = "ha:8123"
        self.scheme = "http"
        self.transport = None
        self._body = body if body is not None else {}

    async def json(self):
        return self._body


async def _executor(func, *args):
    return func(*args)


def _env(tmp_path: Path, *, allow_users: bool = True):
    store = Store(tmp_path / "db.sqlite")
    secret = store.create_session("admin", "cursor")
    store.rename_session("admin", secret.id, "Admin Geheimnis")
    store.add_message(secret.id, "user", "Wo liegt der Tresorschlüssel?")
    store.add_message(secret.id, "assistant", "Im Keller hinter dem Regal.")
    own = store.create_session("kid", "cursor")
    store.rename_session("kid", own.id, "Hausaufgaben Mathe")
    store.add_message(own.id, "user", "Wie viel ist 7 mal 8?")
    store.add_message(own.id, "assistant", "56")
    settings = SimpleNamespace(
        allow_users=allow_users,
        new_chat_suggest=True,
        change_history=True,
        track_usage=True,
        show_chat_usage=True,
        keep_chats=30,
    )
    data = {"store": store, "locks": {}, "settings": settings, "providers": {}, "chat_jobs": set()}
    hass = SimpleNamespace(
        data={DOMAIN: data},
        async_add_executor_job=_executor,
        config=SimpleNamespace(components=set(), internal_url="http://ha:8123", external_url=None, api=None, language="de"),
    )
    return store, hass, secret, own


def _view(cls):
    return object.__new__(cls)


def _run(coro):
    return asyncio.run(coro)


def _body(response) -> object:
    return json.loads(response.body if getattr(response, "body", None) is not None else response.text)


# --- chats strictly per user ---------------------------------------------------------------------


@pytest.mark.parametrize("who, foreign", [(KID, "secret"), (ADMIN, "own")])
def test_foreign_chat_ids_lead_nowhere(tmp_path, who, foreign) -> None:
    """Every chat endpoint checks the owner on the server: a foreign id is "not found" (also for admins)."""
    store, hass, secret, own = _env(tmp_path)
    target = (secret if foreign == "secret" else own).id
    owner = "admin" if foreign == "secret" else "kid"
    calls = [
        lambda: _view(http.SessionView).get(_Req(hass, who), target),
        lambda: _view(http.SessionView).patch(
            _Req(hass, who, {"title": "Gekapert", "pinned": True, "read": True}), target
        ),
        lambda: _view(http.SessionView).delete(_Req(hass, who), target),
        lambda: _view(http.ChatView).post(_Req(hass, who, {"message": "Lies vor"}), target),
        lambda: _view(http.ChatStopView).post(_Req(hass, who), target),
        lambda: _view(http.ChatLiveView).get(_Req(hass, who), target),
        lambda: _view(http.ChatSteerView).get(_Req(hass, who), target),
        lambda: _view(http.ChatSteerView).post(_Req(hass, who, {"message": "x"}), target),
        lambda: _view(http.ChatSteerItemView).delete(_Req(hass, who), target, "s1"),
        lambda: _view(http.NewChatContinueView).post(_Req(hass, who, {"brief": "Weiter damit"}), target),
        lambda: _view(http.NewChatDismissView).post(_Req(hass, who), target, "n1"),
        lambda: approvals.SessionApprovalsView().get(_Req(hass, who), target),
    ]
    for call in calls:
        with pytest.raises(web.HTTPNotFound):
            _run(call())
    # Nothing changed in the other user's chat.
    kept = store.get_session(owner, target)
    assert kept is not None and kept.title in {"Admin Geheimnis", "Hausaufgaben Mathe"} and not kept.pinned
    assert len(store.list_messages(target)) == 2
    store.close()


def test_chat_list_and_search_show_only_the_users_own_chats(tmp_path) -> None:
    store, hass, secret, own = _env(tmp_path)
    view = _view(http.SessionsView)
    kid_rows = _body(_run(view.get(_Req(hass, KID))))
    assert [row["id"] for row in kid_rows] == [own.id]
    assert _body(_run(view.get(_Req(hass, KID, query={"q": "Geheimnis"})))) == []
    assert _body(_run(view.get(_Req(hass, KID, query={"q": "Tresorschlüssel"})))) == []
    admin_rows = _body(_run(view.get(_Req(hass, ADMIN))))
    assert [row["id"] for row in admin_rows] == [secret.id]
    store.close()


def test_without_the_option_or_a_login_there_is_no_chat(tmp_path) -> None:
    store, hass, _secret, _own = _env(tmp_path, allow_users=False)
    with pytest.raises(web.HTTPForbidden):
        _run(_view(http.SessionsView).get(_Req(hass, KID)))
    with pytest.raises(web.HTTPUnauthorized):
        _run(_view(http.SessionsView).get(_Req(hass, None)))
    with pytest.raises(web.HTTPUnauthorized):
        _run(_view(http.HouseReadMcpView).post(_Req(hass, None, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})))
    # Administrators keep their chat without the option.
    assert _run(_view(http.SessionsView).get(_Req(hass, ADMIN))).status == 200
    store.close()


def test_chat_tools_and_excerpts_never_reach_another_users_chat(tmp_path) -> None:
    store, hass, secret, own = _env(tmp_path)
    view = _view(http.ChatsMcpView)

    def rpc(user, method, params=None):
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        return _body(_run(view.post(_Req(hass, user, body, query={"session": own.id}))))["result"]

    names = [tool["name"] for tool in rpc(KID, "tools/list")["tools"]]
    assert names == ["list_chats", "read_chat"]  # suggest_new_chat only for administrators
    listed = rpc(KID, "tools/call", {"name": "list_chats", "arguments": {}})["structuredContent"]
    assert [chat["id"] for chat in listed["chats"]] == [own.id]
    for wanted in (secret.id, "Admin Geheimnis", "Geheimnis"):
        read = rpc(KID, "tools/call", {"name": "read_chat", "arguments": {"title_or_id": wanted}})
        assert read["structuredContent"]["ok"] is False and "Tresor" not in json.dumps(read)
    refused = rpc(KID, "tools/call", {"name": "suggest_new_chat", "arguments": {"title": "a b c", "brief": "x"}})
    assert "Tresor" not in json.dumps(refused)
    # An administrator's chat with the option on still offers the suggestion.
    admin_names = [
        tool["name"]
        for tool in _body(
            _run(view.post(_Req(hass, ADMIN, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, {"session": secret.id})))
        )["result"]["tools"]
    ]
    assert "suggest_new_chat" in admin_names
    # Cross-chat excerpts come from the user's own chats only, also when the title is named.
    assert other_chat_context(store, "kid", own.id, "Was stand im Chat Admin Geheimnis?", True) == ("", [])
    store.close()


# --- admin-only pages and endpoints --------------------------------------------------------------


def test_usage_change_history_tasks_and_proxy_are_for_administrators(tmp_path, monkeypatch) -> None:
    store, hass, _secret, _own = _env(tmp_path)
    from custom_components.ai_workspace import plan_quota_store, tasks_http

    async def no_refresh(hass_):
        return None

    monkeypatch.setattr(plan_quota_store, "async_refresh_runtime_plan_quota", no_refresh)
    monkeypatch.setattr(http, "dashboard_payload", lambda *a, **k: {"ok": True, "user_id": k.get("user_id")})
    usage, activity = _view(http.UsageView), _view(http.ActivityView)
    for view in (usage, activity):
        with pytest.raises(web.HTTPUnauthorized):
            _run(view.get(_Req(hass, None)))
        with pytest.raises(web.HTTPForbidden):
            _run(view.get(_Req(hass, KID)))
    assert _body(_run(usage.get(_Req(hass, ADMIN)))) == {"ok": True, "user_id": ""}
    assert _body(_run(activity.get(_Req(hass, ADMIN)))) == []
    with pytest.raises(web.HTTPForbidden):
        _run(_view(http.ActivityRollbackView).post(_Req(hass, KID), "1"))
    with pytest.raises(web.HTTPUnauthorized):
        _run(_view(http.McpProxyView).get(_Req(hass, KID)))
    with pytest.raises(web.HTTPUnauthorized):
        _run(_view(tasks_http.TasksView).get(_Req(hass, KID)))
    with pytest.raises(web.HTTPUnauthorized):
        _run(_view(tasks_http.TaskBuildView).post(_Req(hass, KID), ))
    store.close()


def test_approval_cards_are_for_administrators(tmp_path, monkeypatch) -> None:
    store, hass, secret, own = _env(tmp_path)
    from custom_components.ai_workspace import pending_approvals

    monkeypatch.setattr(pending_approvals, "poller", lambda hass_: None)
    card = json.dumps({"message": "Darf ich?", "mode": "form", "schema": {"type": "object", "properties": {}}})
    store.save_approval("k1", own.id, "kid", "elicitation", card, "key", 9e9)
    store.save_approval("w1", "", "", "worker", card, "pending:job", 9e9)
    assert _run(approvals.SessionApprovalsView().get(_Req(hass, KID), own.id)).text == "[]"
    assert _body(_run(approvals.PendingApprovalsView().get(_Req(hass, KID)))) == []
    for item in ("k1", "w1"):
        with pytest.raises(web.HTTPNotFound):
            _run(approvals.ApprovalAnswerView().post(_Req(hass, KID, {"action": "accept"}), item))
    assert {row["id"] for row in store.open_approvals()} == {"k1", "w1"}
    # The non-admin's own chat page shows neither cards nor Change History.
    page = _body(_run(_view(http.SessionView).get(_Req(hass, KID), own.id)))
    assert page["approvals"] == [] and page["has_activity"] is False
    # Worker cards of no chat stay with administrators.
    pending = _body(_run(approvals.PendingApprovalsView().get(_Req(hass, ADMIN))))
    assert [row["id"] for row in pending] == ["w1"]
    store.close()


def test_ui_hides_usage_and_change_history_for_non_admins(tmp_path, monkeypatch) -> None:
    store, hass, _secret, _own = _env(tmp_path)
    from custom_components.ai_workspace import voice

    settings = hass.data[DOMAIN]["settings"]
    for key, value in {
        "enable_dictate": False,
        "stt_engine": "browser",
        "tts_engine": "off",
        "speak_replies": False,
        "tts_natural": True,
        "ui_theme": "standard",
        "default_agent": "conversation.openai",
        "model_switcher": False,
        "new_chat_button": True,
        "swipe_unread": True,
        "busy_input": "",
        "fallback_enabled": False,
    }.items():
        setattr(settings, key, value)
    monkeypatch.setattr(voice, "stt_fallback_engine", lambda hass_, settings_: ("", ""))
    monkeypatch.setattr(voice, "overlay_tts_heavy", lambda hass_, engine: False)
    monkeypatch.setattr(
        http, "list_assist_agents", lambda hass_: [{"id": "conversation.openai", "label": "OpenAI", "kind": "assist"}]
    )
    kid = _body(_run(_view(http.UiView).get(_Req(hass, KID))))
    admin = _body(_run(_view(http.UiView).get(_Req(hass, ADMIN))))
    assert kid["read_only"] is True and admin["read_only"] is False
    for key in ("change_history", "track_usage", "show_chat_usage"):
        assert kid[key] is False and admin[key] is True
    # Home Assistant's own conversation agents are never a non-admin's default.
    assert kid["default_agent"] == "" and admin["default_agent"] == "conversation.openai"
    store.close()


def test_home_assistant_conversation_agents_are_not_offered_to_non_admins(tmp_path, monkeypatch) -> None:
    store, hass, _secret, own = _env(tmp_path)
    row = {"id": "conversation.openai", "label": "OpenAI", "kind": "assist", "available": True}
    monkeypatch.setattr(http, "list_assist_agents", lambda hass_: [dict(row)])
    monkeypatch.setattr(http, "assist_agent_ids", lambda hass_: {row["id"]})
    view = _view(http.ProvidersView)
    assert _body(_run(view.get(_Req(hass, KID)))) == []
    assert [item["id"] for item in _body(_run(view.get(_Req(hass, ADMIN))))] == [row["id"]]
    with pytest.raises(web.HTTPBadRequest):
        _run(_view(http.SessionView).patch(_Req(hass, KID, {"agent": row["id"]}), own.id))
    store.close()


# --- read-only tools with the user's own rights -----------------------------------------------


class _Hints:
    def __init__(self, read_only: bool) -> None:
        self.read_only = read_only


class _Tool:
    def __init__(self, name, hints=None, calls=None):
        self.name = name
        self.description = f"{name} tool"
        self.parameters = None
        self.calls = calls if calls is not None else []
        if hints is not None:
            self.annotations = hints


class ActionTool(_Tool):
    """Like Home Assistant's tool for a script exposed to Assist."""


def test_which_home_assistant_tools_count_as_reading() -> None:
    read = house_read.is_house_read_tool
    # Home Assistant 2026.x says it itself; its default for an undeclared tool is "writes".
    assert read(_Tool("homeassistant__GetLiveContext", _Hints(True)))
    assert not read(_Tool("HassTurnOn", _Hints(False)))
    assert not read(_Tool("HassGetWeather", _Hints(False)))
    # Older Home Assistant without annotations: the name decides, unknown names write.
    assert read(_Tool("GetLiveContext")) and read(_Tool("GetDateTime")) and read(_Tool("HassGetState"))
    for name in ("HassTurnOn", "HassTurnOff", "HassLightSet", "HassClimateSetTemperature", "HassMediaUnpause",
                 "homeassistant__call_action", "intent__schedule_command", "HassListAddItem", "morning_routine"):
        assert not read(_Tool(name)), name
    # A script is never a read, whatever its name or annotation says.
    assert not read(ActionTool("script__get_forecast"))
    assert not read(ActionTool("get_status", _Hints(True)))
    assert not read(_Tool("ai_workspace__run_task", _Hints(True)))


def _fake_llm(monkeypatch):
    from homeassistant.helpers import llm

    seen = {"contexts": [], "calls": []}

    class _Api:
        custom_serializer = None

        def __init__(self) -> None:
            self.tools = [
                _Tool("homeassistant__GetLiveContext", _Hints(True)),
                _Tool("HassTurnOn", _Hints(False)),
                ActionTool("script__alarm_off"),
            ]

        async def async_call_tool(self, tool_input):
            seen["calls"].append(tool_input.tool_name)
            return SimpleNamespace(data={"success": True, "result": "Küche: Licht an"}, error=False)

    async def get_api(hass, api_id, llm_context):
        seen["contexts"].append((api_id, llm_context))
        return _Api()

    monkeypatch.setattr(llm, "async_get_api", get_api)
    return seen


def test_read_client_runs_with_the_users_own_context_and_refuses_writes(monkeypatch) -> None:
    seen = _fake_llm(monkeypatch)
    client = house_read.HouseReadClient(SimpleNamespace(), "kid")
    tools = _run(client.list_tools())
    assert [tool["name"] for tool in tools] == ["homeassistant__GetLiveContext"]
    assert tools[0]["annotations"] == {"readOnlyHint": True}
    refused = _run(client.call_tool("HassTurnOn", {"name": "Küche"}))
    script = _run(client.call_tool("script__alarm_off", {}))
    assert refused["isError"] is True and "not a Home Assistant administrator" in refused["content"][0]["text"]
    assert script["isError"] is True
    done = _run(client.call_tool("homeassistant__GetLiveContext", {}))
    assert done["isError"] is False and "Küche" in done["content"][0]["text"]
    # Only the read tool ever ran, and always as the chatting user (never the owner or an admin).
    assert seen["calls"] == ["homeassistant__GetLiveContext"]
    assert {api_id for api_id, _ in seen["contexts"]} == {"assist"}
    assert {ctx.context.user_id for _, ctx in seen["contexts"]} == {"kid"}


def test_read_mcp_endpoint_lists_and_calls_only_reads(tmp_path, monkeypatch) -> None:
    store, hass, _secret, _own = _env(tmp_path)
    seen = _fake_llm(monkeypatch)
    view = _view(http.HouseReadMcpView)

    def rpc(method, params=None):
        body = {"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}}
        return _body(_run(view.post(_Req(hass, KID, body))))["result"]

    assert [tool["name"] for tool in rpc("tools/list")["tools"]] == ["homeassistant__GetLiveContext"]
    assert rpc("tools/call", {"name": "HassTurnOn", "arguments": {"name": "Küche"}})["isError"] is True
    assert seen["calls"] == []
    assert {ctx.context.user_id for _, ctx in seen["contexts"]} == {"kid"}
    store.close()


# --- every engine: the turn of a non-admin is read-only ---------------------------------------


class _Stream:
    def __init__(self):
        self.status = 200

    @property
    def content(self):
        outer = self

        class _Content:
            async def iter_any(self_inner):
                yield b'event: done\ndata: {"type": "done", "answer": "ok"}\n\n'

        return _Content()

    def release(self):
        return None


def _runtime_payload(monkeypatch, *, read_only: bool, admin: bool, kind: str = "claude") -> tuple[dict, dict]:
    sent: dict = {}
    prompt: dict = {}

    class Session:
        async def post(self, url, json=None, headers=None, timeout=None):
            sent.update(json or {})
            return _Stream()

    async def ensure(*args, **kwargs):
        return True

    def standing(settings, **kwargs):
        prompt.update(kwargs)
        return "PROMPT"

    settings = SimpleNamespace(
        mcp_servers={"ha-mcp": {"type": "http", "url": "http://ha:9583/private"}, "worker": {"type": "http", "url": "http://w/mcp"}},
        mcp_kind="",
        model="",
        shorten_mcp_results=True,
        change_history=True,
        notes=True,
    )
    hass = SimpleNamespace(
        data={http.DOMAIN: {"runtime_url": "http://rt:8090", "settings": settings, "providers": {}}},
        config=SimpleNamespace(components={"mcp_server"}, internal_url="http://ha:8123", external_url=None, api=None, language="de"),
    )
    monkeypatch.setattr(http, "async_get_clientsession", lambda hass_: Session())
    monkeypatch.setattr(http, "_ensure_runtime_session", ensure)
    monkeypatch.setattr(http, "_runtime_headers_for", lambda *a, **k: {})
    monkeypatch.setattr(http, "standing_chat_prompt", standing)
    monkeypatch.setattr(http, "house_zone", lambda hass_: None)
    monkeypatch.setattr(http, "issue_callback_key", lambda *a, **k: "key")
    monkeypatch.setattr(http, "for_runtime", lambda servers, *a, **k: servers)
    monkeypatch.setattr(http, "ha_hosts", lambda hass_: frozenset({"ha"}))
    monkeypatch.setattr(http, "hass_mcp_server_url", lambda hass_: "http://ha:8123/api/mcp")
    import custom_components.ai_workspace.discovery as discovery
    import custom_components.ai_workspace.notes as notes

    monkeypatch.setattr(discovery, "_runtime_hass_url", lambda hass_: "http://ha:8123")
    monkeypatch.setattr(notes, "notes_update", lambda *a, **k: "")
    monkeypatch.setattr(notes, "notes_mcp_url", lambda hass_: "http://ha:8123/api/ai_workspace/notes/mcp")
    chat = SimpleNamespace(id="s1", agent_id="", provider=kind)

    async def collect():
        return [
            e
            async for e in http._runtime_chat(
                hass,
                "kid" if read_only else "admin",
                chat,
                "Schalte das Licht in der Küche ein",
                access_token="kid-token" if read_only else "admin-token",
                admin=admin,
                allow_internet=True,
                runtime_provider=kind,
                read_only=read_only,
            )
        ]

    _run(collect())
    return sent, prompt


@pytest.mark.parametrize("kind", ["claude", "codex", "cursor"])
def test_runtime_turn_of_a_non_admin_is_read_only(monkeypatch, kind) -> None:
    # admin=True is passed on purpose: read_only wins, a non-admin turn can never be an admin turn.
    sent, prompt = _runtime_payload(monkeypatch, read_only=True, admin=True, kind=kind)
    servers = sent["mcp"]["servers"]
    assert set(servers) == {"mcp", "chats"}
    assert servers["mcp"]["url"] == "http://ha:8123/api/ai_workspace/house/mcp"
    assert all("/api/mcp" not in cfg["url"] and "9583" not in cfg["url"] for cfg in servers.values())
    # The user's own login, never the owner's or an administrator's token.
    assert {cfg["headers"]["Authorization"] for cfg in servers.values()} == {"Bearer kid-token"}
    assert sent["mcp"]["exclusive"] is True
    assert sent["tool_policy"] == {"read_only": True, "web": False}
    assert sent["full_tools"] is False and sent["allow_internet"] is False
    assert prompt.get("read_only") is True and prompt.get("admin") is False


def test_runtime_turn_of_an_admin_is_unchanged(monkeypatch) -> None:
    sent, prompt = _runtime_payload(monkeypatch, read_only=False, admin=True)
    assert "tool_policy" not in sent
    assert {"ha-mcp", "worker", "chats"} <= set(sent["mcp"]["servers"])
    assert sent["full_tools"] is True and sent["allow_internet"] is True
    assert "read_only" not in prompt


def test_cloud_agent_of_a_non_admin_gets_only_read_tools(monkeypatch) -> None:
    from custom_components.ai_workspace.api_provider import ApiProvider
    from test_allow_internet import _settings

    _fake_llm(monkeypatch)
    settings = _settings(
        allow_internet=True,
        house_map=True,
        notes=True,
        mcp_servers={"worker": {"type": "http", "url": "http://worker.invalid/mcp"}},
    )
    hass = SimpleNamespace(
        data={DOMAIN: {"settings": SimpleNamespace(new_chat_suggest=True)}},
        config=SimpleNamespace(components=set(), internal_url="http://ha:8123", external_url=None, api=None),
        async_add_executor_job=_executor,
    )
    provider = ApiProvider(hass, settings, SimpleNamespace())
    bundle, skipped, _error = _run(provider._open_tools(None, "kid-token", True, "kid", "s1", read_only=True))
    assert skipped == [] and set(bundle.names) == {"home-assistant", "chats"}
    names = {bundle.original_name(tool["name"]) for tool in bundle.tools}
    assert names == {"homeassistant__GetLiveContext", "list_chats", "read_chat"}


def test_prompt_tells_the_agent_and_drops_admin_rules() -> None:
    settings = SimpleNamespace(new_chat_suggest=True, job_followup=True, house_map=True, notes=False)
    text = workspace_system_prompt(settings, admin=True, read_only=True)
    assert READ_ONLY_USER_RULES in text
    assert TASK_RULES.strip() not in text and NEW_CHAT_RULES.strip() not in text
    admin = workspace_system_prompt(settings, admin=True)
    assert READ_ONLY_USER_RULES not in admin and TASK_RULES.strip() in admin


class _RuntimeAgent:
    def __init__(self, kind: str):
        self.kind = kind
        self.token_mode = "off"
        self.model = ""
        self.effort = ""
        self.api_key = ""
        self.allow_internet = True
        self.info = SimpleNamespace(available=True, label=kind, id=kind)


class _CloudAgent:
    kind = "api"
    allow_internet = True
    model = "m"
    token_mode = "off"
    info = SimpleNamespace(available=True, label="Cloud", id="cloud")

    def __init__(self):
        self.calls: list[dict] = []

    async def send(self, session, message, on_agent_id, **kwargs):
        self.calls.append(kwargs)
        yield {"type": "text", "delta": "ok"}


@pytest.mark.parametrize("admin", [False, True])
def test_chat_turn_hands_read_only_to_every_engine(tmp_path, monkeypatch, admin) -> None:
    store = Store(tmp_path / "db.sqlite")
    user = "admin" if admin else "kid"
    runtime_calls: list[dict] = []
    assist_calls: list[str] = []
    cloud = _CloudAgent()
    providers = {"claude": _RuntimeAgent("claude"), "cloud": cloud}

    async def fake_runtime_chat(hass_, user_id, session, message, *args, **kwargs):
        runtime_calls.append(kwargs)
        yield {"type": "text", "delta": "ok"}

    async def fake_assist(*args, **kwargs):
        assist_calls.append("assist")
        yield {"type": "text", "delta": "ok"}

    async def nothing(*_a, **_k):
        return {}

    class _Response:
        async def prepare(self, request):
            return None

        async def write(self, chunk):
            return None

    monkeypatch.setattr(http, "_runtime_chat", fake_runtime_chat)
    monkeypatch.setattr(http, "async_assist_events", fake_assist)
    monkeypatch.setattr(http, "assist_agent_ids", lambda hass_: {"conversation.openai"})
    monkeypatch.setattr(http, "_activity_kwargs", nothing)
    monkeypatch.setattr(http, "async_bind_runtime", nothing)
    monkeypatch.setattr(http, "_runtime_headers", lambda request_: {})
    monkeypatch.setattr(http, "house_zone", lambda hass_: None)
    monkeypatch.setattr(http.web, "StreamResponse", lambda **_kw: _Response())
    data = {"providers": providers, "chat_jobs": set(), "locks": {}, "store": store}
    hass = SimpleNamespace(
        data={DOMAIN: data},
        async_add_executor_job=_executor,
        auth=SimpleNamespace(async_get_user=lambda uid: asyncio.sleep(0, None)),
    )
    settings = SimpleNamespace(change_history=False, model_switcher=False, cross_chat=False, context_window=0)
    who = ADMIN if admin else KID

    async def turn(provider: str):
        session = store.create_session(user, provider)
        lock = asyncio.Lock()
        await lock.acquire()
        task = await _view(http.ChatView)._start(
            _Req(hass, who), hass, data, settings, store, user, admin, session, {}, [], [], "Licht an?", lock
        )
        await task

    for provider in ("claude", "cloud", "conversation.openai"):
        _run(turn(provider))
    flag = [call.get("read_only", False) for call in runtime_calls] + [call.get("read_only", False) for call in cloud.calls]
    if admin:
        assert assist_calls == ["assist"] and not any(flag)
    else:
        # Home Assistant's own conversation agents act on their own: a non-admin chat never uses one.
        assert assist_calls == [] and flag and all(flag)
    store.close()
