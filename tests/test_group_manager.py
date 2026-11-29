"""Exercise Group CRUD against Home Assistant's actual config/options flows."""

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.ha_dev_tools import group_manager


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

    result = await group_manager.update_group(hass, entity_id, [b], [])
    assert result["members"] == [a, b]
    await hass.async_block_till_done()
    result = await group_manager.update_group(hass, entity_id, [], [a])
    await hass.async_block_till_done()
    assert result["members"] == [b]
    assert result["entry_id"] == created["entry_id"]
    assert result["entity_id"] == entity_id
    assert group["options"].items() <= result["options"].items()
    assert er.async_get(hass).async_get(entity_id).id == registry_id
    assert hass.states.get(entity_id) is not None

    await group_manager.delete_group(hass, entity_id)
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
    for member in ("switch.group_a", "switch.group_b"):
        with pytest.raises(ValueError, match="circular reference"):
            await group_manager.update_group(hass, "switch.group_a", [member], [])
    with pytest.raises(ValueError, match="before deleting"):
        await group_manager.delete_group(hass, "switch.group_a")
    assert group_manager.get_group(hass, "switch.group_a")["members"] == ["switch.leaf"]
