"""Option "Assist without a user" (1.6.7): Assist turns without a signed-in person.

Restricted for new installs; installs from before keep the administrator's tools and get a repair
notice once. A signed-in person always gets their own rights.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import voluptuous as vol

from custom_components.ai_workspace import conversation
from custom_components.ai_workspace.const import (
    ASSIST_ADMIN_TOOLS,
    ASSIST_NO_USER_NOTE,
    ASSIST_RESTRICTED,
    ASSIST_WITHOUT_USER_ISSUE,
    CONF_ASSIST_WITHOUT_USER,
    DOMAIN,
    assist_without_user_of,
)

BASE = Path(__file__).resolve().parents[1] / "custom_components" / "ai_workspace"
try:  # Home Assistant 2026.x validates with probatio, older releases with voluptuous.
    from probatio.error import Invalid as _ProbatioInvalid

    INVALID: tuple = (vol.Invalid, _ProbatioInvalid)
except ImportError:  # pragma: no cover
    INVALID = (vol.Invalid,)

USERS = {
    "admin": SimpleNamespace(is_admin=True, system_generated=False),
    "kid": SimpleNamespace(is_admin=False, system_generated=False),
    "supervisor": SimpleNamespace(is_admin=True, system_generated=True),
    "content": SimpleNamespace(is_admin=False, system_generated=True),
}


def _hass(mode: str | None):
    async def get_user(user_id):
        return USERS.get(user_id)

    settings = SimpleNamespace(assist_without_user=mode) if mode is not None else None
    return SimpleNamespace(auth=SimpleNamespace(async_get_user=get_user), data={DOMAIN: {"settings": settings}})


def _admin(mode, user_id) -> bool:
    return asyncio.run(conversation._is_admin(_hass(mode), user_id))


def test_mode_parsing_defaults_to_restricted() -> None:
    assert assist_without_user_of(None) == ASSIST_RESTRICTED
    assert assist_without_user_of("bogus") == ASSIST_RESTRICTED
    assert assist_without_user_of(ASSIST_ADMIN_TOOLS) == ASSIST_ADMIN_TOOLS


@pytest.mark.parametrize("user_id", ["", "assist", "supervisor"])
def test_no_person_is_restricted_by_default(user_id) -> None:
    assert not _admin(None, user_id)
    assert not _admin(ASSIST_RESTRICTED, user_id)


@pytest.mark.parametrize("user_id", ["", "assist", "supervisor"])
def test_no_person_gets_admin_tools_only_when_chosen(user_id) -> None:
    assert _admin(ASSIST_ADMIN_TOOLS, user_id)


@pytest.mark.parametrize("mode", [None, ASSIST_RESTRICTED, ASSIST_ADMIN_TOOLS])
def test_signed_in_people_keep_their_own_rights(mode) -> None:
    assert _admin(mode, "admin")
    assert not _admin(mode, "kid")
    assert not _admin(mode, "deleted-user")
    # A non-admin system user never gets the administrator's tools, whatever the option says.
    assert not _admin(mode, "content")


def test_agent_hears_why_it_has_no_tools() -> None:
    hass = _hass(ASSIST_RESTRICTED)
    assert asyncio.run(conversation._no_user_note(hass, "assist", False)) == ASSIST_NO_USER_NOTE
    assert asyncio.run(conversation._no_user_note(hass, "supervisor", False)) == ASSIST_NO_USER_NOTE
    assert asyncio.run(conversation._no_user_note(hass, "assist", True)) == ""
    # A non-admin person is restricted by their own account, not by this option.
    assert asyncio.run(conversation._no_user_note(hass, "kid", False)) == ""


# --- Existing installs keep their behavior and are told -------------------------------------------


class _Entries:
    def __init__(self, entry) -> None:
        self.entry = entry
        self.updates: list[dict] = []

    def async_update_entry(self, entry, *, options=None, data=None):
        if options is not None:
            entry.options = dict(options)
            self.updates.append(dict(options))
        return True

    def async_entries(self, domain=None):
        return [self.entry]


@pytest.fixture
def issues(monkeypatch):
    from homeassistant.helpers import issue_registry as ir

    found: dict[str, dict] = {}

    def create(hass, domain, issue_id, **kwargs):
        found[issue_id] = {"domain": domain, **kwargs}

    def delete(hass, domain, issue_id):
        found.pop(issue_id, None)

    monkeypatch.setattr(ir, "async_create_issue", create)
    monkeypatch.setattr(ir, "async_delete_issue", delete)
    return found


def _entry(options: dict):
    entry = SimpleNamespace(data={}, options=dict(options), entry_id="e1")
    hass = SimpleNamespace(config_entries=_Entries(entry))
    return hass, entry


def test_existing_install_keeps_admin_tools_and_gets_a_notice(issues) -> None:
    from custom_components.ai_workspace import _keep_assist_without_user

    hass, entry = _entry({"allow_users": False})
    _keep_assist_without_user(hass, entry)
    assert entry.options[CONF_ASSIST_WITHOUT_USER] == ASSIST_ADMIN_TOOLS
    assert entry.options["allow_users"] is False
    notice = issues[ASSIST_WITHOUT_USER_ISSUE]
    assert notice["is_fixable"] is True and notice["translation_key"] == ASSIST_WITHOUT_USER_ISSUE
    # Next start: nothing written again, the notice stays until fixed or ignored.
    _keep_assist_without_user(hass, entry)
    assert len(hass.config_entries.updates) == 1
    assert ASSIST_WITHOUT_USER_ISSUE in issues


def test_restricted_install_has_no_notice(issues) -> None:
    from custom_components.ai_workspace import _keep_assist_without_user

    issues[ASSIST_WITHOUT_USER_ISSUE] = {}
    hass, entry = _entry({CONF_ASSIST_WITHOUT_USER: ASSIST_RESTRICTED})
    _keep_assist_without_user(hass, entry)
    assert hass.config_entries.updates == []
    assert ASSIST_WITHOUT_USER_ISSUE not in issues


def test_repair_flow_restricts(issues) -> None:
    from custom_components.ai_workspace.repairs import AssistWithoutUserFlow, async_create_fix_flow

    hass, entry = _entry({CONF_ASSIST_WITHOUT_USER: ASSIST_ADMIN_TOOLS})
    issues[ASSIST_WITHOUT_USER_ISSUE] = {}
    flow = asyncio.run(async_create_fix_flow(hass, ASSIST_WITHOUT_USER_ISSUE, None))
    assert isinstance(flow, AssistWithoutUserFlow)
    flow.hass = hass
    shown = asyncio.run(flow.async_step_init())
    assert shown["step_id"] == "confirm"
    done = asyncio.run(flow.async_step_confirm({}))
    assert done["type"] == "create_entry"
    assert entry.options[CONF_ASSIST_WITHOUT_USER] == ASSIST_RESTRICTED
    assert ASSIST_WITHOUT_USER_ISSUE not in issues


# --- New installs and the options form ------------------------------------------------------------


def test_options_form_offers_the_choice_restricted_first() -> None:
    from custom_components.ai_workspace.config_flow import _SHARED_KEYS, _chat_schema

    assert CONF_ASSIST_WITHOUT_USER in _SHARED_KEYS
    new = _chat_schema({})({})
    assert new[CONF_ASSIST_WITHOUT_USER] == ASSIST_RESTRICTED
    kept = _chat_schema({CONF_ASSIST_WITHOUT_USER: ASSIST_ADMIN_TOOLS})({})
    assert kept[CONF_ASSIST_WITHOUT_USER] == ASSIST_ADMIN_TOOLS
    with pytest.raises(INVALID):
        _chat_schema({})({CONF_ASSIST_WITHOUT_USER: "everything"})


def test_yaml_knows_the_option() -> None:
    from custom_components.ai_workspace.yaml_config import YAML_OPTION_DEFAULTS, YAML_SCHEMA, YAML_SHARED_KEYS

    assert CONF_ASSIST_WITHOUT_USER in YAML_SHARED_KEYS
    assert YAML_OPTION_DEFAULTS[CONF_ASSIST_WITHOUT_USER] == ASSIST_RESTRICTED
    assert YAML_SCHEMA({CONF_ASSIST_WITHOUT_USER: ASSIST_ADMIN_TOOLS})[CONF_ASSIST_WITHOUT_USER] == ASSIST_ADMIN_TOOLS
    with pytest.raises(INVALID):
        YAML_SCHEMA({CONF_ASSIST_WITHOUT_USER: "admin"})


def test_all_languages_explain_the_option_and_the_notice() -> None:
    files = sorted((BASE / "translations").glob("*.json"))
    assert len(files) == 15
    for path in [*files, BASE / "strings.json"]:
        found = json.loads(path.read_text(encoding="utf-8"))
        for top, step in (("config", "user"), ("options", "init")):
            chat = found[top]["step"][step]["sections"]["chat"]
            assert chat["data"][CONF_ASSIST_WITHOUT_USER].strip(), path.name
            assert chat["data_description"][CONF_ASSIST_WITHOUT_USER].strip(), path.name
        options = found["selector"][CONF_ASSIST_WITHOUT_USER]["options"]
        assert set(options) == {ASSIST_RESTRICTED, ASSIST_ADMIN_TOOLS}, path.name
        issue = found["issues"][ASSIST_WITHOUT_USER_ISSUE]
        assert issue["title"].strip(), path.name
        assert issue["fix_flow"]["step"]["confirm"]["description"].strip(), path.name
        assert issue["fix_flow"]["abort"]["not_set_up"].strip(), path.name
