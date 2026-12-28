"""``get_table_metadata`` tool: return current metadata for a table.

Importing this module registers the tool as a side effect. ``_DESCRIPTION`` is
shown to the agent, so it is written as guidance for when/how to call the tool.
"""

from lakegen.tool.iceberg.model import GetTableMetadataArguments
from lakegen.tool.registry import registry

_DESCRIPTION = (
    "Returns current metadata for a table: name, storage location, format "
    "version, current snapshot/schema/spec IDs, current schema, active "
    "partition spec, and table properties. "
    "Set raw=true only when you need the full Iceberg metadata document, "
    "including historical snapshots, schemas, specs, logs, refs, and statistics. "
    "Use after listing tables when you need to understand a table's structure."
)


def get_table_metadata(arguments: GetTableMetadataArguments, catalog):
    if arguments.raw:
        return catalog.get_raw_table_metadata(arguments.table)
    return catalog.get_table_metadata(arguments.table)


registry.register(
    name="get_table_metadata",
    description=_DESCRIPTION,
    arguments_model=GetTableMetadataArguments,
    handler=get_table_metadata,
    requires_catalog=True,
)
