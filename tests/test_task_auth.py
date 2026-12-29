"""Who may run ai_workspace.run_task, and as whom (security fix 1.6.7).

Uses a real Home Assistant core with its real auth manager and service registry: the service is
an admin service, a caller with a user must be an administrator, and only a call without any user
(an automation, which Home Assistant always runs without one) runs as the owner.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("homeassistant.auth")

from homeassistant import auth as ha_auth  # noqa: E402
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER  # noqa: E402
from homeassistant.core import Context, HomeAssistant  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser  # noqa: E402

from custom_components.ai_workspace import tasks  # noqa: E402
from custom_components.ai_workspace.const import DOMAIN  # noqa: E402


class _Store:
    pass


async def _hass(tmp_path, *, owner: bool = True):
    from homeassistant.helpers import device_registry as dr

    hass = HomeAssistant(str(tmp_path))
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    hass.auth = await ha_auth.auth_manager_from_config(hass, [{"type": "homeassistant"}], [])
    store = hass.auth._store
    users = SimpleNamespace()
    # Straight through the store: AuthManager.async_create_user makes users owners before onboarding.
    users.owner = (
        await store.async_create_user("Owner", is_owner=True, is_active=True, group_ids=[GROUP_ID_ADMIN])
        if owner
        else None
    )
    users.admin = await store.async_create_user("Admin", is_owner=False, is_active=True, group_ids=[GROUP_ID_ADMIN])
    users.user = await store.async_create_user("Restricted", is_owner=False, is_active=True, group_ids=[GROUP_ID_USER])
    users.system = await store.async_create_user(
        "Supervisor", is_owner=False, is_active=True, system_generated=True, group_ids=[GROUP_ID_ADMIN]
    )
    hass.data[DOMAIN] = {"store": _Store(), "providers": {}, "chat_jobs": set(), "settings": None}
    return hass, users


@pytest.fixture
def runs(monkeypatch):
    """Every run that got as far as the agent: (user_id, allow_changes)."""
    seen: list[tuple[str, bool]] = []

    monkeypatch.setattr(tasks, "task_agent_chain", lambda hass, data, wanted="": [object()])
    monkeypatch.setattr(tasks, "_agent_label", lambda provider: "Agent")

    async def run_chain(hass, data, chain, user_id, prompt, outbound, policy, keeps_chat, chat_id, title, result):
        seen.append((user_id, not policy["read_only"]))
        result.agent = "Agent"
        result.response = f"ran as {user_id}"

    monkeypatch.setattr(tasks, "_run_chain", run_chain)
    return seen


def _run(coro_factory, tmp_path, **kwargs):
    async def main():
        hass, users = await _hass(tmp_path, **kwargs)
        tasks.async_register_services(hass)
        try:
            return await coro_factory(hass, users)
        finally:
            await hass.async_stop(force=True)

    return asyncio.run(main())


async def _call(hass, context: Context, response: bool = True, **data):
    params = {"prompt": "Read the house and change things", "allow_changes": True, **data}
    return await hass.services.async_call(
        DOMAIN, tasks.SERVICE_RUN_TASK, params, blocking=True, context=context, return_response=response
    )


def test_admin_runs_as_self(tmp_path, runs) -> None:
    async def go(hass, users):
        reply = await _call(hass, Context(user_id=users.admin.id))
        return users, reply

    users, reply = _run(go, tmp_path)
    assert runs == [(users.admin.id, True)]
    assert reply["status"] == tasks.STATUS_OK
    assert reply["response"] == f"ran as {users.admin.id}"


def test_non_admin_is_refused_with_response(tmp_path, runs) -> None:
    async def go(hass, users):
        with pytest.raises(Unauthorized):
            await _call(hass, Context(user_id=users.user.id))
        # A refused call leaves no task marked as running and no last run.
        assert not tasks.task_state(hass).running
        assert tasks.task_state(hass).tasks == {}

    _run(go, tmp_path)
    assert runs == []


def test_non_admin_is_refused_in_background_too(tmp_path, runs) -> None:
    """Without a response the run would start in the background: refused before that, with an error."""

    async def go(hass, users):
        with pytest.raises(Unauthorized):
            await _call(hass, Context(user_id=users.user.id), response=False, task_name="Briefing")
        await asyncio.sleep(0)
        await hass.async_block_till_done()

    _run(go, tmp_path)
    assert runs == []


def test_non_admin_script_context_is_refused(tmp_path, runs) -> None:
    """A script a non-admin starts from a dashboard carries that user's context: refused."""

    async def go(hass, users):
        parent = Context(user_id=users.user.id)
        with pytest.raises(Unauthorized):
            await _call(hass, Context(user_id=users.user.id, parent_id=parent.id))

    _run(go, tmp_path)
    assert runs == []


