"""Shared argument models for Iceberg tools.

Place models here when they are reused by more than one tool module.
Tool-specific models stay in their ``*_tool.py`` file.

``name`` (catalog) is injected by ``ToolRuntime`` from the session and is
hidden from the agent-facing JSON schema.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _IcebergToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @classmethod
    def model_json_schema(cls, *args: Any, **kwargs: Any) -> dict[str, Any]:
        schema = super().model_json_schema(*args, **kwargs)
        props = schema.get("properties")
        if props is not None:
            props.pop("name", None)
        required = schema.get("required")
        if required and "name" in required:
            schema["required"] = [field for field in required if field != "name"]
        return schema


class CatalogConnectionArguments(_IcebergToolArguments):
    name: str = Field(description="Injected from the session's active catalog.")


class CatalogTableArguments(CatalogConnectionArguments):
    table: str = Field(
        description="Fully qualified table name (e.g. 'sales.orders').",
    )


class CatalogNamespaceArguments(CatalogConnectionArguments):
    namespace: str = Field(description="Namespace to list tables from.")


class ListNamespacesArguments(CatalogConnectionArguments):
    offset: int = Field(default=0, ge=0, description="Number of namespaces to skip.")
    limit: int = Field(
        default=100, ge=1, le=500, description="Maximum namespaces to return."
    )


class ListTablesArguments(CatalogNamespaceArguments):
    offset: int = Field(default=0, ge=0, description="Number of tables to skip.")
    limit: int = Field(
        default=100, ge=1, le=500, description="Maximum tables to return."
    )


class GetTableMetadataArguments(CatalogTableArguments):
    raw: bool = Field(
        default=False,
        description=(
            "Return the full Iceberg metadata document, including historical "
            "snapshots, schemas, partition specs, snapshot log, metadata log, "
            "refs, statistics, and sort orders."
        ),
    )


class InspectTableArguments(CatalogTableArguments):
    offset: int = Field(default=0, ge=0, description="Number of rows to skip.")
    limit: int = Field(
        default=100, ge=1, le=500, description="Maximum rows to return."
    )


class TimeTravelInspectArguments(InspectTableArguments):
    snapshot_id: int | None = Field(
        default=None,
        description=("Optional snapshot ID to inspect table state at a point in time."),
    )
    include_deleted: bool = Field(
        default=False,
        description=(
            "Include manifest entries with deleted status. Useful for debugging "
            "manifest contents and time travel."
        ),
    )


class ColumnLineageArguments(CatalogTableArguments):
    column: str = Field(
        description="Column name to trace. Use a dotted path for nested fields.",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description=(
            "Number of schema-change transitions to skip, newest first. Pass "
            "the previous result's next_offset to continue older history."
        ),
    )
    limit: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Maximum schema-change transitions to examine.",
    )
