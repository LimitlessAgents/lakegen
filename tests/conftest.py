import os

import pytest

from lakegen.core.persistence.postgres import (
    _ENV_DATABASE_HOST,
    _ENV_DATABASE_NAME,
    _ENV_DATABASE_PASSWORD,
    _ENV_DATABASE_PORT,
    _ENV_DATABASE_USER,
)
from lakegen.session.manager import SessionManager
from lakegen.session.session import Session

_DATABASE_FIELDS = (
    _ENV_DATABASE_HOST,
    _ENV_DATABASE_PORT,
    _ENV_DATABASE_NAME,
    _ENV_DATABASE_USER,
    _ENV_DATABASE_PASSWORD,
)


def open_session(mgr: SessionManager, *args, **kwargs) -> Session:
    """Create a session and return the cached instance via get()."""
    return mgr.get(mgr.create(*args, **kwargs).id)


def pytest_configure(config: pytest.Config) -> None:
    """Block .env from enabling Postgres before test modules import the app."""
    for name in _DATABASE_FIELDS:
        os.environ[name] = ""
    os.environ["PHOENIX_COLLECTOR_ENDPOINT"] = ""


@pytest.fixture(autouse=True)
def _no_real_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep unit tests from opening Postgres unless a test opts into it."""
    for name in _DATABASE_FIELDS:
        monkeypatch.setenv(name, "")
