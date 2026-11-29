# Group tools

These tools manage Group helpers backed by Home Assistant config entries.
They support the `switch`, `light`, `binary_sensor` and `sensor` domains.
YAML groups remain managed in YAML. Loaded YAML-group memberships are read
when checking a prospective membership change for cycles.

| Tool | Arguments |
| --- | --- |
| `list_groups` | Optional entity `domain` filter |
| `get_group` | `group_id`, either a current entity ID or a config entry ID |
| `create_group` | `domain`, `name`, `members`, optional native `options` |
| `update_group` | `group_id`, `add_members`, `remove_members`. Supply at least one delta. |
| `delete_group` | `group_id` |

All tools use the existing arming and admin authorization checks. Writes
also use the normal propose/confirm flow, with an identical second call
including the returned `confirm_token`. Dry-run mode still suppresses the
write. Group operations do not export the config-entry storage file.

Members must exist, match the group domain, and leave a non-empty group.
The tools preserve the group entry and entity ID on update and refuse
circular references. Delete removes the group entry and retains the member
entities. If another group refers to that entity, remove that reference
first. Home Assistant allocates entity IDs on create and may add a suffix
when a name conflicts. Check the returned ID before referencing it.

A generic switch-group create proposal uses:

```json
{"domain":"switch","name":"Holiday Lighting","members":["switch.tree"]}
```

After confirmation, use the returned group ID to add a member in another
propose/confirm pair:

```json
{"group_id":"switch.holiday_lighting","add_members":["switch.window"]}
```

For a sensor group, pass a Core-supported aggregation in `options.type` where
needed, such as `mean` or `sum`. Normal CRUD does not require a Core restart.
The options flow reloads the group entry.

## Discovery and compatibility checks

The integration registers the five tools on the existing `dev_tools` LLM
API. Home Assistant's native MCP server serializes the tool definitions.
There is no separate implementation of the write operation in the MCP
transport. Test the exact Core release:

```sh
python -m pip install -r requirements-test-ha-2026.9.4.txt
python -m pytest tests/test_group_manager.py tests/test_group_mcp.py
```

The MCP test starts Core's real MCP server with an in-memory MCP client.
It checks `tools/list`, the write schemas, permission failures, and
propose/confirm round trips. It does not verify a hosted ChatGPT connection.
After an approved installation, check all five names and the write
`confirm_token` field through the authenticated MCP endpoint already used by
the client. Refresh or re-import the connection's tool inventory if it is
cached or explicitly allowlisted. Open a new ChatGPT session using the
connection and test `list_groups` first. A server-side `tools/list` result
does not update a separately managed client allowlist.

## Maintaining a pinned fork

Keep the source project's remote as `upstream` and use your fork as
`origin`. Base the maintenance branch on the tag matching the installed
Core version. Upstream releases that require a newer Core should be
reviewed and tested before adoption. Keep this feature in a separate
branch so it can be reviewed against the compatible baseline and ported
to a current upstream branch if submitted upstream.

For an approved manual installation, back up the installed
`custom_components/ha_dev_tools` directory and note its release. Remove
the upstream copy from HACS management before copying the reviewed fork's
component into the same folder. HACS removal can delete the old files,
so do this in a maintenance window and restore the reviewed folder before
restarting. Keep the existing Home Assistant integration config entry
and authentication as configured. Disable any automation that installs
HACS updates for this component. Use either a manually managed pinned
copy or a HACS-managed fork, with one source managing the destination
folder. An integration installation or upgrade needs a planned Core
restart. Ordinary group operations afterward use entry reloads.

For each update, fetch `upstream` in the development checkout, review the
diff and version requirements, test against the exact installed Core, and
install only a reviewed revision. To roll back, restore the backed-up
component folder and restart during an approved window. Native group
helpers are Core config entries, so reverting the MCP code alone keeps
groups that were previously created.
