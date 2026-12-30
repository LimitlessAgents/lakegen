from collections.abc import Mapping

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from lakegen.core.catalog.model import CATALOG_SECRET_FIELDS
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.core.persistence.repository.base import Repository

_IDENTITY_FIELDS = frozenset({"name", "lakehouse", "catalog_type"})
_STORED_COLUMNS = "name, lakehouse, catalog_type, config, credentials, version"
_METADATA_COLUMNS = "name, lakehouse, catalog_type, config"


class CatalogRepository(Repository):
    def create(self, spec: Mapping[str, object]) -> None:
        """Persist public config and credentials in one row."""
        row = self._row_from_spec(spec)
        name = str(row["name"])

        try:
            self._database.insert("catalogs", row)
        except UniqueViolation as error:
            raise BaseError(
                ErrorCode.ALREADY_EXISTS,
                f"Catalog {name!r} is already registered.",
            ) from error

    def update(
        self,
        spec: Mapping[str, object],
        *,
        expected_version: int,
    ) -> int:
        """Replace a catalog if its stored version matches, returning the new one."""
        row = self._row_from_spec(spec)
        name = str(row["name"])
        updated = self._database.fetch_one(
            """
            UPDATE catalogs
            SET lakehouse = %s,
                catalog_type = %s,
                config = %s,
                credentials = %s,
                version = version + 1
            WHERE name = %s AND version = %s
            RETURNING version
            """,
            (
                row["lakehouse"],
                row["catalog_type"],
                row["config"],
                row["credentials"],
                row["name"],
                expected_version,
            ),
        )
        if updated is None:
            if not self.exists(name):
                self._raise_not_found(name)
            raise BaseError(
                ErrorCode.CONFLICT,
                "Catalog changed since it was loaded. Reload it and try again.",
            )
        return int(updated["version"])

    def get(self, name: str) -> dict[str, object]:
        """Merge stored config and credentials into a full spec."""
        spec, _version = self.get_with_version(name)
        return spec

    def get_with_version(
        self,
        name: str,
    ) -> tuple[dict[str, object], int]:
        """Return a catalog's full spec together with its stored version."""
        row = self._database.fetch_one(
            f"SELECT {_STORED_COLUMNS} FROM catalogs WHERE name = %s",
            (name,),
        )
        if row is None:
            self._raise_not_found(name)

        config = row["config"]
        credentials = row["credentials"]
        if not isinstance(config, Mapping):
            raise TypeError("Stored catalog config must be an object.")
        if not isinstance(credentials, Mapping):
            raise TypeError("Stored catalog credentials must be an object.")
        version = row["version"]
        if not isinstance(version, int) or isinstance(version, bool):
            raise TypeError("Stored catalog version must be an integer.")
        spec = {
            **config,
            "name": row["name"],
            "lakehouse": row["lakehouse"],
            "catalog_type": row["catalog_type"],
            **credentials,
        }
        return spec, version

    def get_metadata(self, name: str) -> dict[str, object]:
        """Return public metadata without loading credentials."""
        row = self._database.fetch_one(
            f"SELECT {_METADATA_COLUMNS} FROM catalogs WHERE name = %s",
            (name,),
        )
        if row is None:
            self._raise_not_found(name)
        return self._public_metadata(row)

    def list_metadata(self) -> list[dict[str, object]]:
        """Return public metadata for every catalog."""
        rows = self._database.fetch_all(
            f"SELECT {_METADATA_COLUMNS} FROM catalogs ORDER BY name"
        )
        return [self._public_metadata(row) for row in rows]

    def exists(self, name: str) -> bool:
        if not name:
            return False
        return (
            self._database.fetch_one(
                "SELECT 1 AS found FROM catalogs WHERE name = %s",
                (name,),
            )
            is not None
        )

    def delete(self, name: str) -> None:
        row = self._database.fetch_one(
            "DELETE FROM catalogs WHERE name = %s RETURNING name",
            (name,),
        )
        if row is None:
            self._raise_not_found(name)

    def _row_from_spec(self, spec: Mapping[str, object]) -> dict[str, object]:
        payload = dict(spec)
        config = {
            key: value
            for key, value in payload.items()
            if key not in _IDENTITY_FIELDS and key not in CATALOG_SECRET_FIELDS
        }
        credentials = {
            key: value for key, value in payload.items() if key in CATALOG_SECRET_FIELDS
        }
        return {
            "name": self._required_string(payload, "name"),
            "lakehouse": self._required_string(payload, "lakehouse"),
            "catalog_type": self._required_string(payload, "catalog_type"),
            "config": Jsonb(config),
            "credentials": Jsonb(credentials),
        }

    @staticmethod
    def _public_metadata(row: Mapping[str, object]) -> dict[str, object]:
        config = row["config"]
        if not isinstance(config, Mapping):
            raise TypeError("Stored catalog config must be an object.")
        return {
            "name": row["name"],
            "lakehouse": row["lakehouse"],
            "catalog_type": row["catalog_type"],
            "warehouse": config.get("warehouse"),
        }

    @staticmethod
    def _raise_not_found(name: str) -> None:
        raise BaseError(
            ErrorCode.NOT_FOUND,
            f"Catalog {name!r} is not registered.",
        )


catalog_repository = CatalogRepository()