def test_no_user_runs_as_owner(tmp_path, runs) -> None:
    """An automation (trigger, or triggered by hand: Home Assistant gives it a context without user)."""

    async def go(hass, users):
        started_by = Context(user_id=users.user.id)
        await _call(hass, Context(parent_id=started_by.id))
        await _call(hass, Context())
        return users

    users = _run(go, tmp_path)
    assert runs == [(users.owner.id, True), (users.owner.id, True)]


def test_no_user_in_background_runs_as_owner(tmp_path, runs) -> None:
    async def go(hass, users):
        assert await _call(hass, Context(), response=False) is None
        # A background task: async_block_till_done does not wait for it.
        async with asyncio.timeout(5):
            while not runs:
                await asyncio.sleep(0.01)
        return users

    users = _run(go, tmp_path)
    assert runs == [(users.owner.id, True)]


def test_system_admin_runs_as_owner(tmp_path, runs) -> None:
    """Supervisor (system-generated administrator) is no person: its calls run as the owner."""

    async def go(hass, users):
        await _call(hass, Context(user_id=users.system.id))
        return users

    users = _run(go, tmp_path)
    assert runs == [(users.owner.id, True)]


def test_unknown_user_is_refused(tmp_path, runs) -> None:
    async def go(hass, users):
        with pytest.raises(UnknownUser):
            await _call(hass, Context(user_id="0123456789abcdef"))

    _run(go, tmp_path)
    assert runs == []


def test_without_owner_first_admin_runs_it(tmp_path, runs) -> None:
    async def go(hass, users):
        await _call(hass, Context())
        return users

    users = _run(go, tmp_path, owner=False)
    assert runs == [(users.admin.id, True)]


def test_direct_run_refuses_non_admin(tmp_path, runs) -> None:
    """async_run_task checks the caller itself, not only the service wrapper."""

    async def go(hass, users):
        params = tasks.RUN_TASK_SCHEMA({"prompt": "x", "task_name": "Lights", "allow_changes": True})
        with pytest.raises(Unauthorized):
            await tasks.async_run_task(hass, params, users.user.id)
        assert not tasks.task_state(hass).running
        result = await tasks.async_run_task(hass, params, users.admin.id)
        return users, result

    users, result = _run(go, tmp_path)
    assert result.status == tasks.STATUS_OK
    assert runs == [(users.admin.id, True)]


def test_handler_refuses_even_if_registered_without_admin_wrapper(tmp_path, runs) -> None:
    """Defense in depth: the handler itself refuses a non-admin caller."""

    async def go(hass, users):
        call = SimpleNamespace(
            data=tasks.RUN_TASK_SCHEMA({"prompt": "x"}), context=Context(user_id=users.user.id), return_response=True
        )
        with pytest.raises(Unauthorized):
            await tasks._handle_run_task(hass, call)
        call.return_response = False
        with pytest.raises(Unauthorized):
            await tasks._handle_run_task(hass, call)
        await hass.async_block_till_done()

    _run(go, tmp_path)
    assert runs == []


def test_no_admin_at_all_is_an_error(tmp_path, runs) -> None:
    async def go(hass, users):
        await hass.auth.async_remove_user(users.admin)
        with pytest.raises(HomeAssistantError):
            await _call(hass, Context())

    _run(go, tmp_path, owner=False)
    assert runs == []


def test_service_is_registered_as_admin_service() -> None:
    source = (tasks.__file__)
    text = open(source, encoding="utf-8").read()
    register = text[text.index("def async_register_services") :]
    assert "async_register_admin_service(" in register
    assert "hass.services.async_register(" not in register
