"""Catalog connection specs.

Each spec is a validated config for one catalog backend (glue, rest, or sql).
Specs stay as objects in memory; they are serialized to JSON only when saved.
"""

from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

CATALOG_SECRET_FIELDS = frozenset(
    {
        "access_key",
        "credential",
        "glue_access_key",
        "glue_secret_key",
        "password",
        "secret_key",
        "token",
    }
)


class BaseCatalogSpec(BaseModel):
    """Shared fields for every Iceberg catalog connection."""

    model_config = ConfigDict(populate_by_name=True)

    lakehouse: Literal["iceberg"] = Field(
        default="iceberg",
        description="Lakehouse type. Use 'iceberg'.",
    )
    catalog_type: str = Field(
        serialization_alias="type",
        description="Catalog backend: glue, rest, or sql.",
    )
    name: str = Field(description="Unique name for this connection.")

    # ``client.*`` is the shared AWS credential chain for both the catalog
    # backend and S3 FileIO (see PyIceberg's unified AWS credentials).
    access_key: str | None = Field(
        default=None,
        serialization_alias="client.access-key-id",
        description="AWS access key ID shared by the catalog and S3.",
    )
    secret_key: str | None = Field(
        default=None,
        serialization_alias="client.secret-access-key",
        description="AWS secret access key shared by the catalog and S3.",
    )
    region: str | None = Field(
        default=None,
        serialization_alias="client.region",
        description="AWS region shared by the catalog and S3.",
    )
    endpoint: str | None = Field(
        default=None,
        serialization_alias="s3.endpoint",
        description="S3 endpoint URL.",
    )

    warehouse: str = Field(description="S3 warehouse path or bucket.")

    def iceberg_kwargs(self) -> tuple[str, dict[str, Any]]:
        """Build the (name, properties) pair PyIceberg's ``load_catalog`` expects.

        Dumped ``by_alias`` so field names become PyIceberg's dotted property
        keys (e.g. ``access_key`` -> ``client.access-key-id``). ``type`` is
        always set so ``load_catalog`` never has to infer the backend from a
        URI, which Glue cannot provide.
        """
        props = self.model_dump(
            by_alias=True,
            exclude_none=True,
            exclude_unset=True,
            exclude={"lakehouse", "name", "catalog_type"},
        )
        # PyIceberg's config is a string map and parses booleans with
        # ``strtobool``; a raw Python bool fails on ``value.lower()``.
        props = {
            key: str(value).lower() if isinstance(value, bool) else value
            for key, value in props.items()
        }
        props["type"] = self.catalog_type
        return self.name, props


class GlueCatalogSpec(BaseCatalogSpec):
    """Catalog specification for the Glue catalog implementation."""

    catalog_type: Literal["glue"] = Field(
        default="glue",
        serialization_alias="type",
        description="Catalog backend. Use 'glue'.",
    )

    glue_catalog_id: str | None = Field(
        default=None,
        serialization_alias="glue.id",
        description="AWS Glue catalog ID.",
    )
    # Glue-specific credentials override the shared ``client.*`` values when
    # the catalog account differs from the storage account.
    glue_access_key: str | None = Field(
        default=None,
        serialization_alias="glue.access-key-id",
        description="AWS access key for Glue.",
    )
    glue_secret_key: str | None = Field(
        default=None,
        serialization_alias="glue.secret-access-key",
        description="AWS secret key for Glue.",
    )
    glue_endpoint: str | None = Field(
        default=None,
        serialization_alias="glue.endpoint",
        description="Glue endpoint URL.",
    )
    glue_region: str | None = Field(
        default=None,
        serialization_alias="glue.region",
        description="AWS region for Glue.",
    )


