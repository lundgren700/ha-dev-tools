"""Manage Home Assistant Group config entries through their native flows."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

from homeassistant.config_entries import SOURCE_USER, ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID, CONF_ENTITIES, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.hass_dict import HassKey

from .derived_sensor_manager import _drive_flow

GROUP_TYPES = ("binary_sensor", "light", "sensor", "switch")
_GROUP = "group"
_GROUP_TYPE = "group_type"
_WRITE_LOCK: HassKey[asyncio.Lock] = HassKey("ha_dev_tools.group_write_lock")


def _members(registry: er.EntityRegistry, entry: ConfigEntry) -> list[str]:
    return [
        er.async_resolve_entity_id(registry, member) or member
        for member in entry.options.get(CONF_ENTITIES, ())
    ]


def _entities(registry: er.EntityRegistry, entry: ConfigEntry) -> list[str]:
    return [
        entity.entity_id
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
        if entity.platform == _GROUP and entity.domain == entry.options.get(_GROUP_TYPE)
    ]


def _entry(hass: HomeAssistant, group_id: str) -> ConfigEntry:
    entry = hass.config_entries.async_get_entry(group_id)
    if entry is None:
        entity = er.async_get(hass).async_get(group_id)
        if entity and entity.platform == _GROUP and entity.config_entry_id:
            entry = hass.config_entries.async_get_entry(entity.config_entry_id)
    if (
        entry is None
        or entry.domain != _GROUP
        or entry.options.get(_GROUP_TYPE) not in GROUP_TYPES
    ):
        raise ValueError(f"No supported config-entry group found for '{group_id}'")
    return entry


def _describe(registry: er.EntityRegistry, entry: ConfigEntry) -> dict[str, Any]:
    entities = _entities(registry, entry)
    return {
        "entry_id": entry.entry_id,
        "entity_id": entities[0] if len(entities) == 1 else None,
        "domain": entry.options[_GROUP_TYPE],
        "name": entry.title,
        "members": _members(registry, entry),
        "options": {
            key: value
            for key, value in entry.options.items()
            if key not in (CONF_ENTITIES, _GROUP_TYPE, CONF_NAME)
        },
        "state": entry.state.value,
        "revision": _revision(registry, entry),
    }


def _revision(registry: er.EntityRegistry, entry: ConfigEntry) -> str:
    snapshot = {
        "entry_id": entry.entry_id,
        "modified_at": entry.modified_at.isoformat(),
        "name": entry.title,
        "options": dict(entry.options),
        "members": _members(registry, entry),
        "entities": _entities(registry, entry),
    }
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


def _checked_entry(
    hass: HomeAssistant, group_id: str, expected_revision: str
) -> ConfigEntry:
    entry = _entry(hass, group_id)
    if _revision(er.async_get(hass), entry) != expected_revision:
        raise ValueError(
            "Group changed since review. Read it again and request a new confirmation."
        )
    return entry


def list_groups(hass: HomeAssistant, domain: str | None = None) -> list[dict[str, Any]]:
    """List supported config-entry groups, optionally filtered by entity domain."""
    registry = er.async_get(hass)
    return [
        _describe(registry, entry)
        for entry in hass.config_entries.async_entries(_GROUP)
        if entry.options.get(_GROUP_TYPE) in GROUP_TYPES
        and (domain is None or entry.options[_GROUP_TYPE] == domain)
    ]


def get_group(hass: HomeAssistant, group_id: str) -> dict[str, Any]:
    """Get a group by its config entry ID or current entity ID."""
    return _describe(er.async_get(hass), _entry(hass, group_id))


def _graph(hass: HomeAssistant, registry: er.EntityRegistry) -> dict[str, list[str]]:
    # Loaded YAML groups have no config entry, but announce their members.
    groups = {
        state.entity_id: [
            er.async_resolve_entity_id(registry, member) or member
            for member in members
            if isinstance(member, str)
        ]
        for state in hass.states.async_all()
        if isinstance((members := state.attributes.get(ATTR_ENTITY_ID)), (tuple, list))
    }
    # The config entry is authoritative even while a group is unavailable.
    for entry in hass.config_entries.async_entries(_GROUP):
        for entity in _entities(registry, entry):
            groups[entity] = _members(registry, entry)
    return groups


def _validate_members(
    hass: HomeAssistant,
    domain: str,
    members: list[str],
    *,
    entry: ConfigEntry | None = None,
) -> None:
    registry = er.async_get(hass)
    if not members or len(set(members)) != len(members):
        raise ValueError("A group requires at least one member and no duplicates")
    for member in members:
        if member.partition(".")[0] != domain:
            raise ValueError(f"'{member}' must belong to the {domain} domain")
        if registry.async_get(member) is None and hass.states.get(member) is None:
            raise ValueError(f"Unknown entity '{member}'")
    targets = set(_entities(registry, entry)) if entry is not None else set()
    if not targets:
        return
    graph = _graph(hass, registry)
    seen: set[str] = set()
    pending = list(members)
    while pending:
        candidate = pending.pop()
        if candidate in targets:
            raise ValueError(
                f"Group membership would create a circular reference to '{candidate}'"
            )
        if candidate not in seen:
            seen.add(candidate)
            pending.extend(graph.get(candidate, ()))


async def create_group(
    hass: HomeAssistant,
    domain: str,
    name: str,
    members: list[str],
    options: dict[str, Any],
) -> dict[str, Any]:
    """Create a group through Home Assistant's Group config flow."""
    if domain not in GROUP_TYPES:
        raise ValueError(f"Unsupported group domain '{domain}'")
    if not name.strip():
        raise ValueError("A group name is required")
    if unsupported := sorted(set(options) - {"all", "type"}):
        raise ValueError(
            f"Unsupported group creation options: {unsupported}. "
            "Use all for switch/light/binary_sensor or type for sensor."
        )
    if "all" in options and not isinstance(options["all"], bool):
        raise ValueError("Group option 'all' must be a JSON boolean")
    if "type" in options and not isinstance(options["type"], str):
        raise ValueError("Group option 'type' must be a string")
    async with hass.data.setdefault(_WRITE_LOCK, asyncio.Lock()):
        _validate_members(hass, domain, members)
        flow = hass.config_entries.flow
        result = await _drive_flow(
            init_result=await flow.async_init(_GROUP, context={"source": SOURCE_USER}),
            configure=flow.async_configure,
            abort=flow.async_abort,
            steps={
                "user": {"next_step_id": domain},
                domain: {**options, CONF_NAME: name, CONF_ENTITIES: members},
            },
        )
        return get_group(hass, result["result"].entry_id)


