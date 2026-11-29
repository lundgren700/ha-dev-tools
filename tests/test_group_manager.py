"""Exercise Group CRUD against Home Assistant's actual config/options flows."""

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.ha_dev_tools import group_manager
from custom_components.ha_dev_tools.derived_sensor_manager import FlowAbortedError


@pytest.mark.parametrize(
    ("domain", "state", "options"),
    [
        ("switch", "off", {"all": True}),
        ("light", "off", {}),
        ("binary_sensor", "off", {}),
        ("sensor", "1", {"type": "mean"}),
    ],
)
async def test_group_lifecycle(hass: HomeAssistant, domain, state, options):
    """Create, list, change one member at a time, and delete using native HA."""
    a, b = f"{domain}.a", f"{domain}.b"
    hass.states.async_set(a, state)
    hass.states.async_set(b, state)
    created = await group_manager.create_group(
        hass, domain, "Holiday Lights", [a], options
    )
    await hass.async_block_till_done()
    group = group_manager.get_group(hass, created["entry_id"])
    entity_id = group["entity_id"]
    assert entity_id == f"{domain}.holiday_lights"
    assert group_manager.list_groups(hass, domain) == [group]
    assert group_manager.get_group(hass, entity_id) == group
    registry_id = er.async_get(hass).async_get(entity_id).id
    assert hass.states.get(entity_id) is not None

    result = await group_manager.update_group(
        hass, entity_id, [b], [], group["revision"]
    )
    assert result["members"] == [a, b]
    await hass.async_block_till_done()
    result = await group_manager.update_group(
        hass, entity_id, [], [a], result["revision"]
    )
    await hass.async_block_till_done()
    assert result["members"] == [b]
    assert result["entry_id"] == created["entry_id"]
    assert result["entity_id"] == entity_id
    assert group["options"].items() <= result["options"].items()
    assert er.async_get(hass).async_get(entity_id).id == registry_id
    assert hass.states.get(entity_id) is not None

    await group_manager.delete_group(hass, entity_id, result["revision"])
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None
    assert hass.states.get(a) is not None
    assert hass.states.get(b) is not None


async def test_invalid_members_are_rejected_without_config_entry(hass: HomeAssistant):
    hass.states.async_set("switch.valid", "off")
    hass.states.async_set("light.valid", "off")
    for members in (
        [],
        ["switch.valid", "switch.valid"],
        ["light.valid"],
        ["switch.missing"],
    ):
        with pytest.raises(ValueError):
            await group_manager.create_group(hass, "switch", "Test", members, {})
    assert not hass.config_entries.async_entries("group")


async def test_rejects_direct_and_indirect_cycles(hass: HomeAssistant):
    hass.states.async_set("switch.leaf", "off")
    await group_manager.create_group(hass, "switch", "Group A", ["switch.leaf"], {})
    await hass.async_block_till_done()
    await group_manager.create_group(hass, "switch", "Group B", ["switch.group_a"], {})
    await hass.async_block_till_done()
    revision = group_manager.get_group(hass, "switch.group_a")["revision"]
    for member in ("switch.group_a", "switch.group_b"):
        with pytest.raises(ValueError, match="circular reference"):
            await group_manager.update_group(
                hass, "switch.group_a", [member], [], revision
            )
    with pytest.raises(ValueError, match="before deleting"):
        await group_manager.delete_group(hass, "switch.group_a", revision)
    assert group_manager.get_group(hass, "switch.group_a")["members"] == ["switch.leaf"]


@pytest.mark.parametrize(
    ("domain", "options", "message"),
    [
        ("switch", {"all": "false"}, "JSON boolean"),
        ("light", {"all": 1}, "JSON boolean"),
        ("sensor", {"all": True, "type": "mean"}, "all"),
        ("switch", {"type": "sum"}, "type"),
        ("sensor", {"type": "nonexistent"}, "type"),
        ("sensor", {"type": 1}, "must be a string"),
        ("binary_sensor", {"device_class": "door"}, "device_class"),
        ("sensor", {"ignore_non_numeric": False}, "ignore_non_numeric"),
    ],
)
async def test_rejects_invalid_options_and_aborts_flow(hass, domain, options, message):
    member = f"{domain}.source"
    hass.states.async_set(member, "1" if domain == "sensor" else "off")
    with pytest.raises((ValueError, FlowAbortedError), match=message):
        await group_manager.create_group(hass, domain, "Invalid", [member], options)
    assert not hass.config_entries.async_entries("group")
    assert not hass.config_entries.flow.async_progress_by_handler("group")