class RestCatalogSpec(BaseCatalogSpec):
    """Catalog specification for the REST catalog implementation."""

    catalog_type: Literal["rest"] = Field(
        default="rest",
        serialization_alias="type",
        description="Catalog backend. Use 'rest'.",
    )

    rest_catalog_url: str = Field(
        serialization_alias="uri",
        description="REST catalog URI.",
    )

    credential: str | None = Field(
        default=None,
        description="Auth credential.",
    )
    oauth2_uri: str | None = Field(
        default=None,
        serialization_alias="oauth2-server-uri",
        description="OAuth2 server URI.",
    )
    token: str | None = Field(
        default=None,
        description="Bearer token.",
    )
    scope: str | None = Field(
        default=None,
        description="OAuth2 scope.",
    )

    rest_signing_name: str | None = Field(
        default=None,
        serialization_alias="rest.signing-name",
        description="AWS SigV4 service name.",
    )
    rest_signing_region: str | None = Field(
        default=None,
        serialization_alias="rest.signing-region",
        description="AWS SigV4 region.",
    )
    rest_signing_v_4: bool = Field(
        default=False,
        serialization_alias="rest.sigv4-enabled",
        description="Use AWS SigV4 signing.",
    )


class SqlCatalogSpec(BaseCatalogSpec):
    """Catalog specification for the SQL catalog implementation."""

    catalog_type: Literal["sql"] = Field(
        default="sql",
        serialization_alias="type",
        description="Catalog backend. Use 'sql'.",
    )

    database_type: Literal["postgresql", "sqlite"] = Field(
        description="Database type.",
    )
    host: str | None = Field(
        default=None,
        description="Database host (PostgreSQL only).",
    )
    port: int = Field(
        default=5432,
        description="Database port (PostgreSQL only).",
    )
    username: str | None = Field(
        default=None,
        description="Database username (PostgreSQL only).",
    )
    password: str | None = Field(
        default=None,
        description="Database password (PostgreSQL only).",
    )
    database: str = Field(description="Database name, or SQLite file path.")

    @model_validator(mode="after")
    def _require_postgres_fields(self) -> Self:
        if self.database_type == "postgresql":
            missing = [name for name in ("host", "username") if not getattr(self, name)]
            if missing:
                raise ValueError(
                    f"{' and '.join(missing)} required for {self.database_type}"
                )
        return self

    def uri(self) -> str:
        """Assemble the SQLAlchemy URI from the individual fields above."""
        if self.database_type == "sqlite":
            return f"sqlite:///{self.database}"
        credentials = (
            f"{self.username}:{self.password}" if self.password else self.username
        )
        return f"postgresql://{credentials}@{self.host}:{self.port}/{self.database}"

    def iceberg_kwargs(self) -> tuple[str, dict[str, Any]]:
        # PyIceberg's SQL catalog takes a single ``uri``, so the individual DB
        # component fields are dropped and collapsed into it here.
        name, props = super().iceberg_kwargs()
        for field in (
            "database_type",
            "host",
            "port",
            "username",
            "password",
            "database",
        ):
            props.pop(field, None)
        props["uri"] = self.uri()
        return name, props


# Discriminated union of all catalog backends.
CatalogSpec = Annotated[
    GlueCatalogSpec | RestCatalogSpec | SqlCatalogSpec,
    Field(discriminator="catalog_type"),
]

ResolvedCatalogSpec = GlueCatalogSpec | RestCatalogSpec | SqlCatalogSpec

_catalog_spec_adapter = TypeAdapter(CatalogSpec)


def resolve_catalog_spec(data: dict[str, Any]) -> ResolvedCatalogSpec:
    """Parse a stored dict into a validated catalog spec."""
    return _catalog_spec_adapter.validate_python(data)


class CatalogSpecArguments:
    """Tool arguments provider for the catalog discriminated union.

    Presents the ``model_validate`` / ``model_json_schema`` surface the tool
    registry and runtime expect, but delegates to the union ``TypeAdapter`` so
    validation dispatches on ``catalog_type`` and the advertised schema covers
    every backend variant.
    """

    @staticmethod
    def model_validate(value: Any) -> ResolvedCatalogSpec:
        return _catalog_spec_adapter.validate_python(value)

    @staticmethod
    def model_json_schema() -> dict[str, Any]:
        return _catalog_spec_adapter.json_schema()
