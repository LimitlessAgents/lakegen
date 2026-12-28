"""``inspect_snapshots`` tool: list snapshots and their current-history fields.

Importing this module registers the tool as a side effect. ``_DESCRIPTION`` is
shown to the agent, so it is written as guidance for when/how to call the tool.
"""

from lakegen.tool.iceberg.model import InspectTableArguments
from lakegen.tool.registry import registry

_DESCRIPTION = (
    "Returns snapshots for a table (committed_at, snapshot_id, parent_id, "
    "operation, summary, manifest_list, made_current_at, is_current_ancestor). "
    "Use to understand how a table changed over time and which snapshots were "
    "current. Use offset/limit to page through older snapshots."
)


def inspect_snapshots(arguments: InspectTableArguments, catalog):
    return catalog.inspect_snapshots(
        arguments.table, offset=arguments.offset, limit=arguments.limit
    )


registry.register(
    name="inspect_snapshots",
    description=_DESCRIPTION,
    arguments_model=InspectTableArguments,
    handler=inspect_snapshots,
    requires_catalog=True,
)
