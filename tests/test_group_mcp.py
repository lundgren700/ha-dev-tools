"""Exercise group tool discovery and gating through the native MCP server."""

import inspect
import json
import time
from datetime import timedelta

from homeassistant.components.mcp_server.server import create_server
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from mcp.shared.memory import create_connected_server_and_client_session
from pytest_homeassistant_custom_component.common import MockUser

from custom_components.ha_dev_tools import access_control, group_manager
from custom_components.ha_dev_tools.const import OPT_DRY_RUN
from custom_components.ha_dev_tools.llm_api import API_ID


def _context(user_id):
    fields = {
        "platform": "mcp_server",
        "context": Context(user_id=user_id),
        "user_prompt": None,
        "language": "en",
        "assistant": "test",
        "device_id": None,
    }
    return llm.LLMContext(
        **{
            key: value
            for key, value in fields.items()
            if key in inspect.signature(llm.LLMContext).parameters
        }
    )


async def test_group_tools_through_mcp(
    hass: HomeAssistant, setup_integration_with_entry, tmp_path, monkeypatch
):
    """The MCP client sees the schemas and cannot write in propose phase."""
    arm = tmp_path / "armed"
    monkeypatch.setattr(access_control, "_arm_file_path", lambda _hass: arm)
    admin = MockUser(is_owner=True).add_to_hass(hass)
    server = await create_server(hass, API_ID, _context(admin.id))
    hass.states.async_set("switch.tree", "off")
    hass.states.async_set("switch.window", "off")

    async with create_connected_server_and_client_session(
        server, read_timeout_seconds=timedelta(seconds=8)
    ) as client:
        tools = {
            item.name: item.inputSchema for item in (await client.list_tools()).tools
        }
        assert {
            "list_groups",
            "get_group",
            "create_group",
            "update_group",
            "delete_group",
        } <= tools.keys()
        for name in ("create_group", "update_group", "delete_group"):
            assert "confirm_token" in tools[name]["properties"]
        assert (await client.call_tool("list_groups")).isError

        arm.write_text(str(time.time()))
        non_admin = MockUser(is_owner=False).add_to_hass(hass)
        restricted = await create_server(hass, API_ID, _context(non_admin.id))
        async with create_connected_server_and_client_session(restricted) as other:
            assert (await other.call_tool("list_groups")).isError

        args = {
            "domain": "switch",
            "name": "Holiday Lighting",
            "members": ["switch.tree"],
        }
        proposed = await client.call_tool("create_group", args)
        assert not proposed.isError
        proposal = json.loads(proposed.content[0].text)
        assert proposal["confirmation_required"]
        assert not group_manager.list_groups(hass)
        bad = await client.call_tool(
            "create_group",
            {**args, "name": "Different", "confirm_token": proposal["confirm_token"]},
        )
        assert json.loads(bad.content[0].text)["confirmation_required"]
        assert not group_manager.list_groups(hass)

        proposed = await client.call_tool("create_group", args)
        token = json.loads(proposed.content[0].text)["confirm_token"]
        result = await client.call_tool(
            "create_group", {**args, "confirm_token": token}
        )
        assert not result.isError
        created = json.loads(result.content[0].text)
        await hass.async_block_till_done()
        current = group_manager.get_group(hass, created["entry_id"])
        assert current["entity_id"] == "switch.holiday_lighting"
        assert current["members"] == ["switch.tree"]

        async def result(name, arguments):
            response = await client.call_tool(name, arguments)
            assert not response.isError
            return json.loads(response.content[0].text)

        assert (await result("list_groups", {"domain": "switch"}))["items"] == [current]
        assert await result("get_group", {"group_id": current["entity_id"]}) == current
        invalid = await result(
            "update_group",
            {
                "group_id": current["entity_id"],
                "remove_members": ["switch.tree"],
                "expected_revision": current["revision"],
            },
        )
        assert "at least one member" in invalid["error"]
        assert "confirm_token" not in invalid
        # A real UI options flow edits the group after both proposals.
        stale_update = {
            "group_id": current["entity_id"],
            "add_members": ["switch.window"],
            "expected_revision": current["revision"],
        }
        stale_delete = {
            "group_id": current["entry_id"],
            "expected_revision": current["revision"],
        }
        update_proposal = await result("update_group", stale_update)
        delete_proposal = await result("delete_group", stale_delete)
        assert update_proposal["would_change"]["members_after"] == [
            "switch.tree",
            "switch.window",
        ]
        assert delete_proposal["would_change"]["before"] == current
        flow = hass.config_entries.options
        form = await flow.async_init(current["entry_id"])
        await flow.async_configure(
            form["flow_id"], {"entities": ["switch.tree"], "all": True}
        )
        await hass.async_block_till_done()
        for tool, request, proposal in (
            ("update_group", stale_update, update_proposal),
            ("delete_group", stale_delete, delete_proposal),
        ):
            rejected = await result(
                tool, {**request, "confirm_token": proposal["confirm_token"]}
            )
            assert "changed since review" in rejected["error"]
        current = await result("get_group", {"group_id": current["entity_id"]})
        assert current["members"] == ["switch.tree"]
        assert current["options"]["all"] is True

        hass.config_entries.async_update_entry(
            setup_integration_with_entry, options={OPT_DRY_RUN: True}
        )
        dry = {**stale_delete, "expected_revision": current["revision"]}
        dry_token = (await result("delete_group", dry))["confirm_token"]
        preview_only = await result("delete_group", {**dry, "confirm_token": dry_token})
        assert preview_only["dry_run"] is True
        assert group_manager.get_group(hass, current["entity_id"]) == current
        assert (await result("delete_group", {**dry, "confirm_token": dry_token}))[
            "confirmation_required"
        ]
        hass.config_entries.async_update_entry(
            setup_integration_with_entry, options={OPT_DRY_RUN: False}
        )
        update = {
            "group_id": current["entity_id"],
            "add_members": ["switch.window"],
            "expected_revision": current["revision"],
        }
        token = (await result("update_group", update))["confirm_token"]
        assert group_manager.get_group(hass, current["entity_id"]) == current
        changed = await result("update_group", {**update, "confirm_token": token})
        assert changed["members"] == ["switch.tree", "switch.window"]
        assert changed["entity_id"] == current["entity_id"]
        await hass.async_block_till_done()

        delete = {
            "group_id": current["entry_id"],
            "expected_revision": changed["revision"],
        }
        token = (await result("delete_group", delete))["confirm_token"]
        assert (
            group_manager.get_group(hass, current["entry_id"])["members"]
            == changed["members"]
        )
        assert (await result("delete_group", {**delete, "confirm_token": token}))[
            "deleted"
        ]
        assert not group_manager.list_groups(hass)
        assert hass.states.get("switch.tree") is not None


async def test_mcp_input_schemas(hass: HomeAssistant, setup_integration_with_entry):
    """All tool schemas advertised by the native server are Draft 2020-12 schemas."""
    admin = MockUser(is_owner=True).add_to_hass(hass)
    server = await create_server(hass, [API_ID], _context(admin.id))
    async with create_connected_server_and_client_session(
        server, read_timeout_seconds=timedelta(seconds=8)
    ) as client:
        result = await client.list_tools()

    assert result.nextCursor is None
    assert len(result.tools) == 65
    schemas = {tool.name: tool.inputSchema for tool in result.tools}
    assert len(schemas) == 65
    errors = []
    for name, schema in schemas.items():
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as error:
            errors.append(f"{name} {error.json_path}: {error.message}")
    assert not errors, "\n".join(errors)

    properties = schemas["redistribute_statistics"]["properties"]
    for bound in (
        properties["detect"]["properties"]["min_catchup"],
        properties["max_per_hour"],
    ):
        assert bound["exclusiveMinimum"] == 0
        assert "minimum" not in bound
        validator = Draft202012Validator(bound)
        assert validator.is_valid(0.01)
        assert not validator.is_valid(0)
        assert not validator.is_valid(-0.01)
