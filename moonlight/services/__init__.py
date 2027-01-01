"""Local inference services package (lazy exports to keep mflux_worker stdlib-only)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

__all__ = [
    "SERVICE_ORDER",
    "ActiveServiceUsage",
    "EvictionAction",
    "EvictionPlan",
    "MemoryBudgetError",
    "MemoryGuard",
    "ServiceDTO",
    "ServiceSpec",
    "ServiceStatus",
    "ServiceSupervisor",
    "ServiceTier",
    "SystemMemoryStatus",
    "build_service_registry",
    "get_service_spec",
]

if TYPE_CHECKING:
    from moonlight.services.memory_guard import (
        ActiveServiceUsage,
        EvictionAction,
        EvictionPlan,
        MemoryBudgetError,
        MemoryGuard,
        SystemMemoryStatus,
    )
    from moonlight.services.registry import (
        SERVICE_ORDER,
        ServiceSpec,
        ServiceTier,
        build_service_registry,
        get_service_spec,
    )
    from moonlight.services.supervisor import (
        ServiceDTO,
        ServiceStatus,
        ServiceSupervisor,
    )


def __getattr__(name: str) -> Any:
    if name in {
        "ActiveServiceUsage",
        "EvictionAction",
        "EvictionPlan",
        "MemoryBudgetError",
        "MemoryGuard",
        "SystemMemoryStatus",
    }:
        from moonlight.services import memory_guard

        return getattr(memory_guard, name)
    if name in {
        "SERVICE_ORDER",
        "ServiceSpec",
        "ServiceTier",
        "build_service_registry",
        "get_service_spec",
    }:
        from moonlight.services import registry

        return getattr(registry, name)
    if name in {"ServiceDTO", "ServiceStatus", "ServiceSupervisor"}:
        from moonlight.services import supervisor

        return getattr(supervisor, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
