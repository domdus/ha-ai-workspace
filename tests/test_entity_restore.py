"""Change History rollback of entity registry settings (1.6.7).

A rollback never adds a registry entry for another integration; only AI Workspace's own entities
come back, under AI Workspace's own config entry.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.ai_workspace import activity_ha
from custom_components.ai_workspace.activity_ha import ActivityError
from custom_components.ai_workspace.const import DOMAIN


class _Registry:
    def __init__(self, rows: dict[str, tuple[str, str, str]] | None = None) -> None:
        # entity_id -> (domain, platform, unique_id)
        self.rows = dict(rows or {})
        self.created: list[tuple] = []
        self.updated: list[tuple[str, dict]] = []
        self.fail: Exception | None = None

    def async_get(self, entity_id):
        return SimpleNamespace(entity_id=entity_id) if entity_id in self.rows else None

    def async_get_entity_id(self, domain, platform, unique_id):
        for entity_id, key in self.rows.items():
            if key == (domain, platform, unique_id):
                return entity_id
        return None

    def async_get_or_create(self, domain, platform, unique_id, **kwargs):
        entity_id = f"{domain}.{kwargs.get('suggested_object_id') or unique_id}"
        self.rows[entity_id] = (domain, platform, unique_id)
        self.created.append((domain, platform, unique_id, kwargs))
        return SimpleNamespace(entity_id=entity_id)

    def async_update_entity(self, entity_id, **fields):
        if self.fail is not None:
            raise self.fail
        self.updated.append((entity_id, fields))


def _setup(monkeypatch, registry: _Registry, own_entry: bool = True):
    monkeypatch.setattr(activity_ha.er, "async_get", lambda hass: registry)
    entry = SimpleNamespace(entry_id="own")

    class _Entries:
        def async_entries(self, domain=None):
            return [entry] if own_entry and domain == DOMAIN else []

        def async_get_entry(self, entry_id):
            return entry if entry_id == "own" else None

    return SimpleNamespace(config_entries=_Entries()), entry


def _doc(entity_id: str, platform: str, unique_id: str = "u1") -> dict:
    return {
        "kind": "entity",
        "entity_id": entity_id,
        "domain": entity_id.split(".", 1)[0],
        "platform": platform,
        "unique_id": unique_id,
        "name": "Kitchen",
        "aliases": ["Cooking"],
        "labels": ["l1"],
    }


def test_other_integrations_entry_is_never_created(monkeypatch) -> None:
    registry = _Registry()
    hass, _entry = _setup(monkeypatch, registry)
    with pytest.raises(ActivityError):
        activity_ha._restore_entity(hass, _doc("light.kitchen", "hue"))
    assert registry.created == [] and registry.updated == []


def test_renamed_entity_of_another_integration_is_found_by_unique_id(monkeypatch) -> None:
    registry = _Registry({"light.kitchen_2": ("light", "hue", "u1")})
    hass, _entry = _setup(monkeypatch, registry)
    activity_ha._restore_entity(hass, _doc("light.kitchen", "hue"))
    assert registry.created == []
    entity_id, fields = registry.updated[0]
    assert entity_id == "light.kitchen_2"
    assert fields["new_entity_id"] == "light.kitchen" and fields["name"] == "Kitchen"


def test_existing_entity_is_updated_in_place(monkeypatch) -> None:
    registry = _Registry({"light.kitchen": ("light", "hue", "u1")})
    hass, _entry = _setup(monkeypatch, registry)
    activity_ha._restore_entity(hass, _doc("light.kitchen", "hue"))
    assert registry.created == []
    assert registry.updated[0][0] == "light.kitchen" and "new_entity_id" not in registry.updated[0][1]


def test_own_entity_comes_back_under_own_config_entry(monkeypatch) -> None:
    registry = _Registry()
    hass, entry = _setup(monkeypatch, registry)
    activity_ha._restore_entity(hass, _doc("sensor.ai_cost", DOMAIN))
    domain, platform, unique_id, kwargs = registry.created[0]
    assert (domain, platform, unique_id) == ("sensor", DOMAIN, "u1")
    assert kwargs["config_entry"] is entry
    assert registry.updated[0][0] == "sensor.ai_cost"


def test_own_entity_without_own_entry_is_not_created(monkeypatch) -> None:
    registry = _Registry()
    hass, _entry = _setup(monkeypatch, registry, own_entry=False)
    with pytest.raises(ActivityError):
        activity_ha._restore_entity(hass, _doc("sensor.ai_cost", DOMAIN))
    assert registry.created == []


def test_taken_entity_id_is_a_rollback_error(monkeypatch) -> None:
    registry = _Registry({"light.kitchen_2": ("light", "hue", "u1")})
    registry.fail = ValueError("Entity light.kitchen is already registered")
    hass, _entry = _setup(monkeypatch, registry)
    with pytest.raises(ActivityError):
        activity_ha._restore_entity(hass, _doc("light.kitchen", "hue"))
