"""``inspect_files`` tool: list manifest entries with file payloads.

Importing this module registers the tool as a side effect. ``_DESCRIPTION`` is
shown to the agent, so it is written as guidance for when/how to call the tool.
"""

from lakegen.tool.iceberg.model import TimeTravelInspectArguments
from lakegen.tool.registry import registry

_DESCRIPTION = (
    "Returns manifest entries for a table snapshot, including data and delete "
    "files, entry metadata (status, snapshot ID, sequence numbers), flat file "
    "fields, and readable column metrics. Deleted entries are hidden unless "
    "include_deleted=true. Use for file-level inspection, small-file analysis, "
    "or manifest debugging. Optionally pass snapshot_id for a historical view. "
    "Use offset/limit to page through results."
)


def inspect_files(arguments: TimeTravelInspectArguments, catalog):
    return catalog.inspect_files(
        arguments.table,
        snapshot_id=arguments.snapshot_id,
        include_deleted=arguments.include_deleted,
        offset=arguments.offset,
        limit=arguments.limit,
    )


registry.register(
    name="inspect_files",
    description=_DESCRIPTION,
    arguments_model=TimeTravelInspectArguments,
    handler=inspect_files,
    requires_catalog=True,
)
