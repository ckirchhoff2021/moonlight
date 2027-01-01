"""FastAPI route modules for the Moonlight Daemon."""

from moonlight.daemon.routes import (
    capabilities,
    dispatch,
    evolution,
    knowledge_memory,
    openai_compat,
    providers,
    services,
    sessions,
    system,
)

__all__ = [
    "capabilities",
    "dispatch",
    "evolution",
    "knowledge_memory",
    "openai_compat",
    "providers",
    "services",
    "sessions",
    "system",
]
