"""Compaction analysis: determine whether tables need file compaction.

Evaluates small-file ratio and delete-file thresholds on a per-partition
basis (or as a single unit for unpartitioned tables).

Delete file types by format version:
  V2: equality deletes + position deletes
  V3: equality deletes + deletion vectors
"""

from __future__ import annotations

from collections import Counter
from typing import Any
from urllib.parse import quote_plus

from lakegen.tool.iceberg.model import CatalogTableArguments
from lakegen.tool.registry import registry

# Default target file size: 256 MB
_DEFAULT_TARGET_FILE_SIZE_BYTES = 256 * 1024 * 1024

# A data file smaller than this fraction of the target size is "small".
_SMALL_FILE_FRACTION = 0.5

# If more than this fraction of a partition's data files are small, or it has
# more delete files than this, compaction is recommended.
_SMALL_FILE_RATIO_THRESHOLD = 0.5
_DELETE_FILE_COUNT_THRESHOLD = 10

_DESCRIPTION = (
    "Checks whether an Iceberg table would benefit from compaction, based on how "
    "many of its data files are undersized and how many delete files it carries, "
    "per partition (or for the whole table if unpartitioned)."
)


def _get_target_file_size(properties: dict[str, Any]) -> int:
    """Read target file size from table properties, falling back to default."""
    try:
        return int(
            properties.get(
                "write.target-file-size-bytes", _DEFAULT_TARGET_FILE_SIZE_BYTES
            )
        )
    except (TypeError, ValueError):
        return _DEFAULT_TARGET_FILE_SIZE_BYTES


def _partition_key(partition: dict[str, Any] | None) -> str:
    """Return an unambiguous key; separators inside values are escaped."""
    if not partition:
        return "unpartitioned"
    return "/".join(
        f"{quote_plus(str(key), safe='')}={quote_plus(str(value), safe='')}"
        for key, value in sorted(partition.items())
    )


def _analyze_partition(
    data_files: int,
    small_files: int,
    delete_files: Counter,
    target_file_size: int,
) -> dict[str, Any]:
    """Compute compaction metrics for a single partition bucket."""
    small_file_ratio = small_files / data_files if data_files else 0.0
    total_delete_files = sum(delete_files.values())

    too_many_small_files = (
        data_files > 1 and small_file_ratio > _SMALL_FILE_RATIO_THRESHOLD
    )
    too_many_delete_files = total_delete_files > _DELETE_FILE_COUNT_THRESHOLD

    target_mb = target_file_size / (1024 * 1024)

    # Reasons are shown to the user, so they state what the files look like and
    # never the thresholds this analysis uses to decide.
    reasons: list[str] = []
    if too_many_small_files:
        reasons.append(
            f"{small_files} of {data_files} data files are under "
            f"half the {target_mb:.0f} MB target file size"
        )
    if too_many_delete_files:
        reasons.append(f"{total_delete_files} delete files accompany the data files")

    return {
        "needs_compaction": too_many_small_files or too_many_delete_files,
        "reasons": reasons,
        "total_data_files": data_files,
        "small_file_count": small_files,
        "small_file_ratio": round(small_file_ratio, 4),
        "equality_delete_files": delete_files[2],
        "position_delete_files": delete_files[1],
        "deletion_vector_files": delete_files[3],
        "total_delete_files": total_delete_files,
        "target_file_size_bytes": target_file_size,
    }


def is_compaction_needed(
    arguments: CatalogTableArguments,
    catalog,
) -> dict[str, Any]:
    """Return per-partition compaction recommendations for one table."""
    table_name = arguments.table
    metadata = catalog.get_table_metadata(table_name)
    target_file_size = _get_target_file_size(metadata.get("properties") or {})
    format_version = metadata.get("format_version") or 2
    is_partitioned = bool((metadata.get("partition_spec") or {}).get("fields"))

    small_threshold = target_file_size * _SMALL_FILE_FRACTION
    buckets: dict[str, dict[str, Any]] = {}
    for row in catalog.scan_files(table_name):
        key = (
            _partition_key(row.get("partition")) if is_partitioned else "unpartitioned"
        )
        bucket = buckets.setdefault(
            key,
            {"data_files": 0, "small_files": 0, "delete_files": Counter()},
        )
        content = row.get("content")
        if content == 0:
            bucket["data_files"] += 1
            if (row.get("file_size_in_bytes") or 0) < small_threshold:
                bucket["small_files"] += 1
        elif content:
            file_format = str(row.get("file_format") or "").lower()
            # V3 deletion vectors are position-delete entries stored as Puffin.
            kind = 3 if content == 1 and file_format == "puffin" else content
            bucket["delete_files"][kind] += 1

    if not buckets:
        buckets["unpartitioned"] = {
            "data_files": 0,
            "small_files": 0,
            "delete_files": Counter(),
        }

    partitions = {
        key: _analyze_partition(
            bucket["data_files"],
            bucket["small_files"],
            bucket["delete_files"],
            target_file_size,
        )
        for key, bucket in buckets.items()
    }
    return {
        "table": table_name,
        "format_version": format_version,
        "is_partitioned": is_partitioned,
        "needs_compaction": any(
            analysis["needs_compaction"] for analysis in partitions.values()
        ),
        "partitions": partitions,
    }


registry.register(
    name="is_compaction_needed",
    description=_DESCRIPTION,
    arguments_model=CatalogTableArguments,
    handler=is_compaction_needed,
    requires_catalog=True,
)
