"""32GB unified memory budget guard, port-group exclusivity, and LRU eviction planner."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

import psutil
from pydantic import BaseModel

from moonlight.services.registry import ServiceSpec, ServiceTier


class MemoryBudgetError(RuntimeError):
    """Raised when starting/loading a service would exceed the local memory budget
    and conflicting services are busy and cannot be evicted."""

    def __init__(
        self,
        message: str,
        *,
        requested_service: str,
        required_gb: float,
        budget_gb: float,
        active_gb: float,
        blocking_services: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.requested_service = requested_service
        self.required_gb = required_gb
        self.budget_gb = budget_gb
        self.active_gb = active_gb
        self.blocking_services = blocking_services or []


class SystemMemoryStatus(BaseModel):
    """Snapshot of host RAM and local model memory budget usage."""

    total_gb: float
    available_gb: float
    used_gb: float
    percent: float
    budget_gb: float
    active_loaded_gb: float
    remaining_budget_gb: float


@dataclass(frozen=True)
class ActiveServiceUsage:
    """Lightweight runtime snapshot of a managed service passed into MemoryGuard."""

    service_id: str
    spec: ServiceSpec
    status: str
    loaded: bool
    active_requests: int
    last_used_at: float


@dataclass(frozen=True)
class EvictionAction:
    """Planned eviction step (stop or HTTP /unload) before launching a service."""

    service_id: str
    action: Literal["unload", "stop"]
    reason: Literal["port_group_mutex", "memory_budget"]
    est_memory_gb: float


@dataclass(frozen=True)
class EvictionPlan:
    """Result of MemoryGuard budget & mutual-exclusion planning."""

    actions: list[EvictionAction]
    projected_gb: float
    budget_gb: float


_TIER_EVICTION_PRIORITY: dict[ServiceTier, int] = {
    "heavy": 0,
    "medium": 1,
    "light": 2,
}


class MemoryGuard:
    """Enforces 32GB Apple Silicon local model memory budget & port-group exclusivity."""

    def __init__(
        self,
        *,
        budget_gb: float = 16.0,
        vm_provider: Callable[[], Any] | None = None,
    ) -> None:
        self.budget_gb = float(budget_gb)
        self._vm_provider = vm_provider or psutil.virtual_memory

    def get_system_memory(self, active_loaded_gb: float = 0.0) -> SystemMemoryStatus:
        """Read current host RAM telemetry via psutil and combine with model budget."""
        vm = self._vm_provider()
        total_gb = round(float(vm.total) / (1024**3), 2)
        available_gb = round(float(vm.available) / (1024**3), 2)
        used_gb = round(float(vm.used) / (1024**3), 2)
        percent = round(float(vm.percent), 1)
        active = round(float(active_loaded_gb), 2)
        remaining = round(max(0.0, self.budget_gb - active), 2)
        return SystemMemoryStatus(
            total_gb=total_gb,
            available_gb=available_gb,
            used_gb=used_gb,
            percent=percent,
            budget_gb=round(self.budget_gb, 2),
            active_loaded_gb=active,
            remaining_budget_gb=remaining,
        )

    @staticmethod
    def _is_consuming_model_ram(item: ActiveServiceUsage) -> bool:
        return item.loaded or item.status == "starting"

    @staticmethod
    def _is_occupying_port(item: ActiveServiceUsage) -> bool:
        return item.status in {"starting", "ready", "unloaded"}

    def plan_evictions(
        self,
        target: ServiceSpec,
        services: list[ActiveServiceUsage],
    ) -> EvictionPlan:
        """Compute port-group mutex stops and LRU budget evictions for `target`.

        Raises:
            MemoryBudgetError: If a conflicting port-group service or budget-exceeding
                heavy/loaded service is currently busy (`active_requests > 0`).
        """
        actions: list[EvictionAction] = []
        evicted_ids: set[str] = set()

        # 1. Enforce port_group mutual exclusion (e.g. qwen35-4b vs qwen35-9b on :8103)
        if target.port_group:
            for item in services:
                if item.service_id == target.id:
                    continue
                if item.spec.port_group != target.port_group:
                    continue
                if not self._is_occupying_port(item):
                    continue
                if item.active_requests > 0:
                    raise MemoryBudgetError(
                        f"Cannot start {target.id}: port group {target.port_group!r} is busy "
                        f"serving {item.service_id} ({item.active_requests} active request(s)). "
                        "Wait for active requests to finish or stop the conflicting service.",
                        requested_service=target.id,
                        required_gb=target.est_memory_gb,
                        budget_gb=self.budget_gb,
                        active_gb=sum(
                            s.spec.est_memory_gb for s in services if self._is_consuming_model_ram(s)
                        ),
                        blocking_services=[item.service_id],
                    )
                actions.append(
                    EvictionAction(
                        service_id=item.service_id,
                        action="stop",
                        reason="port_group_mutex",
                        est_memory_gb=item.spec.est_memory_gb
                        if self._is_consuming_model_ram(item)
                        else 0.0,
                    )
                )
                evicted_ids.add(item.service_id)

        # 2. Compute active loaded memory excluding target & port-group evictions
        active_gb = 0.0
        for item in services:
            if item.service_id == target.id or item.service_id in evicted_ids:
                continue
            if self._is_consuming_model_ram(item):
                active_gb += item.spec.est_memory_gb

        # 3. Check if target itself exceeds total budget even with everything else unloaded
        if target.est_memory_gb > self.budget_gb:
            raise MemoryBudgetError(
                f"Cannot load {target.id} ({target.est_memory_gb:.1f} GB): exceeds configured "
                f"local_models_memory_budget_gb ({self.budget_gb:.1f} GB). "
                "Increase memory_budget.local_models_memory_budget_gb in config.toml.",
                requested_service=target.id,
                required_gb=target.est_memory_gb,
                budget_gb=self.budget_gb,
                active_gb=active_gb,
                blocking_services=[],
            )

        # 4. Evict idle services LRU (preferring heavy first) until projected <= budget_gb
        projected = round(active_gb + target.est_memory_gb, 4)
        if projected > self.budget_gb:
            candidates = [
                item
                for item in services
                if item.service_id != target.id
                and item.service_id not in evicted_ids
                and self._is_consuming_model_ram(item)
                and item.active_requests == 0
            ]
            candidates.sort(
                key=lambda s: (
                    _TIER_EVICTION_PRIORITY.get(s.spec.tier, 2),
                    s.last_used_at,
                )
            )

            for victim in candidates:
                if projected <= self.budget_gb:
                    break
                action_kind: Literal["unload", "stop"] = (
                    "unload" if victim.spec.supports_unload else "stop"
                )
                actions.append(
                    EvictionAction(
                        service_id=victim.service_id,
                        action=action_kind,
                        reason="memory_budget",
                        est_memory_gb=victim.spec.est_memory_gb,
                    )
                )
                evicted_ids.add(victim.service_id)
                active_gb = max(0.0, active_gb - victim.spec.est_memory_gb)
                projected = round(active_gb + target.est_memory_gb, 4)

        if projected > self.budget_gb:
            busy_blockers = [
                item.service_id
                for item in services
                if item.service_id != target.id
                and item.service_id not in evicted_ids
                and self._is_consuming_model_ram(item)
                and item.active_requests > 0
            ]
            raise MemoryBudgetError(
                f"Cannot start {target.id} (+{target.est_memory_gb:.1f} GB): projected "
                f"{projected:.1f} GB exceeds {self.budget_gb:.1f} GB budget and busy service(s) "
                f"{busy_blockers} cannot be evicted. Wait for active inference to finish or "
                "unload idle models.",
                requested_service=target.id,
                required_gb=target.est_memory_gb,
                budget_gb=self.budget_gb,
                active_gb=active_gb,
                blocking_services=busy_blockers,
            )

        return EvictionPlan(
            actions=actions,
            projected_gb=round(projected, 2),
            budget_gb=round(self.budget_gb, 2),
        )
