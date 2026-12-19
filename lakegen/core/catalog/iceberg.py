from typing import Any, Self

from lakegen.core.catalog.base import BaseCatalog
from lakegen.core.catalog.model import ResolvedCatalogSpec
from lakegen.core.catalog.serialize import (
    _json_safe,
    arrow_table_to_rows,
    limit_inspect_rows,
)
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode

_AWS_STORAGE_ALIASES = {
    "client.access-key-id": "s3.access-key-id",
    "client.secret-access-key": "s3.secret-access-key",
    "client.session-token": "s3.session-token",
    "client.region": "s3.region",
}


class IcebergCatalog(BaseCatalog):
    """Iceberg catalog backed by PyIceberg."""

    def __init__(self, spec: ResolvedCatalogSpec):
        self.spec = spec
        self.catalog = None

    def _load_table(self, table_name: str):
        """Load a table and let explicit catalog settings override vended IO config."""
        table = self.catalog.load_table(table_name)
        self._apply_file_io_overrides(table)
        return table

    def _apply_file_io_overrides(self, table) -> None:
        """Apply user-provided catalog properties over REST-vended table config.

        REST catalogs may return a table-level ``s3.endpoint``/credential set
        that overrides the connection configured by the user. Explicit values
        from the catalog spec should win; omitted fields keep the vended values.
        """
        if getattr(self.spec, "catalog_type", None) != "rest":
            return
        _, props = self.spec.iceberg_kwargs()
        if not props:
            return

        overrides = dict(props)
        for key, alias in _AWS_STORAGE_ALIASES.items():
            if key in overrides:
                overrides[alias] = overrides[key]
            elif alias in overrides:
                overrides[key] = overrides[alias]

        io_properties = dict(getattr(table.io, "properties", {}) or {})
        # Explicit static credentials replace any vended session token.
        if (
            "client.access-key-id" in overrides
            or "client.secret-access-key" in overrides
        ):
            for key in ("client.session-token", "s3.session-token"):
                if key not in overrides:
                    io_properties.pop(key, None)
        io_properties.update(overrides)

        from pyiceberg.io import load_file_io

        location = getattr(table, "metadata_location", None)
        table.io = load_file_io(
            io_properties,
            location if isinstance(location, str) else None,
        )

    @property
    def name(self) -> str:
        return self.spec.name

    def connect(self) -> Self:
        # Imported lazily so importing this module doesn't pull in PyIceberg
        # (and its heavy transitive deps) until a connection is actually opened.
        from pyiceberg.catalog import load_catalog

        try:
            name, properties = self.spec.iceberg_kwargs()
            self.catalog = load_catalog(name, **properties)
            return self
        except Exception as e:
            raise BaseError(
                ErrorCode.CONNECTION_FAILED,
                "Failed to connect to the catalog.",
            ) from e

    def test_connection(self) -> None:
        try:
            self.catalog.list_namespaces()
        except Exception as e:
            raise BaseError(
                ErrorCode.CONNECTION_FAILED,
                "Failed to verify the catalog connection.",
            ) from e

    def list_namespaces(self) -> list[str]:
        """Return namespace names as dotted strings (e.g. ``"sales.q1"``)."""
        try:
            return [".".join(ns) for ns in self.catalog.list_namespaces()]
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to list namespaces.",
            ) from e

    def list_tables(self, namespace: str) -> list[str]:
        """Return table names in a namespace as dotted strings."""
        try:
            return [".".join(t) for t in self.catalog.list_tables(namespace=namespace)]
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to list tables.",
            ) from e

    def get_table_metadata(self, table_name: str) -> dict[str, Any]:
        """Return table metadata as a plain dict safe for JSON serialization."""
        try:
            table = self._load_table(table_name)
            result: dict[str, Any] = {}

            # If table.metadata is available (PyIceberg TableMetadata or dict),
            # include the full metadata file contents.
            metadata_obj = getattr(table, "metadata", None)
            meta_dict = None
            if metadata_obj is not None:
                if hasattr(metadata_obj, "model_dump") and callable(
                    metadata_obj.model_dump
                ):
                    try:
                        dumped = metadata_obj.model_dump(mode="json")
                        if isinstance(dumped, dict):
                            meta_dict = dumped
                    except Exception:  # noqa: BLE001, S110
                        pass
                elif hasattr(metadata_obj, "dict") and callable(metadata_obj.dict):
                    try:
                        dumped = metadata_obj.dict()
                        if isinstance(dumped, dict):
                            meta_dict = dumped
                    except Exception:  # noqa: BLE001, S110
                        pass
                elif isinstance(metadata_obj, dict):
                    meta_dict = metadata_obj

            if meta_dict:
                safe_meta = _json_safe(meta_dict)
                result.update(safe_meta)
                # Ensure snake_case aliases are also present for any kebab-case keys
                for k, v in list(meta_dict.items()):
                    if "-" in k:
                        result.setdefault(k.replace("-", "_"), _json_safe(v))
                result["metadata"] = safe_meta

            # Metadata location if available on table
            metadata_location = getattr(table, "metadata_location", None)
            if metadata_location is not None and isinstance(metadata_location, str):
                result["metadata_location"] = metadata_location

            # Properties if available directly on table
            table_properties = getattr(table, "properties", None)
            if table_properties is not None and isinstance(table_properties, dict):
                result["properties"] = _json_safe(table_properties)

            # Standard fields guaranteed for backward compatibility
            result["name"] = str(table.name())
            result["location"] = table.location()
            result["schema"] = {
                field.name: str(field.field_type) for field in table.schema().fields
            }

            return result
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to fetch table metadata.",
            ) from e

    def inspect_snapshots(self, table_name: str) -> list[dict[str, Any]]:
        """Return snapshot history as JSON-native rows."""
        try:
            table = self._load_table(table_name)
            return arrow_table_to_rows(table.inspect.snapshots())
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to inspect snapshots.",
            ) from e

    def inspect_partitions(
        self,
        table_name: str,
        *,
        snapshot_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return raw PyIceberg partition rows for a table snapshot."""
        try:
            table = self._load_table(table_name)
            return arrow_table_to_rows(
                table.inspect.partitions(snapshot_id=snapshot_id)
            )
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to inspect partitions.",
            ) from e

    def read_metadata_file(
        self,
        table_name: str,
        metadata_file: str,
    ) -> dict[str, Any]:
        """Return one Iceberg metadata file as a JSON-native dict."""
        try:
            from pyiceberg.serializers import FromInputFile

            table = self._load_table(table_name)
            metadata = FromInputFile.table_metadata(table.io.new_input(metadata_file))
            return _json_safe(metadata.model_dump(mode="json"))
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to read metadata file.",
            ) from e

    def inspect_history(
        self,
        table_name: str,
        *,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Return snapshot ancestry history as JSON-native rows."""
        return self._inspect_table(
            table_name,
            "history",
            limit=limit,
            error_message="Failed to inspect history.",
        )

    def inspect_refs(
        self,
        table_name: str,
        *,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Return branch and tag references as JSON-native rows."""
        return self._inspect_table(
            table_name,
            "refs",
            limit=limit,
            error_message="Failed to inspect refs.",
        )

    def inspect_files(
        self,
        table_name: str,
        *,
        snapshot_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return all raw PyIceberg data file rows for a table snapshot."""
        try:
            table = self._load_table(table_name)
            return arrow_table_to_rows(table.inspect.files(snapshot_id=snapshot_id))
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to inspect files.",
            ) from e

    def inspect_entries(
        self,
        table_name: str,
        *,
        snapshot_id: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Return manifest entry rows for a table snapshot."""
        return self._inspect_table(
            table_name,
            "entries",
            snapshot_id=snapshot_id,
            limit=limit,
            time_travel=True,
            error_message="Failed to inspect entries.",
        )

    def inspect_manifests(
        self,
        table_name: str,
        *,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Return manifest file rows for a table."""
        return self._inspect_table(
            table_name,
            "manifests",
            limit=limit,
            error_message="Failed to inspect manifests.",
        )

    def inspect_metadata_log(
        self,
        table_name: str,
        *,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Return metadata log entry rows for a table."""
        return self._inspect_table(
            table_name,
            "metadata_log_entries",
            limit=limit,
            error_message="Failed to inspect metadata log.",
        )

    def _inspect_table(
        self,
        table_name: str,
        view: str,
        *,
        snapshot_id: int | None = None,
        limit: int | None = None,
        time_travel: bool = False,
        error_message: str,
    ) -> dict[str, Any]:
        try:
            table = self._load_table(table_name)
            method = getattr(table.inspect, view)
            if time_travel:
                arrow = method(snapshot_id=snapshot_id)
            else:
                arrow = method()
            return limit_inspect_rows(arrow_table_to_rows(arrow), limit)
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                error_message,
            ) from e

    def close(self) -> None:
        # Best-effort teardown: close() failures are ignored because the goal is
        # simply to drop the handle, which the final assignment guarantees.
        try:
            self.catalog.close()
        except Exception:  # noqa: BLE001, S110
            pass
        self.catalog = None
