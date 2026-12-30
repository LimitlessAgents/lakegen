from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Response, status

from lakegen.api.auth.authenticator import Principal
from lakegen.api.deps import get_catalogs, require_principal
from lakegen.api.responses import SERVICE_ERROR_RESPONSES
from lakegen.api.schema import CatalogResponse, CatalogSettingsResponse
from lakegen.core.catalog.model import CatalogSpec
from lakegen.core.catalog.service import CatalogInfo, CatalogService
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode

router = APIRouter(
    prefix="/v1/catalogs",
    tags=["catalogs"],
    responses=SERVICE_ERROR_RESPONSES,
)


def _to_response(info: CatalogInfo) -> CatalogResponse:
    return CatalogResponse(
        name=info.name,
        connected=info.connected,
        lakehouse=info.lakehouse,
        catalog_type=info.catalog_type,
        warehouse=info.warehouse,
    )


@router.get("")
def list_catalogs(
    _principal: Principal = Depends(require_principal),
    catalogs: CatalogService = Depends(get_catalogs),
) -> list[CatalogResponse]:
    return [_to_response(c) for c in catalogs.list()]


@router.get("/{name}")
def get_catalog(
    name: str,
    _principal: Principal = Depends(require_principal),
    catalogs: CatalogService = Depends(get_catalogs),
) -> CatalogResponse:
    return _to_response(catalogs.get(name))


@router.get("/{name}/settings")
def get_catalog_settings(
    name: str,
    _principal: Principal = Depends(require_principal),
    catalogs: CatalogService = Depends(get_catalogs),
) -> CatalogSettingsResponse:
    settings = catalogs.get_settings(name)
    return CatalogSettingsResponse(
        **settings.values,
        connected=settings.connected,
        version=settings.version,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def add_catalog(
    body: CatalogSpec,
    _principal: Principal = Depends(require_principal),
    catalogs: CatalogService = Depends(get_catalogs),
) -> CatalogResponse:
    return _to_response(catalogs.add(body))


@router.put("/{name}")
def update_catalog(
    name: str,
    body: CatalogSpec,
    if_match: Annotated[str, Header(alias="If-Match")],
    _principal: Principal = Depends(require_principal),
    catalogs: CatalogService = Depends(get_catalogs),
) -> CatalogResponse:
    """Replace a catalog's configuration and credentials.

    Requires ``If-Match`` with the version returned by the settings endpoint.
    """
    if body.name != name:
        raise BaseError(
            ErrorCode.INVALID_ARGUMENT,
            "Catalog name in the path and request body must match.",
        )
    try:
        expected_version = int(if_match.strip().strip('"'))
    except ValueError:
        raise BaseError(
            ErrorCode.INVALID_ARGUMENT,
            "If-Match must be a catalog version.",
        ) from None
    return _to_response(catalogs.update(body, expected_version=expected_version))


@router.delete("/{name}", status_code=status.HTTP_204_NO_CONTENT)
def delete_catalog(
    name: str,
    _principal: Principal = Depends(require_principal),
    catalogs: CatalogService = Depends(get_catalogs),
) -> Response:
    catalogs.delete(name)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
