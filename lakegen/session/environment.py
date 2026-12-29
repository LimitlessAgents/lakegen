from __future__ import annotations

from dataclasses import dataclass

from lakegen.agent.policy import ContextPolicy
from lakegen.core.catalog.service import CatalogService, catalog_service
from lakegen.core.error.base import BaseError
from lakegen.core.error.code import ErrorCode
from lakegen.core.persistence import (
    PostgresPersistence,
)
from lakegen.core.persistence import (
    persistence as persistence_def,
)
from lakegen.core.persistence.repository.agent_turn_repository import (
    AgentTurnRepository,
    agent_turn_repository,
)
from lakegen.core.persistence.repository.session_repository import (
    SessionRepository,
    session_repository,
)
from lakegen.inference import (
    InferenceRegistry,
    Router,
)
from lakegen.inference import (
    registry as inference_reg,
)
from lakegen.inference import (
    router as inference_rout,
)
from lakegen.session.context import ContextEngine
from lakegen.tool import (
    ToolRegistry,
)
from lakegen.tool import (
    registry as tool_reg,
)


@dataclass(frozen=True)
class Environment:
    tool_registry: ToolRegistry
    catalog_service: CatalogService
    inference_registry: InferenceRegistry
    inference_router: Router
    persistence: PostgresPersistence
    context_engine: ContextEngine
    context_policy: ContextPolicy
    session_repository: SessionRepository
    agent_turn_repository: AgentTurnRepository

    def require_provider(self, name: str) -> None:
        """Reject an unknown provider as a caller mistake, not a runtime failure."""
        # TODO: validate the model name for this provider too, so a bad config
        # is rejected before the session changes.
        if self.inference_registry.get(name) is None:
            raise BaseError(
                ErrorCode.PROVIDER_NOT_FOUND,
                f"Inference provider {name!r} doesn't exist.",
            )

    @classmethod
    def default(cls) -> Environment:
        return cls(
            tool_reg,
            catalog_service,
            inference_reg,
            inference_rout,
            persistence_def,
            ContextEngine(),
            ContextPolicy.from_env(),
            session_repository,
            agent_turn_repository,
        )
