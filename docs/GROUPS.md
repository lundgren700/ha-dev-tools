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
| `update_group` | `group_id`, `expected_revision`, `add_members`, `remove_members`. Supply at least one delta. |
| `delete_group` | `group_id`, `expected_revision` |

All tools use the existing arming and admin authorization checks. Writes
also use the normal propose/confirm flow, with an identical second call
including the returned `confirm_token`. Dry-run mode still suppresses the
write. Group operations do not export the config-entry storage file.

Members must exist, match the group domain, and leave a non-empty group.
The tools preserve the group entry and entity ID on update and refuse
circular references. Delete removes the group entry and retains the member
entities. If another group refers to that entity, remove that reference
first. This check covers native config-entry groups and loaded group
memberships, not references in automations, dashboards or unloaded YAML.
Home Assistant allocates entity IDs on create and may add a suffix
when a name conflicts. Check the returned ID before referencing it.

A generic switch-group create proposal uses:

```json
{"domain":"switch","name":"Holiday Lighting","members":["switch.tree"]}
```

After confirmation, use the returned group ID and revision to add a member in another
propose/confirm pair:

```json
{"group_id":"switch.holiday_lighting","expected_revision":"<revision from get_group>","add_members":["switch.window"]}
```

In Core 2026.9.4, creation accepts `options.all` as a JSON boolean for
switch, light and binary sensor groups. Sensor creation requires
`options.type`, for example `mean` or `sum`. Core validates the
aggregation. `device_class` is not a native config-flow field for these
groups. Sensor `ignore_non_numeric` is a native **options**-flow field.
Set it in Home Assistant's UI. Membership updates preserve it.

Get the current `revision` from `get_group` or `list_groups` before
proposing an update or delete. The preview shows the group's current
configuration and the proposed membership, where applicable. If a UI
edit or another MCP write changes the group, confirmation fails. Read
the group again, review the new preview, and request a new token.
The lock serializes MCP group writes and the revision and cycle checks
run again before submitting a native options flow. Core has no atomic
compare-and-swap across separate clients. Avoid editing or deleting the
same group in the UI while a confirmed operation is in progress.

The native options flow saves the membership and schedules a group-only
reload. A saved response does not guarantee that the reload succeeded.
Check the group's subsequent `state` and Home Assistant logs after a
reload error. Delete returns Core's `require_restart` flag if unloading
fails. No group tool restarts Core.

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
`custom_components/ha_dev_tools` directory and note its release. Also take a Home Assistant backup that includes
config entries. Keep authentication secrets out of Git and PR text.
Remove
the upstream copy from HACS management before copying the reviewed fork's
component into the same folder. HACS removal can delete the old files,
so do this in a maintenance window and restore the reviewed folder before
restarting. Keep the existing Home Assistant integration config entry
and authentication as configured. Do not remove the Dev Tools or native
MCP Server config entry, revoke the client token, or change the MCP URL.
Disable any automation that installs HACS updates for this component.
After restart, verify that HACS no longer manages the upstream copy before
re-enabling unrelated update automations. Use either a manually managed pinned
copy or a HACS-managed fork, with one source managing the destination
folder. An integration installation or upgrade needs a planned Core
restart. Ordinary group operations afterward use entry reloads.

For each update, fetch `upstream` in the development checkout, review the
diff and version requirements, test against the exact installed Core, and
install only a reviewed revision. To roll back, restore the backed-up
component folder and restart during an approved window. Confirm the
original MCP connection works with the same credentials, and refresh the
client tool inventory if it still lists group tools. Native group
helpers are Core config entries, so reverting the MCP code alone keeps
groups that were previously created.
