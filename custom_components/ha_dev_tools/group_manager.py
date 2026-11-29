"""Manage Home Assistant Group config entries through their native flows."""

from __future__ import annotations

import asyncio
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
    }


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
    if set(options) - {"all", "device_class", "type", "ignore_non_numeric"}:
        raise ValueError("Only native aggregation options are accepted")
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


async def update_group(
    hass: HomeAssistant,
    group_id: str,
    add_members: list[str],
    remove_members: list[str],
) -> dict[str, Any]:
    """Apply a membership delta to the existing entry through its options flow."""
    if not (add_members or remove_members):
        raise ValueError("Supply add_members, remove_members, or both")
    if set(add_members) & set(remove_members):
        raise ValueError("The same entity cannot be added and removed")
    async with hass.data.setdefault(_WRITE_LOCK, asyncio.Lock()):
        entry = _entry(hass, group_id)
        current = _members(er.async_get(hass), entry)
        if missing := set(remove_members) - set(current):
            raise ValueError(f"Not group members: {sorted(missing)}")
        members = [member for member in current if member not in remove_members]
        members = list(dict.fromkeys([*members, *add_members]))
        _validate_members(hass, entry.options[_GROUP_TYPE], members, entry=entry)
        if members != current:
            flow = hass.config_entries.options
            await _drive_flow(
                init_result=await flow.async_init(entry.entry_id),
                configure=flow.async_configure,
                abort=flow.async_abort,
                steps={},
                options={CONF_ENTITIES: members},
            )
        return get_group(hass, entry.entry_id)


async def delete_group(hass: HomeAssistant, group_id: str) -> dict[str, Any]:
    """Remove a supported config entry, preserving all of its members."""
    async with hass.data.setdefault(_WRITE_LOCK, asyncio.Lock()):
        entry = _entry(hass, group_id)
        targets = set(_entities(er.async_get(hass), entry))
        for parent, members in _graph(hass, er.async_get(hass)).items():
            if parent not in targets and targets.intersection(members):
                raise ValueError(
                    f"Remove this group from '{parent}' before deleting it"
                )
        result = await hass.config_entries.async_remove(entry.entry_id)
        return {"deleted": True, "entry_id": entry.entry_id, **result}
