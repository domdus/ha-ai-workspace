"""Push notifications for chats nobody looks at (push_notify.py, 1.6.5b3).

Presence per (user, page), the settle time with a second look, targets per user (mobile_app
config entries) or picked by hand, the payload (deep link, tag, group, channel), clearing on
open, the option switches, and the hooks in the chat turn, approval cards and job notices.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from custom_components.ai_workspace import push_notify as pn

BASE = Path(__file__).resolve().parents[1] / "custom_components" / "ai_workspace"
CHAT = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"


class _Services:
    def __init__(self, names):
        self.names = set(names)
        self.calls = []

    def has_service(self, domain, name):
        return domain == "notify" and name in self.names

    async def async_call(self, domain, service, data, blocking=False):
        self.calls.append((domain, service, data))

    def async_services(self):
        return {"notify": {name: None for name in self.names}}


class _Entries:
    def __init__(self, entries):
        self.entries = entries

    def async_entries(self, domain):
        return list(self.entries) if domain == "mobile_app" else []


class _Store:
    def __init__(self, owners, titles=None):
        self.owners = owners
        self.titles = titles or {}

    def session_owner(self, session_id):
        return self.owners.get(session_id, "")

    def session_titles(self, ids):
        return {sid: self.titles[sid] for sid in ids if sid in self.titles}


def _entry(user_id, name):
    return SimpleNamespace(data={"user_id": user_id, "device_name": name})


class _Hass:
    def __init__(self, settings=None, services=("mobile_app_pixel_8", "mobile_app_ipad", "mobile_app_bob_s_phone", "family"), language="de"):
        self.settings = settings or SimpleNamespace()
        self.store = _Store({CHAT: "anna", "other": "bob"}, {CHAT: "Heizung im Bad"})
        self.data = {"ai_workspace": {"settings": self.settings, "store": self.store}}
        self.config = SimpleNamespace(language=language)
        self.services = _Services(services)
        self.config_entries = _Entries(
            [_entry("anna", "Pixel 8"), _entry("anna", "iPad"), _entry("bob", "Bob's Phone"), _entry("anna", "Old phone")]
        )
        self.tasks = []

    async def async_add_executor_job(self, func, *args):
        return func(*args)

    def async_create_background_task(self, coro, name=None):
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.append(task)
        return task


def _run(coro):
    return asyncio.run(coro)


# --- pure helpers -----------------------------------------------------------------------------


def test_preview_strips_markdown_and_cuts_at_100() -> None:
    text = "## Erledigt\n\n**Die Heizung** im [Bad](/config/areas/bad) ist jetzt `21 °C`.\n- Punkt eins\n- Punkt zwei"
    assert pn.preview(text) == "Erledigt Die Heizung im Bad ist jetzt 21 °C. Punkt eins Punkt zwei"
    long = " ".join(["Wort"] * 60)
    cut = pn.preview(long)
    assert len(cut) <= 100 and cut.endswith("…") and "  " not in cut
    assert pn.preview("```yaml\nkey: 1\n```") == "key: 1"
    assert pn.preview("") == ""


def test_payload_has_deep_link_tag_group_and_channel() -> None:
    data = pn.payload("Heizung im Bad", "Fertig", CHAT)
    assert data["title"] == "Heizung im Bad" and data["message"] == "Fertig"
    extra = data["data"]
    assert extra["clickAction"] == f"/ai-workspace/{CHAT}"
    assert extra["url"] == f"/ai-workspace/{CHAT}"
    assert extra["tag"] == f"ai_workspace_{CHAT}"
    assert extra["group"] == "ai_workspace"
    assert extra["channel"] == "AI Workspace"
    # No actionable buttons (deliberately not now).
    assert "actions" not in extra
    assert pn.clear_payload(CHAT) == {"message": "clear_notification", "data": {"tag": f"ai_workspace_{CHAT}"}}


def test_deep_link_is_the_path_the_page_uses() -> None:
    chat = (BASE / "www" / "chat.js").read_text(encoding="utf-8")
    assert 'return id ? `/ai-workspace/${id}` : "/ai-workspace";' in chat
    assert pn.chat_path(CHAT) == f"/ai-workspace/{CHAT}"


def test_approval_text() -> None:
    card = {"worker": {"tool": "ssh", "user": "root", "host": "router", "command": "sh -s"}}
    assert pn.approval_text(card, "de") == "Freigabe nötig: ssh root@router sh -s"
    assert pn.approval_text(card, "en-GB") == "Approval needed: ssh root@router sh -s"
    assert pn.approval_text({"message": "Allow writing /config?"}, "de") == "Freigabe nötig: Allow writing /config?"


def test_option_switches() -> None:
    on = SimpleNamespace()
    assert all(pn.kind_enabled(on, kind) for kind in pn.KINDS)
    off = SimpleNamespace(push_notify=False)
    assert not any(pn.kind_enabled(off, kind) for kind in pn.KINDS)
    some = SimpleNamespace(push_notify=True, push_replies=False, push_jobs=True, push_approvals=False)
    assert [pn.kind_enabled(some, kind) for kind in pn.KINDS] == [False, True, False]
    assert not pn.kind_enabled(on, "task")


def test_reply_kind_of_notice_turns() -> None:
    assert pn.reply_kind(None) == pn.KIND_REPLY
    assert pn.reply_kind({"type": "job_notice", "jobs": [{"state": "completed", "text": "x"}]}) == pn.KIND_JOB
    assert pn.reply_kind({"type": "job_notice", "jobs": [{"state": "input_required"}]}) == pn.KIND_APPROVAL
    assert pn.notice_text({"jobs": [{"text": "Worker-Job a abgeschlossen: ok"}]}) == "Worker-Job a abgeschlossen: ok"


# --- presence ---------------------------------------------------------------------------------


def test_presence_is_any_visible_page_of_the_user_and_expires() -> None:
    seen = pn.Presence()
    # A visible page counts whatever it shows: this chat, another chat, or no chat (other HA panel).
    seen.report("anna", "phone", "other", True, now=100.0)
    assert seen.present("anna", now=110.0)
    seen.report("anna", "phone", "", True, now=100.0)
    assert seen.present("anna", now=110.0)
    # Presence is per user.
    assert not seen.present("bob", now=110.0)
    assert not seen.present("", now=110.0)
    # No heartbeat for longer than the TTL: gone (page closed, app killed, module not loaded).
    assert not seen.present("anna", now=100.0 + pn.PRESENCE_TTL + 1)
    # Hidden document (app in the background, other tab): not present.
    seen.report("anna", "phone", CHAT, False, now=120.0)
    assert not seen.present("anna", now=121.0)
    # A second device that is visible counts.
    seen.report("anna", "desktop", "", True, now=120.0)
    assert seen.present("anna", now=121.0)
    seen.leave("anna", "desktop")
    assert not seen.present("anna", now=121.0)


# --- targets ----------------------------------------------------------------------------------


def test_targets_are_the_users_companion_apps() -> None:
    hass = _Hass()
    found = pn.PushNotifier(hass)
    # Anna's Pixel and iPad; "Old phone" has no notify service (anymore); Bob's phone is Bob's.
    assert found.targets("anna") == ["mobile_app_pixel_8", "mobile_app_ipad"]
    assert found.targets("bob") == ["mobile_app_bob_s_phone"]
    assert found.targets("carl") == []


def test_targets_picked_in_options_replace_the_automatic_ones() -> None:
    hass = _Hass(SimpleNamespace(push_targets=("notify.family", "gone")))
    assert pn.PushNotifier(hass).targets("anna") == ["family"]
    assert pn.explicit_targets("notify.a, b,notify.a") == ["a", "b"]


# --- the notifier -----------------------------------------------------------------------------


def test_reply_push_after_settle_to_the_users_devices() -> None:
    hass = _Hass()

    async def go():
        found = pn.PushNotifier(hass, settle=0.01)
        assert await found.event(CHAT, pn.KIND_REPLY, "Die Heizung läuft.")
        await asyncio.gather(*hass.tasks)
        return found

    found = _run(go())
    calls = hass.services.calls
    assert [service for _d, service, _data in calls] == ["mobile_app_pixel_8", "mobile_app_ipad"]
    data = calls[0][2]
    assert data["title"] == "Heizung im Bad" and data["message"] == "Die Heizung läuft."
    assert data["data"]["tag"] == f"ai_workspace_{CHAT}"
    assert found.sent[("anna", CHAT)] == ["mobile_app_pixel_8", "mobile_app_ipad"]


def test_no_push_while_the_chat_is_on_screen() -> None:
    hass = _Hass()

    async def go():
        found = pn.PushNotifier(hass, settle=0.01)
        found.presence.report("anna", "desktop", CHAT, True)
        assert not await found.event(CHAT, pn.KIND_REPLY, "x")
        # Bob looking at Anna's chat id changes nothing for Anna (presence is per user).
        found.presence.leave("anna", "desktop")
        found.presence.report("bob", "b", CHAT, True)
        assert await found.event(CHAT, pn.KIND_REPLY, "x")
        await asyncio.gather(*hass.tasks)

    _run(go())
    assert len(hass.services.calls) == 2


def test_no_push_while_any_page_is_visible_in_another_chat_or_panel() -> None:
    hass = _Hass()

    async def go():
        found = pn.PushNotifier(hass, settle=0.01)
        # Anna is in AI Workspace, but in a different chat: the unread dot is enough.
        found.presence.report("anna", "desktop", "other", True)
        assert not await found.event(CHAT, pn.KIND_REPLY, "x")
        # On another Home Assistant panel, AI Workspace still loaded and the page visible.
        found.presence.report("anna", "desktop", "", True)
        assert not await found.event(CHAT, pn.KIND_APPROVAL, "x")
        # The app goes to the background: the push goes out.
        found.presence.report("anna", "desktop", "", False)
        assert await found.event(CHAT, pn.KIND_REPLY, "x")
        await asyncio.gather(*hass.tasks)

    _run(go())
    assert len(hass.services.calls) == 2


def test_presence_view_reports_page_visibility_not_chat() -> None:
    approvals = (BASE / "approvals.py").read_text(encoding="utf-8")
    assert 'await found.report(user_id, client, session_id if visible else "", visible)' in approvals


def test_second_look_after_settle_drops_the_push() -> None:
    hass = _Hass()

    async def go():
        found = pn.PushNotifier(hass, settle=0.05)
        assert await found.event(CHAT, pn.KIND_REPLY, "x")
        # The user opens the app (any chat) within the settle time.
        await asyncio.sleep(0.01)
        found.presence.report("anna", "phone", "other", True)
        await asyncio.gather(*hass.tasks, return_exceptions=True)

    _run(go())
    assert hass.services.calls == []


def test_events_within_settle_are_one_push_approval_wins() -> None:
    hass = _Hass()

    async def go():
        found = pn.PushNotifier(hass, settle=0.03)
        await found.event(CHAT, pn.KIND_APPROVAL, "Freigabe nötig: ssh root@pve")
        await found.event(CHAT, pn.KIND_REPLY, "Ich warte auf die Freigabe.")
        await asyncio.gather(*hass.tasks)
        hass.tasks.clear()
        await found.event(CHAT, pn.KIND_REPLY, "eins")
        await found.event(CHAT, pn.KIND_JOB, "Worker-Job fertig")
        await asyncio.gather(*hass.tasks)

    _run(go())
    messages = [data["message"] for _d, service, data in hass.services.calls if service == "mobile_app_pixel_8"]
    assert messages == ["Freigabe nötig: ssh root@pve", "Worker-Job fertig"]


def test_switches_stop_the_push() -> None:
    for settings, kind in (
        (SimpleNamespace(push_notify=False), pn.KIND_REPLY),
        (SimpleNamespace(push_replies=False), pn.KIND_REPLY),
        (SimpleNamespace(push_jobs=False), pn.KIND_JOB),
        (SimpleNamespace(push_approvals=False), pn.KIND_APPROVAL),
    ):
        hass = _Hass(settings)

        async def go():
            found = pn.PushNotifier(hass, settle=0.0)
            assert not await found.event(CHAT, kind, "x")

        _run(go())
        assert hass.services.calls == []


def test_opening_the_chat_clears_its_notification() -> None:
    hass = _Hass()

    async def go():
        found = pn.PushNotifier(hass, settle=0.0)
        await found.event(CHAT, pn.KIND_REPLY, "x")
        await asyncio.gather(*hass.tasks)
        hass.services.calls.clear()
        # Hidden, or another chat: nothing to clear.
        await found.report("anna", "phone", CHAT, False)
        await found.report("anna", "phone", "other", True)
        assert hass.services.calls == []
        await found.report("anna", "phone", CHAT, True)
        # Only once.
        await found.report("anna", "phone", CHAT, True)

    _run(go())
    assert hass.services.calls == [
        ("notify", "mobile_app_pixel_8", {"message": "clear_notification", "data": {"tag": f"ai_workspace_{CHAT}"}}),
        ("notify", "mobile_app_ipad", {"message": "clear_notification", "data": {"tag": f"ai_workspace_{CHAT}"}}),
    ]


def test_opening_the_chat_drops_a_waiting_push() -> None:
    hass = _Hass()

    async def go():
        found = pn.PushNotifier(hass, settle=0.05)
        await found.event(CHAT, pn.KIND_REPLY, "x")
        await found.report("anna", "phone", CHAT, True)
        await asyncio.gather(*hass.tasks, return_exceptions=True)

    _run(go())
    assert hass.services.calls == []


def test_no_owner_or_no_device_sends_nothing() -> None:
    hass = _Hass(services=())

    async def go():
        found = pn.PushNotifier(hass, settle=0.0)
        assert not await found.event("unknown", pn.KIND_REPLY, "x")
        assert await found.event(CHAT, pn.KIND_REPLY, "x")
        await asyncio.gather(*hass.tasks)
        assert found.sent == {}

    _run(go())
    assert hass.services.calls == []


def test_notify_event_without_notifier_is_harmless() -> None:
    hass = _Hass()
    assert _run(pn.notify_event(hass, CHAT, pn.KIND_REPLY, "x")) is False
    pn.start(hass)
    assert pn.notifier(hass) is not None
    pn.stop(hass)
    assert pn.notifier(hass) is None


# --- hooks --------------------------------------------------------------------------------------


def test_hooks_are_in_place() -> None:
    http = (BASE / "http.py").read_text(encoding="utf-8")
    assert "reply_kind(notice)" in http and "preview(answer) or notice_text(notice)" in http
    approvals = (BASE / "approvals.py").read_text(encoding="utf-8")
    assert "notify_event(hass, session_id, KIND_APPROVAL" in approvals
    assert "register_view(PresenceView)" in approvals
    init = (BASE / "__init__.py").read_text(encoding="utf-8")
    assert "start_push(hass)" in init
    # Tasks have their own notify target: the task runner never reaches the chat push. It only
    # borrows the deep link path, group and channel (1.6.5b14).
    tasks = (BASE / "tasks.py").read_text(encoding="utf-8")
    assert "notify_event" not in tasks and "PushNotifier" not in tasks and "ChatView" not in tasks
    assert "from .push_notify import CHANNEL, GROUP, chat_path" in tasks


def test_approval_card_triggers_push(tmp_path) -> None:
    from custom_components.ai_workspace import approvals

    hass = _Hass()
    row = {"id": "c1", "kind": "pending", "session_id": CHAT, "card": json.dumps({"worker": {"tool": "ssh", "user": "root", "host": "pve", "command": "zfs list"}})}

    class _Store2(_Store):
        def get_approval(self, item_id):
            return row

    hass.data["ai_workspace"]["store"] = _Store2({CHAT: "anna"}, {CHAT: "Pool"})
    hass.bus = SimpleNamespace(async_fire=lambda *a, **k: None)

    async def go():
        found = pn.start(hass)
        found.settle = 0.0
        await approvals._announce(hass, hass.data["ai_workspace"]["store"], "c1", "anna", CHAT)
        await asyncio.gather(*hass.tasks)

    _run(go())
    sent = [data for _d, service, data in hass.services.calls if service == "mobile_app_pixel_8"]
    assert sent and sent[0]["message"] == "Freigabe nötig: ssh root@pve zfs list"
    assert sent[0]["title"] == "Pool"


def test_ended_job_pushes_when_notices_are_off() -> None:
    from custom_components.ai_workspace import job_followup as jf

    hass = _Hass(SimpleNamespace(job_followup=False))
    pushed = []

    async def fake(h, session, kind, text, user_id=""):
        pushed.append((session, kind, text))
        return True

    import custom_components.ai_workspace.push_notify as mod

    original = mod.notify_event
    mod.notify_event = fake
    try:
        found = jf.JobFollowups(hass)
        _run(
            found._push_ended(
                [
                    {"session": CHAT, "state": "completed", "job_id": "418ce7a0", "text": "snapshots deleted"},
                    {"session": CHAT, "state": "input_required", "job_id": "x", "target": "ssh a@b"},
                ]
            )
        )
    finally:
        mod.notify_event = original
    assert pushed == [(CHAT, pn.KIND_JOB, "Worker-Job 418ce7a0 abgeschlossen: snapshots deleted")]


# --- options ------------------------------------------------------------------------------------


def test_push_options_default_on_and_translated() -> None:
    from custom_components.ai_workspace import config_flow, const, yaml_config
    from custom_components.ai_workspace.models import Settings

    for key in ("push_notify", "push_replies", "push_jobs", "push_approvals"):
        assert Settings.__dataclass_fields__[key].default is True
        assert yaml_config.YAML_OPTION_DEFAULTS[key] is True
        assert key in config_flow._SHARED_KEYS
    assert const.CONF_PUSH_TARGETS in config_flow._SHARED_KEYS
    schema = config_flow._push_schema({}, ["mobile_app_pixel_8", "family"]).schema
    fields = {str(key): key for key in schema}
    assert list(fields) == ["push_notify", "push_replies", "push_jobs", "push_approvals", "push_targets"]
    assert all(fields[key].default() is True for key in list(fields)[:4])
    assert fields["push_targets"].default() == []
    off = {str(key): key for key in config_flow._push_schema({"push_notify": False, "push_targets": ["gone"]}, []).schema}
    assert off["push_notify"].default() is False and off["push_targets"].default() == ["gone"]
    flat = config_flow._flatten({"push": {"push_notify": False, "push_targets": ["notify.family"]}})
    assert config_flow._normalize(flat)["push_targets"] == ["family"]
    assert yaml_config.options_from_yaml({"push_notify": False, "job_followup": False}) == {
        "push_notify": False,
        "job_followup": False,
    }
    files = [BASE / "strings.json", *sorted((BASE / "translations").glob("*.json"))]
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        for step in (data["config"]["step"]["user"], data["options"]["step"]["init"]):
            push = step["sections"]["push"]
            assert push["name"], path.name
            for key in fields:
                assert push["data"][key] and push["data_description"][key], (path.name, key)
    de = json.loads((BASE / "translations" / "de.json").read_text(encoding="utf-8"))
    assert de["options"]["step"]["init"]["sections"]["push"]["data"]["push_notify"] == "Push-Benachrichtigungen"