async def test_ui_group_retains_ids_and_options(hass):
    for member in ("sensor.a", "sensor.b"):
        hass.states.async_set(member, "1")
    config = hass.config_entries.flow
    menu = await config.async_init("group", context={"source": "user"})
    form = await config.async_configure(menu["flow_id"], {"next_step_id": "sensor"})
    created = await config.async_configure(
        form["flow_id"], {"name": "UI Sensor", "entities": ["sensor.a"], "type": "sum"}
    )
    entry = created["result"]
    await hass.async_block_till_done()
    flow = hass.config_entries.options
    options = await flow.async_init(entry.entry_id)
    await flow.async_configure(
        options["flow_id"],
        {"entities": ["sensor.a"], "type": "sum", "ignore_non_numeric": True},
    )
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    original = registry.async_get("sensor.ui_sensor")
    before = group_manager.get_group(hass, entry.entry_id)
    after = await group_manager.update_group(
        hass, before["entity_id"], ["sensor.b"], [], before["revision"]
    )
    await hass.async_block_till_done()
    assert after["entry_id"] == entry.entry_id
    assert after["entity_id"] == original.entity_id
    assert registry.async_get(original.entity_id).id == original.id
    assert after["options"]["type"] == "sum"
    assert after["options"]["ignore_non_numeric"] is True


async def test_concurrent_updates_with_same_revision_are_not_merged_silently(hass):
    for member in ("switch.a", "switch.b", "switch.c"):
        hass.states.async_set(member, "off")
    group = await group_manager.create_group(
        hass, "switch", "Concurrent", ["switch.a"], {}
    )
    results = await asyncio.gather(
        *(
            group_manager.update_group(
                hass, group["entry_id"], [member], [], group["revision"]
            )
            for member in ("switch.b", "switch.c")
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(result, ValueError) for result in results) == 1
    await hass.async_block_till_done()
    updated = group_manager.get_group(hass, group["entry_id"])
    assert len(updated["members"]) == 2
    with pytest.raises(ValueError, match="at least one member"):
        await group_manager.update_group(
            hass, group["entry_id"], [], updated["members"], updated["revision"]
        )
    assert group_manager.get_group(hass, group["entry_id"]) == updated


async def test_ui_change_while_opening_options_flow_is_not_overwritten(
    hass, monkeypatch
):
    for member in ("switch.a", "switch.b"):
        hass.states.async_set(member, "off")
    group = await group_manager.create_group(
        hass, "switch", "Concurrent", ["switch.a"], {}
    )
    entry = hass.config_entries.async_get_entry(group["entry_id"])
    flow = hass.config_entries.options
    original_init = flow.async_init

    async def edit_in_ui(entry_id):
        result = await original_init(entry_id)
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "all": True}
        )
        return result

    monkeypatch.setattr(flow, "async_init", edit_in_ui)
    with pytest.raises(ValueError, match="changed since review"):
        await group_manager.update_group(
            hass, entry.entry_id, ["switch.b"], [], group["revision"]
        )
    assert not flow.async_progress_by_handler(entry.entry_id)
    after = group_manager.get_group(hass, entry.entry_id)
    assert after["members"] == ["switch.a"]
    assert after["options"]["all"] is True


async def test_failed_reload_leaves_options_and_surfaces_entry_state(hass):
    for member in ("switch.a", "switch.b"):
        hass.states.async_set(member, "off")
    group = await group_manager.create_group(
        hass, "switch", "Reload Failure", ["switch.a"], {}
    )
    await hass.async_block_till_done()
    with patch("homeassistant.components.group.async_setup_entry", return_value=False):
        await group_manager.update_group(
            hass, group["entry_id"], ["switch.b"], [], group["revision"]
        )
        await hass.async_block_till_done()
    after = group_manager.get_group(hass, group["entry_id"])
    assert after["members"] == ["switch.a", "switch.b"]
    assert after["state"] == ConfigEntryState.SETUP_ERROR.value
