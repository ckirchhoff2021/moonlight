"""Role-based ModelRouter with automatic fallback and provider connectivity testing."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, Field

from moonlight.config import (
    ALL_ROLES,
    MoonlightConfig,
    MoonlightPaths,
    ProviderConfig,
    redact_secrets,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")


class ProviderTestResult(BaseModel):
    """Structured diagnostic result from ModelRouter.test_provider_connection."""

    ok: bool
    provider_id: str
    latency_ms: float = 0.0
    ttft_ms: float | None = None
    models: list[str] = Field(default_factory=list)
    error: str = ""


@dataclass(slots=True)
class ResolvedTarget:
    """Resolved provider + model + credentials for a single routing candidate."""

    provider: ProviderConfig
    model: str
    api_key: str = ""
    base_url: str = ""
    route_key: str = ""

    @property
    def target_id(self) -> str:
        return f"{self.provider.id}/{self.model}"


@dataclass(slots=True)
class RouteAttempt:
    target: str
    ok: bool
    error: str = ""
    status_code: int | None = None
    latency_ms: float = 0.0


@dataclass(slots=True)
class FallbackResult[T]:
    value: T
    target: ResolvedTarget
    fallback_used: bool = False
    attempts: list[RouteAttempt] = field(default_factory=list)


class AllRoutesFailedError(RuntimeError):
    """Raised when primary and all fallback candidates fail."""

    def __init__(self, message: str, attempts: list[RouteAttempt]) -> None:
        super().__init__(message)
        self.attempts = attempts


class MissingAPIKeyError(RuntimeError):
    """Raised when a configured remote provider requires an API key that is unset."""


def is_missing_key_error(exc: Exception) -> bool:
    """Return True if exception indicates a missing API key on a candidate route."""
    if isinstance(exc, MissingAPIKeyError):
        return True
    msg = str(exc).lower()
    return "missing api key" in msg or "api_key" in msg and "did not find" in msg


def is_retriable_error(exc: Exception) -> bool:
    """Return True for HTTP 429, 5xx, timeouts, and connection/transport failures."""
    if isinstance(
        exc,
        (
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
            TimeoutError,
            ConnectionError,
        ),
    ):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code == 429 or 500 <= code < 600
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        return status_code == 429 or 500 <= status_code < 600
    exc_name = type(exc).__name__
    return exc_name in {
        "APITimeoutError",
        "APIConnectionError",
        "RateLimitError",
        "InternalServerError",
        "ServiceUnavailableError",
    }


def _extract_status_code(exc: Exception) -> int | None:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code
    code = getattr(exc, "status_code", None)
    return code if isinstance(code, int) else None


class ModelRouter:
    """Resolves role/override targets, handles fallback chains, and probes provider connectivity."""

    def __init__(
        self,
        config: MoonlightConfig,
        *,
        paths: MoonlightPaths | None = None,
        transport: httpx.AsyncBaseTransport | httpx.BaseTransport | None = None,
        timeout_sec: float = 60.0,
    ) -> None:
        self.config = config
        self.paths = paths
        self._transport = transport
        self._timeout_sec = timeout_sec

    def _create_async_client(self, timeout: float | None = None) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {"timeout": timeout or self._timeout_sec}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    def _parse_spec(self, spec: str) -> tuple[str, str]:
        raw = spec.strip()
        if "/" in raw:
            pid, model = raw.split("/", 1)
            if pid == "local" and "local" not in self.config.providers:
                pid = "local_qwen"
            return pid, model
        if raw in self.config.providers:
            prov = self.config.providers[raw]
            return raw, prov.default_model
        return "research_brain", raw

    def _build_target(self, provider_id: str, model: str) -> ResolvedTarget:
        provider = self.config.providers.get(provider_id)
        if provider is None:
            raise KeyError(f"Unknown provider: {provider_id!r}")
        chosen_model = model or provider.default_model
        api_key = self.config.provider_api_key(provider_id, paths=self.paths) or ""
        return ResolvedTarget(
            provider=provider,
            model=chosen_model,
            api_key=api_key,
            base_url=provider.base_url.rstrip("/"),
            route_key=f"{provider_id}/{chosen_model}",
        )

    def resolve_candidates(
        self,
        role: str = "brain",
        *,
        model_override: str | None = None,
    ) -> list[ResolvedTarget]:
        """Resolve ordered [primary, *fallbacks] targets for a role or explicit model_override."""
        specs: list[str] = []
        if model_override:
            specs.append(model_override)
        elif role in ALL_ROLES and role in self.config.routing:
            route = self.config.routing[role]  # type: ignore[index]
            specs.append(route.primary)
            specs.extend(route.fallbacks)
        elif "brain" in self.config.routing:
            route = self.config.routing["brain"]
            specs.append(route.primary)
            specs.extend(route.fallbacks)

        # If model_override is given, still append role fallbacks if different
        if model_override and role in self.config.routing:
            route = self.config.routing[role]  # type: ignore[index]
            if route.primary not in specs:
                specs.append(route.primary)
            for fb in route.fallbacks:
                if fb not in specs:
                    specs.append(fb)

        targets: list[ResolvedTarget] = []
        seen: set[str] = set()
        for spec in specs:
            pid, model = self._parse_spec(spec)
            if pid not in self.config.providers:
                continue
            provider = self.config.providers[pid]
            if not provider.enabled:
                continue
            target = self._build_target(pid, model)
            if target.target_id in seen:
                continue
            seen.add(target.target_id)
            targets.append(target)

        if not targets:
            raise ValueError(f"No enabled provider route resolved for role={role!r}, override={model_override!r}")
        return targets

    def resolve(
        self,
        role: str = "brain",
        *,
        model_override: str | None = None,
    ) -> ResolvedTarget:
        """Return primary resolved target for `role` or `model_override`."""
        return self.resolve_candidates(role=role, model_override=model_override)[0]

    async def invoke_with_fallback(
        self,
        role: str,
        call_fn: Callable[[ResolvedTarget], Awaitable[T]],
        *,
        model_override: str | None = None,
    ) -> FallbackResult[T]:
        """Execute `call_fn(target)` trying primary then fallbacks on 429/5xx/timeout/connection error."""
        candidates = self.resolve_candidates(role=role, model_override=model_override)
        attempts: list[RouteAttempt] = []
        secrets = self.config.get_secret_values(paths=self.paths)

        last_exc: Exception | None = None
        for idx, target in enumerate(candidates):
            t0 = time.perf_counter()
            try:
                value = await call_fn(target)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                attempts.append(RouteAttempt(target=target.target_id, ok=True, latency_ms=elapsed_ms))
                return FallbackResult(
                    value=value,
                    target=target,
                    fallback_used=idx > 0,
                    attempts=attempts,
                )
            except Exception as exc:  # noqa: BLE001 - intentional fallback boundary across providers
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                err_msg = redact_secrets(str(exc), secrets)
                attempts.append(
                    RouteAttempt(
                        target=target.target_id,
                        ok=False,
                        error=err_msg,
                        status_code=_extract_status_code(exc),
                        latency_ms=elapsed_ms,
                    )
                )
                last_exc = exc
                if not is_retriable_error(exc) or idx == len(candidates) - 1:
                    break
                logger.warning(
                    "Model route %s failed (%s); falling back to next candidate",
                    target.target_id,
                    err_msg,
                )

        summary = "; ".join(f"{a.target}: {a.error}" for a in attempts)
        raise AllRoutesFailedError(
            f"All model routes failed for role={role}: {summary}",
            attempts=attempts,
        ) from last_exc

    async def test_provider_connection(
        self,
        provider_id: str,
        *,
        model: str | None = None,
        timeout_sec: float = 10.0,
    ) -> ProviderTestResult:
        """Probe provider reachability, auth, available models, and latency/TTFT."""
        provider = self.config.providers.get(provider_id)
        if provider is None:
            return ProviderTestResult(
                ok=False,
                provider_id=provider_id,
                error=f"Unknown provider: {provider_id}",
            )

        secrets = self.config.get_secret_values(paths=self.paths)
        api_key = self.config.provider_api_key(provider_id, paths=self.paths) or ""
        if provider.api_key_env and not api_key and provider.kind != "local_mlx":
            return ProviderTestResult(
                ok=False,
                provider_id=provider_id,
                error=f"Missing API key env var: {provider.api_key_env}",
            )

        base_url = provider.base_url.rstrip("/")
        if not base_url:
            return ProviderTestResult(
                ok=False,
                provider_id=provider_id,
                error="Provider base_url is empty",
            )

        t0 = time.perf_counter()
        try:
            async with self._create_async_client(timeout=timeout_sec) as client:
                if provider.kind == "anthropic":
                    headers = {
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                    }
                    resp = await client.get(f"{base_url}/v1/models", headers=headers)
                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    if resp.status_code == 404:
                        # Fallback to minimal messages probe
                        t_msg = time.perf_counter()
                        resp = await client.post(
                            f"{base_url}/v1/messages",
                            headers={**headers, "content-type": "application/json"},
                            json={
                                "model": model or provider.default_model,
                                "max_tokens": 1,
                                "messages": [{"role": "user", "content": "hi"}],
                            },
                        )
                        latency_ms = round((time.perf_counter() - t_msg) * 1000.0, 2)
                    resp.raise_for_status()
                    data = resp.json()
                    models = [
                        item.get("id", "")
                        for item in data.get("data", [])
                        if isinstance(item, dict) and item.get("id")
                    ] or list(provider.models)
                    return ProviderTestResult(
                        ok=True,
                        provider_id=provider_id,
                        latency_ms=latency_ms,
                        ttft_ms=latency_ms,
                        models=models,
                    )

                if provider.kind == "gemini":
                    resp = await client.get(
                        f"{base_url}/v1beta/models",
                        params={"key": api_key} if api_key else None,
                    )
                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    resp.raise_for_status()
                    data = resp.json()
                    models = [
                        item.get("name", "").removeprefix("models/")
                        for item in data.get("models", [])
                        if isinstance(item, dict) and item.get("name")
                    ] or list(provider.models)
                    return ProviderTestResult(
                        ok=True,
                        provider_id=provider_id,
                        latency_ms=latency_ms,
                        ttft_ms=latency_ms,
                        models=models,
                    )

                # openai_compat / local_mlx
                headers = {}
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                resp = await client.get(f"{base_url}/models", headers=headers)
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                if resp.status_code in (404, 405):
                    t_chat = time.perf_counter()
                    resp = await client.post(
                        f"{base_url}/chat/completions",
                        headers={**headers, "Content-Type": "application/json"},
                        json={
                            "model": model or provider.default_model,
                            "messages": [{"role": "user", "content": "ping"}],
                            "max_tokens": 1,
                        },
                    )
                    latency_ms = round((time.perf_counter() - t_chat) * 1000.0, 2)
                resp.raise_for_status()
                data = resp.json()
                models = [
                    item.get("id", "")
                    for item in data.get("data", [])
                    if isinstance(item, dict) and item.get("id")
                ] or list(provider.models)
                return ProviderTestResult(
                    ok=True,
                    provider_id=provider_id,
                    latency_ms=latency_ms,
                    ttft_ms=latency_ms,
                    models=models,
                )
        except Exception as exc:  # noqa: BLE001 - probe returns structured error on any failure
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return ProviderTestResult(
                ok=False,
                provider_id=provider_id,
                latency_ms=latency_ms,
                error=redact_secrets(str(exc), secrets),
            )

    def build_langchain_model(
        self,
        target: ResolvedTarget,
        *,
        temperature: float = 0.2,
    ) -> Any:
        """Instantiate a LangChain BaseChatModel for DeepAgentsEngine."""
        if (
            target.provider.api_key_env
            and target.provider.kind != "local_mlx"
            and not target.api_key
        ):
            raise MissingAPIKeyError(
                f"Missing API key env var {target.provider.api_key_env} for {target.provider.id}"
            )
        kind = target.provider.kind
        if kind == "anthropic":
            from langchain_anthropic import ChatAnthropic

            return ChatAnthropic(
                model=target.model,
                api_key=target.api_key,
                base_url=target.base_url or None,
                temperature=temperature,
                timeout=180.0,
                max_retries=2,
            )
        if kind == "gemini":
            from langchain_google_genai import ChatGoogleGenerativeAI

            return ChatGoogleGenerativeAI(
                model=target.model,
                google_api_key=target.api_key,
                temperature=temperature,
            )

        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=target.model,
            api_key=target.api_key or "sk-optiq-local",
            base_url=target.base_url or None,
            temperature=temperature,
            timeout=180.0,
            max_retries=2,
            stream_usage=True,
            use_responses_api=False,
        )
