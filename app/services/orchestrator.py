"""One routed completion: pick a model, call it with fallback, record metrics and telemetry.

Shared by the generic chat endpoint and the card-copilot task endpoints.
"""

import time
from dataclasses import dataclass

from fastapi import HTTPException

from app.models.schemas import ModelChoice, RoutingDecision, UsageStats
from app.services.llm_client import ProviderFailure, ProviderUnavailable
from app.services.metrics_store import RequestRecord, get_metrics_store
from app.services.routing_engine import get_routing_engine
from app.services.telemetry import get_telemetry


@dataclass
class Completion:
    content: str
    model_used: ModelChoice
    fallback_used: bool
    routing: RoutingDecision
    usage: UsageStats


async def routed_completion(
    client,
    messages: list[dict],
    *,
    preferred_model: ModelChoice = ModelChoice.AUTO,
    max_tokens: int | None = None,
    latency_budget_ms: int | None = None,
    request_id: str | None = None,
    task: str = "chat",
    routing_messages: list[dict] | None = None,
) -> Completion:
    """routing_messages, when given, is what gets scored for complexity instead of the full
    prompt. Task endpoints wrap the user's input in a long fixed system prompt; scoring that
    prompt would make every task look equally hard."""
    start = time.perf_counter()
    available = client.available_models()
    if not available:
        raise HTTPException(503, "No LLM provider is configured")
    if preferred_model != ModelChoice.AUTO and preferred_model not in available:
        raise HTTPException(503, f"Requested model {preferred_model.value} is not configured")

    decision = get_routing_engine().route(
        routing_messages or messages,
        latency_budget_ms=latency_budget_ms,
        preferred_model=preferred_model,
        available_models=available,
    )
    telemetry = get_telemetry()
    telemetry.track_event(
        "RoutingDecision",
        {
            "request_id": request_id,
            "task": task,
            "model": decision.model_selected.value,
            "complexity": decision.complexity_score,
            "reason": decision.reason,
        },
    )
    elapsed_ms = (time.perf_counter() - start) * 1000
    remaining = max(1, int(decision.latency_budget_ms - elapsed_ms))
    store = get_metrics_store()
    try:
        content, usage, used = await client.complete_with_fallback(
            messages,
            decision.model_selected,
            max_tokens=max_tokens,
            latency_budget_ms=remaining,
        )
    except Exception as exc:
        latency = (time.perf_counter() - start) * 1000
        store.record(RequestRecord(decision.model_selected, latency, error=True))
        telemetry.track_exception(exc)
        if isinstance(exc, ProviderUnavailable):
            raise HTTPException(503, "LLM provider is not configured") from exc
        if isinstance(exc, ProviderFailure):
            raise HTTPException(502, "LLM provider request failed") from exc
        if isinstance(exc, TimeoutError):
            raise HTTPException(504, "LLM request exceeded its latency budget") from exc
        raise HTTPException(500, "Internal server error") from exc

    fallback = used != decision.model_selected
    if fallback:
        telemetry.track_event(
            "ModelFallback",
            {"request_id": request_id, "from": decision.model_selected.value, "to": used.value},
        )
    store.record(
        RequestRecord(
            used,
            usage.latency_ms,
            usage.cost_usd,
            usage.prompt_tokens,
            usage.completion_tokens,
            fallback=fallback,
        )
    )
    telemetry.track_metric("llm.latency_ms", usage.latency_ms, {"model": used.value, "task": task})
    if usage.cost_usd is not None:
        telemetry.track_metric("llm.cost_usd", usage.cost_usd, {"model": used.value, "task": task})
    if usage.total_tokens is not None:
        telemetry.track_metric(
            "llm.tokens", usage.total_tokens, {"model": used.value, "task": task}
        )
    return Completion(content, used, fallback, decision, usage)
