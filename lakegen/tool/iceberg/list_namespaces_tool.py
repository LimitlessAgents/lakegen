"""``list_namespaces`` tool: list namespaces in the session catalog.

Importing this module registers the tool as a side effect. ``_DESCRIPTION`` is
shown to the agent, so it is written as guidance for when/how to call the tool.
"""

from lakegen.tool.iceberg.model import ListNamespacesArguments
from lakegen.tool.registry import registry

_DESCRIPTION = (
    "Returns namespace names in the session's active Iceberg catalog. "
    "Use to discover namespaces before listing tables. "
    "Use offset/limit to page through results."
)


def list_namespaces(arguments: ListNamespacesArguments, catalog):
    return catalog.list_namespaces(offset=arguments.offset, limit=arguments.limit)


registry.register(
    name="list_namespaces",
    description=_DESCRIPTION,
    arguments_model=ListNamespacesArguments,
    handler=list_namespaces,
    requires_catalog=True,
)
