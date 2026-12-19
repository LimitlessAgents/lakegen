"""REST catalog table IO overrides from explicit user settings."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from lakegen.core.catalog.iceberg import IcebergCatalog
from lakegen.core.catalog.model import GlueCatalogSpec, RestCatalogSpec


def _rest_spec(**overrides) -> RestCatalogSpec:
    return RestCatalogSpec(
        name="catalog",
        warehouse="ware",
        rest_catalog_url="http://localhost:8181/catalog",
        **overrides,
    )


def _catalog_with_table(spec, vended_properties):
    table = SimpleNamespace(
        io=SimpleNamespace(properties=dict(vended_properties)),
        metadata_location="s3://warehouse/t/metadata/v1.metadata.json",
    )
    catalog = IcebergCatalog(spec)
    catalog.catalog = MagicMock()
    catalog.catalog.load_table.return_value = table
    return catalog, table


def test_user_endpoint_overrides_rest_vended_table_io(mocker):
    load_file_io = mocker.patch("pyiceberg.io.load_file_io")
    replacement_io = MagicMock()
    load_file_io.return_value = replacement_io
    catalog, table = _catalog_with_table(
        _rest_spec(endpoint="http://localhost:9000"),
        {
            "s3.endpoint": "http://host.docker.internal:9000/",
            "s3.region": "us-east-1",
            "s3.path-style-access": "true",
            "rest-page-size": "100",
        },
    )

    result = catalog._load_table("ingest_demo.orders")

    assert result is table
    assert table.io is replacement_io
    catalog.catalog.load_table.assert_called_once_with("ingest_demo.orders")
    properties, location = load_file_io.call_args.args
    assert properties["s3.endpoint"] == "http://localhost:9000"
    assert properties["s3.region"] == "us-east-1"
    assert properties["s3.path-style-access"] == "true"
    assert properties["rest-page-size"] == "100"
    assert location == table.metadata_location


def test_omitted_optional_settings_keep_rest_vended_io(mocker):
    load_file_io = mocker.patch("pyiceberg.io.load_file_io")
    load_file_io.return_value = MagicMock()
    vended = {
        "s3.endpoint": "http://host.docker.internal:9000/",
        "s3.region": "us-east-1",
        "s3.access-key-id": "vended-key",
        "s3.secret-access-key": "vended-secret",
        "s3.session-token": "vended-token",
    }
    catalog, _ = _catalog_with_table(_rest_spec(), vended)

    catalog._load_table("ingest_demo.orders")

    properties = load_file_io.call_args.args[0]
    for key, value in vended.items():
        assert properties[key] == value


def test_explicit_storage_aliases_override_vended_credentials(mocker):
    load_file_io = mocker.patch("pyiceberg.io.load_file_io")
    load_file_io.return_value = MagicMock()
    catalog, _ = _catalog_with_table(
        _rest_spec(
            endpoint="http://localhost:9000",
            region="eu-west-1",
            access_key="user-key",
            secret_key="user-secret",
        ),
        {
            "s3.endpoint": "http://host.docker.internal:9000/",
            "s3.region": "us-east-1",
            "s3.access-key-id": "vended-key",
            "s3.secret-access-key": "vended-secret",
            "s3.session-token": "vended-token",
            "client.session-token": "vended-token",
        },
    )

    catalog._load_table("ingest_demo.orders")

    properties = load_file_io.call_args.args[0]
    assert properties["s3.endpoint"] == "http://localhost:9000"
    assert properties["client.region"] == "eu-west-1"
    assert properties["s3.region"] == "eu-west-1"
    assert properties["client.access-key-id"] == "user-key"
    assert properties["s3.access-key-id"] == "user-key"
    assert properties["client.secret-access-key"] == "user-secret"
    assert properties["s3.secret-access-key"] == "user-secret"
    assert "s3.session-token" not in properties
    assert "client.session-token" not in properties


def test_non_rest_catalog_does_not_replace_table_io(mocker):
    load_file_io = mocker.patch("pyiceberg.io.load_file_io")
    original_io = MagicMock()
    table = SimpleNamespace(
        io=original_io,
        metadata_location="s3://warehouse/t/metadata/v1.metadata.json",
    )
    catalog = IcebergCatalog(
        GlueCatalogSpec(
            name="glue",
            warehouse="s3://warehouse",
            endpoint="http://localhost:9000",
            region="us-east-1",
        )
    )
    catalog.catalog = MagicMock()
    catalog.catalog.load_table.return_value = table

    result = catalog._load_table("ingest_demo.orders")

    assert result is table
    assert table.io is original_io
    load_file_io.assert_not_called()
