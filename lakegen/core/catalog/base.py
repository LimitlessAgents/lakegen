"""Common catalog interface for all lakehouse backends.

All methods that return catalog data must return JSON-native types only
(strings, dicts, lists of strings/dicts). Implementations must not return
backend-specific objects; the conversion is the implementation's responsibility.
"""

from abc import ABC, abstractmethod
from collections.abc import Iterator
from typing import Any, Self


class BaseCatalog(ABC):
    """Operations exposed to tools (list namespaces, tables, etc.)."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Connection name."""
        ...

    @abstractmethod
    def connect(self) -> Self:
        """Open the catalog connection."""
        ...

    @abstractmethod
    def test_connection(self) -> None:
        """Verify the remote catalog is reachable with the configured credentials."""
        ...

    @abstractmethod
    def close(self) -> None:
        """Close the connection if open."""
        ...

    @abstractmethod
    def list_namespaces(
        self,
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return one page of dotted namespace names."""
        ...

    @abstractmethod
    def list_tables(
        self,
        namespace: str,
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return one page of dotted table names in a namespace."""
        ...

    @abstractmethod
    def get_table_metadata(self, table_name: str) -> dict[str, Any]:
        """Return compact current table metadata for tools."""
        ...

    @abstractmethod
    def get_raw_table_metadata(self, table_name: str) -> dict[str, Any]:
        """Return the full Iceberg metadata document for internal analysis."""
        ...

    @abstractmethod
    def read_metadata_file(
        self,
        table_name: str,
        metadata_file: str,
    ) -> dict[str, Any]:
        """Return one Iceberg metadata file as a JSON-native dict."""
        ...

    @abstractmethod
    def scan_files(
        self,
        table_name: str,
        *,
        snapshot_id: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield lightweight live-file rows lazily for a snapshot."""
        ...

    @abstractmethod
    def inspect_snapshots(
        self,
        table_name: str,
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return one page of snapshot rows enriched with current-history fields."""
        ...

    @abstractmethod
    def inspect_files(
        self,
        table_name: str,
        *,
        snapshot_id: int | None = None,
        include_deleted: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return one page of manifest entry rows for a table snapshot."""
        ...

    @abstractmethod
    def inspect_manifests(
        self,
        table_name: str,
        *,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return one page of manifest file rows for a table."""
        ...