def _membership_delta(
    current: list[str], add_members: list[str], remove_members: list[str]
) -> list[str]:
    if not (add_members or remove_members):
        raise ValueError("Supply add_members, remove_members, or both")
    if set(add_members) & set(remove_members):
        raise ValueError("The same entity cannot be added and removed")
    if missing := set(remove_members) - set(current):
        raise ValueError(f"Not group members: {sorted(missing)}")
    return list(
        dict.fromkeys(
            [
                *(member for member in current if member not in remove_members),
                *add_members,
            ]
        )
    )


def preview_update(
    hass: HomeAssistant,
    group_id: str,
    add_members: list[str],
    remove_members: list[str],
    expected_revision: str,
) -> dict[str, Any]:
    """Return the proposed change without opening a config flow."""
    entry = _checked_entry(hass, group_id, expected_revision)
    before = _describe(er.async_get(hass), entry)
    members = _membership_delta(before["members"], add_members, remove_members)
    _validate_members(hass, entry.options[_GROUP_TYPE], members, entry=entry)
    return {"before": before, "members_after": members}


def _check_delete(hass: HomeAssistant, entry: ConfigEntry) -> None:
    registry = er.async_get(hass)
    targets = set(_entities(registry, entry))
    for parent, members in _graph(hass, registry).items():
        if parent not in targets and targets.intersection(members):
            raise ValueError(f"Remove this group from '{parent}' before deleting it")


def preview_delete(
    hass: HomeAssistant, group_id: str, expected_revision: str
) -> dict[str, Any]:
    """Return the exact group to be deleted and check known dependencies."""
    entry = _checked_entry(hass, group_id, expected_revision)
    _check_delete(hass, entry)
    return {"before": _describe(er.async_get(hass), entry)}


async def update_group(
    hass: HomeAssistant,
    group_id: str,
    add_members: list[str],
    remove_members: list[str],
    expected_revision: str,
) -> dict[str, Any]:
    """Apply a membership delta to the reviewed entry through its options flow."""
    async with hass.data.setdefault(_WRITE_LOCK, asyncio.Lock()):
        change = preview_update(
            hass, group_id, add_members, remove_members, expected_revision
        )
        before, members = change["before"], change["members_after"]
        if members != before["members"]:
            flow = hass.config_entries.options

            async def configure(flow_id: str, user_input: dict[str, Any]):
                # Core can yield while opening the flow. Check again before
                # submitting options to avoid overwriting a concurrent UI edit.
                entry = _checked_entry(hass, group_id, expected_revision)
                _validate_members(
                    hass, entry.options[_GROUP_TYPE], members, entry=entry
                )
                return await flow.async_configure(flow_id, user_input)

            await _drive_flow(
                init_result=await flow.async_init(before["entry_id"]),
                configure=configure,
                abort=flow.async_abort,
                steps={},
                options={CONF_ENTITIES: members},
            )
        return get_group(hass, before["entry_id"])


async def delete_group(
    hass: HomeAssistant, group_id: str, expected_revision: str
) -> dict[str, Any]:
    """Remove the reviewed config entry and leave its members intact."""
    async with hass.data.setdefault(_WRITE_LOCK, asyncio.Lock()):
        entry = _checked_entry(hass, group_id, expected_revision)
        _check_delete(hass, entry)
        if entry.setup_lock.locked():
            raise ValueError("The group is busy. Retry after setup or reload finishes.")
        result = await hass.config_entries.async_remove(entry.entry_id)
        return {"deleted": True, "entry_id": entry.entry_id, **result}
