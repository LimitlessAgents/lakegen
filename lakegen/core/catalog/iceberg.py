from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, Self

from lakegen.core.catalog.base import BaseCatalog
from lakegen.core.catalog.model import ResolvedCatalogSpec
from lakegen.core.catalog.serialize import (
    format_timestamp_ms,
    json_safe,
    page_result,
    take_page,
)
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode

# PyIceberg 0.11 does not expose the v3 DataFile fields as properties, but they
# follow the v2 fields positionally in DATA_FILE_TYPE[3].
_V3_FILE_FIELDS = (
    ("first_row_id", 16),
    ("referenced_data_file", 17),
    ("content_offset", 18),
    ("content_size_in_bytes", 19),
)


class IcebergCatalog(BaseCatalog):
    """Iceberg catalog backed by PyIceberg."""

    def __init__(self, spec: ResolvedCatalogSpec):
        self.spec = spec
        self.catalog = None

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

    def list_namespaces(
        self,
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return one page of namespace names as dotted strings."""
        try:
            rows = [".".join(ns) for ns in self.catalog.list_namespaces()]
            page, has_more = take_page(rows, offset, limit)
            return page_result(page, offset=offset, limit=limit, has_more=has_more)
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to list namespaces.",
            ) from e

    def list_tables(
        self,
        namespace: str,
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return one page of table names as dotted strings."""
        try:
            rows = [".".join(t) for t in self.catalog.list_tables(namespace=namespace)]
            page, has_more = take_page(rows, offset, limit)
            return page_result(page, offset=offset, limit=limit, has_more=has_more)
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to list tables.",
            ) from e

    @staticmethod
    def _metadata_dict(table: Any) -> dict[str, Any]:
        metadata = getattr(table, "metadata", None)
        if metadata is None:
            return {}
        if hasattr(metadata, "model_dump") and callable(metadata.model_dump):
            try:
                dumped = metadata.model_dump(mode="json")
                if isinstance(dumped, dict):
                    return dumped
            except Exception:  # noqa: BLE001, S110
                pass
        if hasattr(metadata, "dict") and callable(metadata.dict):
            try:
                dumped = metadata.dict()
                if isinstance(dumped, dict):
                    return dumped
            except Exception:  # noqa: BLE001, S110
                pass
        return metadata if isinstance(metadata, dict) else {}

    @staticmethod
    def _pick(mapping: dict[str, Any], *keys: str) -> Any:
        for key in keys:
            if key in mapping:
                return mapping[key]
        return None

    def get_table_metadata(self, table_name: str) -> dict[str, Any]:
        """Return the current table definition without historical metadata dumps."""
        try:
            table = self.catalog.load_table(table_name)
            meta = self._metadata_dict(table)
            default_spec_id = self._pick(meta, "default-spec-id", "default_spec_id")
            specs = self._pick(meta, "partition-specs", "partition_specs") or []
            active_spec = next(
                (
                    spec
                    for spec in specs
                    if self._pick(spec, "spec-id", "spec_id") == default_spec_id
                ),
                None,
            )
            partition_spec = None
            if active_spec is not None:
                partition_spec = {
                    "spec_id": default_spec_id,
                    "fields": [
                        {
                            "field_id": self._pick(field, "field-id", "field_id"),
                            "name": self._pick(field, "name"),
                            "transform": str(self._pick(field, "transform")),
                            "source_id": self._pick(field, "source-id", "source_id"),
                        }
                        for field in self._pick(active_spec, "fields") or []
                    ],
                }

            last_updated_ms = self._pick(meta, "last-updated-ms", "last_updated_ms")
            properties = self._pick(meta, "properties")
            if not isinstance(properties, dict):
                raw_properties = getattr(table, "properties", None)
                properties = raw_properties if isinstance(raw_properties, dict) else {}

            identifier = table.name()
            name = (
                ".".join(identifier)
                if isinstance(identifier, (list, tuple))
                else str(identifier)
            )
            result: dict[str, Any] = {
                "name": name,
                "location": table.location(),
                "format_version": self._pick(meta, "format-version", "format_version"),
                "table_uuid": self._pick(meta, "table-uuid", "table_uuid"),
                "last_updated_at": (
                    format_timestamp_ms(last_updated_ms)
                    if isinstance(last_updated_ms, int)
                    else None
                ),
                "current_snapshot_id": self._pick(
                    meta, "current-snapshot-id", "current_snapshot_id"
                ),
                "current_schema_id": self._pick(
                    meta, "current-schema-id", "current_schema_id"
                ),
                "default_spec_id": default_spec_id,
                "schema": {
                    field.name: str(field.field_type) for field in table.schema().fields
                },
                "partition_spec": partition_spec,
                "properties": json_safe(properties),
            }
            metadata_location = getattr(table, "metadata_location", None)
            if isinstance(metadata_location, str):
                result["metadata_location"] = metadata_location
            return result
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to fetch table metadata.",
            ) from e

    def get_raw_table_metadata(self, table_name: str) -> dict[str, Any]:
        """Return the full Iceberg metadata document for internal analysis."""
        try:
            table = self.catalog.load_table(table_name)
            return json_safe(self._metadata_dict(table))
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to fetch raw table metadata.",
            ) from e

    def read_metadata_file(
        self,
        table_name: str,
        metadata_file: str,
    ) -> dict[str, Any]:
        """Return one Iceberg metadata file as a JSON-native dict."""
        try:
            from pyiceberg.serializers import FromInputFile

            table = self.catalog.load_table(table_name)
            metadata = FromInputFile.table_metadata(table.io.new_input(metadata_file))
            return json_safe(metadata.model_dump(mode="json"))
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to read metadata file.",
            ) from e

    @staticmethod
    def _snapshot(table: Any, snapshot_id: int | None) -> Any:
        if snapshot_id is None:
            return table.metadata.current_snapshot()
        snapshot = table.metadata.snapshot_by_id(snapshot_id)
        if snapshot is None:
            raise ValueError(f"Cannot find snapshot with ID {snapshot_id}")
        return snapshot

    def inspect_snapshots(
        self,
        table_name: str,
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return one page of snapshots with current-history fields."""
        try:
            from pyiceberg.table.snapshots import ancestors_of

            table = self.catalog.load_table(table_name)
            metadata = table.metadata
            page, has_more = take_page(metadata.snapshots, offset, limit)
            current = metadata.current_snapshot()
            ancestors = (
                {snapshot.snapshot_id for snapshot in ancestors_of(current, metadata)}
                if current is not None
                else set()
            )
            made_current: dict[int, int] = {}
            for entry in metadata.snapshot_log or []:
                previous = made_current.get(entry.snapshot_id)
                if previous is None or entry.timestamp_ms > previous:
                    made_current[entry.snapshot_id] = entry.timestamp_ms

            rows = []
            for snapshot in page:
                summary = snapshot.summary
                rows.append(
                    json_safe(
                        {
                            "committed_at": datetime.fromtimestamp(
                                snapshot.timestamp_ms / 1000, tz=UTC
                            ),
                            "snapshot_id": snapshot.snapshot_id,
                            "parent_id": snapshot.parent_snapshot_id,
                            "operation": (summary.operation.value if summary else None),
                            "manifest_list": snapshot.manifest_list,
                            "summary": (
                                summary.additional_properties if summary else None
                            ),
                            "made_current_at": (
                                format_timestamp_ms(made_current[snapshot.snapshot_id])
                                if snapshot.snapshot_id in made_current
                                else None
                            ),
                            "is_current_ancestor": (snapshot.snapshot_id in ancestors),
                        }
                    )
                )
            return page_result(rows, offset=offset, limit=limit, has_more=has_more)
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to inspect snapshots.",
            ) from e

    @staticmethod
    def _partition_value(field_type: Any, value: Any) -> Any:
        if value is None:
            return None
        from pyiceberg.conversions import to_json
        from pyiceberg.types import (
            DateType,
            TimestampType,
            TimestamptzType,
            TimeType,
        )

        if isinstance(
            field_type,
            (DateType, TimeType, TimestampType, TimestamptzType),
        ):
            return to_json(field_type, value)
        return value

    @classmethod
    def _partition_dict(
        cls, table: Any, spec_id: int, partition: Any
    ) -> dict[str, Any]:
        spec = table.metadata.specs()[spec_id]
        fields = spec.partition_type(table.schema()).fields
        return {
            field.name: cls._partition_value(fields[pos].field_type, partition[pos])
            for pos, field in enumerate(spec.fields)
        }

    @classmethod
    def _manifest_row(cls, table: Any, manifest: Any) -> dict[str, Any]:
        from pyiceberg.conversions import from_bytes
        from pyiceberg.manifest import ManifestContent

        specs = table.metadata.specs()
        spec = specs[manifest.partition_spec_id]

        def summarise(partition_summaries: Any) -> list[dict[str, Any]]:
            result = []
            partition_type = spec.partition_type(table.schema()).fields
            for index, summary in enumerate(partition_summaries):
                field = spec.fields[index]
                field_type = partition_type[index].field_type
                bounds = [
                    (
                        field.transform.to_human_string(
                            field_type, from_bytes(field_type, value)
                        )
                        if value
                        else None
                    )
                    for value in (summary.lower_bound, summary.upper_bound)
                ]
                result.append(
                    {
                        "contains_null": summary.contains_null,
                        "contains_nan": summary.contains_nan,
                        "lower_bound": bounds[0],
                        "upper_bound": bounds[1],
                    }
                )
            return result

        is_data = manifest.content == ManifestContent.DATA
        is_delete = manifest.content == ManifestContent.DELETES
        return {
            "content": int(manifest.content),
            "path": manifest.manifest_path,
            "length": manifest.manifest_length,
            "partition_spec_id": manifest.partition_spec_id,
            "added_snapshot_id": manifest.added_snapshot_id,
            "added_data_files_count": manifest.added_files_count if is_data else 0,
            "existing_data_files_count": (
                manifest.existing_files_count if is_data else 0
            ),
            "deleted_data_files_count": (
                manifest.deleted_files_count if is_data else 0
            ),
            "added_delete_files_count": (
                manifest.added_files_count if is_delete else 0
            ),
            "existing_delete_files_count": (
                manifest.existing_files_count if is_delete else 0
            ),
            "deleted_delete_files_count": (
                manifest.deleted_files_count if is_delete else 0
            ),
            "partition_summaries": (
                summarise(manifest.partitions) if manifest.partitions else []
            ),
        }

    def inspect_manifests(
        self,
        table_name: str,
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return one page of current-snapshot manifest file rows."""
        try:
            table = self.catalog.load_table(table_name)
            snapshot = table.metadata.current_snapshot()
            manifests = snapshot.manifests(table.io) if snapshot else []
            page, has_more = take_page(manifests, offset, limit)
            rows = [json_safe(self._manifest_row(table, manifest)) for manifest in page]
            return page_result(rows, offset=offset, limit=limit, has_more=has_more)
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to inspect manifests.",
            ) from e

    @staticmethod
    def _iter_entries(
        table: Any,
        snapshot: Any,
        *,
        discard_deleted: bool,
    ) -> Iterator[tuple[Any, Any]]:
        for manifest in snapshot.manifests(table.io):
            for entry in manifest.fetch_manifest_entry(
                table.io, discard_deleted=discard_deleted
            ):
                yield manifest, entry

    @staticmethod
    def _enum_value(value: Any) -> Any:
        return value.value if hasattr(value, "value") else value

    @classmethod
    def _v3_file_fields(cls, data_file: Any) -> dict[str, Any]:
        values = getattr(data_file, "_data", ())
        fields = {}
        for name, index in _V3_FILE_FIELDS:
            value = (
                values[index]
                if isinstance(values, (list, tuple)) and len(values) > index
                else getattr(data_file, name, None)
            )
            if value is not None:
                fields[name] = value
        return fields

    @classmethod
    def _entry_row(
        cls,
        table: Any,
        schema: Any,
        manifest: Any,
        entry: Any,
    ) -> dict[str, Any]:
        from pyiceberg.conversions import from_bytes

        data_file = entry.data_file
        partition = cls._partition_dict(
            table, manifest.partition_spec_id, data_file.partition
        )
        column_sizes = data_file.column_sizes or {}
        value_counts = data_file.value_counts or {}
        null_value_counts = data_file.null_value_counts or {}
        nan_value_counts = data_file.nan_value_counts or {}
        lower_bounds = data_file.lower_bounds or {}
        upper_bounds = data_file.upper_bounds or {}
        metrics = {
            schema.find_column_name(field.field_id): {
                "column_size": column_sizes.get(field.field_id),
                "value_count": value_counts.get(field.field_id),
                "null_value_count": null_value_counts.get(field.field_id),
                "nan_value_count": nan_value_counts.get(field.field_id),
                "lower_bound": (
                    from_bytes(field.field_type, lower_bounds[field.field_id])
                    if field.field_id in lower_bounds
                    else None
                ),
                "upper_bound": (
                    from_bytes(field.field_type, upper_bounds[field.field_id])
                    if field.field_id in upper_bounds
                    else None
                ),
            }
            for field in schema.fields
        }
        return {
            "status": cls._enum_value(entry.status),
            "snapshot_id": entry.snapshot_id,
            "sequence_number": entry.sequence_number,
            "file_sequence_number": entry.file_sequence_number,
            "content": int(data_file.content),
            "file_path": data_file.file_path,
            "file_format": cls._enum_value(data_file.file_format),
            "spec_id": data_file.spec_id,
            "partition": partition,
            "record_count": data_file.record_count,
            "file_size_in_bytes": data_file.file_size_in_bytes,
            "column_sizes": dict(column_sizes),
            "value_counts": dict(value_counts),
            "null_value_counts": dict(null_value_counts),
            "nan_value_counts": dict(nan_value_counts),
            "lower_bounds": dict(lower_bounds),
            "upper_bounds": dict(upper_bounds),
            "key_metadata": data_file.key_metadata,
            "split_offsets": data_file.split_offsets,
            "equality_ids": data_file.equality_ids,
            "sort_order_id": data_file.sort_order_id,
            **cls._v3_file_fields(data_file),
            "readable_metrics": metrics,
        }

    def inspect_files(
        self,
        table_name: str,
        *,
        snapshot_id: int | None = None,
        include_deleted: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return one page of manifest entry rows for a snapshot."""
        try:
            table = self.catalog.load_table(table_name)
            snapshot = self._snapshot(table, snapshot_id)
            if snapshot is None:
                return page_result([], offset=offset, limit=limit, has_more=False)
            schema = table.schema()
            page, has_more = take_page(
                self._iter_entries(
                    table, snapshot, discard_deleted=not include_deleted
                ),
                offset,
                limit,
            )
            rows = [
                json_safe(self._entry_row(table, schema, manifest, entry))
                for manifest, entry in page
            ]
            return page_result(rows, offset=offset, limit=limit, has_more=has_more)
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to inspect files.",
            ) from e

    def scan_files(
        self,
        table_name: str,
        *,
        snapshot_id: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream lightweight live-file rows, one manifest at a time."""
        try:
            table = self.catalog.load_table(table_name)
            snapshot = self._snapshot(table, snapshot_id)
            if snapshot is None:
                return
            for manifest, entry in self._iter_entries(
                table, snapshot, discard_deleted=True
            ):
                data_file = entry.data_file
                spec_id = data_file.spec_id
                if spec_id is None:
                    spec_id = manifest.partition_spec_id
                entry_snapshot = (
                    table.metadata.snapshot_by_id(entry.snapshot_id)
                    if entry.snapshot_id is not None
                    else None
                )
                yield json_safe(
                    {
                        "content": int(data_file.content),
                        "file_format": self._enum_value(data_file.file_format),
                        "partition": self._partition_dict(
                            table, manifest.partition_spec_id, data_file.partition
                        ),
                        "spec_id": spec_id,
                        "record_count": data_file.record_count,
                        "file_size_in_bytes": data_file.file_size_in_bytes,
                        "last_updated_at": (
                            format_timestamp_ms(entry_snapshot.timestamp_ms)
                            if entry_snapshot is not None
                            else None
                        ),
                        "last_updated_snapshot_id": (
                            entry_snapshot.snapshot_id
                            if entry_snapshot is not None
                            else None
                        ),
                    }
                )
        except Exception as e:
            raise BaseError(
                ErrorCode.INTERNAL,
                "Failed to scan files.",
            ) from e

    def close(self) -> None:
        # Best-effort teardown: close() failures are ignored because the goal is
        # simply to drop the handle, which the final assignment guarantees.
        try:
            self.catalog.close()
        except Exception:  # noqa: BLE001, S110
            pass
        self.catalog = None
