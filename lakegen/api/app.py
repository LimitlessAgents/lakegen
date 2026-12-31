from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from lakegen.api.auth.authenticator import Authenticator
from lakegen.api.deps import build_app_state
from lakegen.api.errors import register_exception_handlers
from lakegen.api.openapi import install_openapi
from lakegen.api.routes import auth, catalogs, chat, health, sessions
from lakegen.api.run.runner import AgentRunner
from lakegen.core.catalog.service import CatalogService
from lakegen.core.persistence import persistence
from lakegen.core.persistence.postgres import DATABASE_CONFIGURATION_ERROR
from lakegen.helper import phoenix as tracing
from lakegen.logging_config import configure_logging

logger = logging.getLogger(__name__)
_app: FastAPI | None = None


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    from lakegen.core.catalog.demo import seed_demo_catalog

    try:
        if seed_demo_catalog():
            logger.info("Demo catalog seeded.")
    except Exception:
        logger.exception("Could not seed the demo catalog.")
    logger.info("LakeGen API ready.")
    yield
    try:
        # Spans are exported in batches; anything still buffered is lost when
        # the process exits without a flush.
        tracing.flush()
    finally:
        persistence.close()


def create_app(
    *,
    authenticator: Authenticator | None = None,
    agent_runner: AgentRunner | None = None,
    catalogs_service: CatalogService | None = None,
    cors_origins: list[str] | None = None,
    max_in_flight_turns: int | None = None,
) -> FastAPI:
    """Build the LakeGen BFF application.

    Pass ``authenticator`` / ``agent_runner`` / ``catalogs_service`` to override
    defaults (tests).
    """
    load_dotenv()
    configure_logging()
    if agent_runner is None and not persistence.configured:
        raise RuntimeError(DATABASE_CONFIGURATION_ERROR)
    state = build_app_state(
        authenticator=authenticator,
        agent_runner=agent_runner,
        catalogs=catalogs_service,
        cors_origins=cors_origins,
        max_in_flight_turns=max_in_flight_turns,
    )
    logger.info(
        "LakeGen API starting (persistence configured: %s, tracing: %s).",
        "yes" if persistence.configured else "no",
        "enabled" if tracing.enabled() else "disabled",
    )

    app = FastAPI(title="LakeGen", version="0.1.0", lifespan=_lifespan)
    app.state.lakegen = state

    app.add_middleware(
        CORSMiddleware,
        allow_origins=state.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_exception_handlers(app)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(catalogs.router)
    app.include_router(sessions.router)
    app.include_router(chat.router)

    install_openapi(app)

    return app


def __getattr__(name: str):
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
