"""Process-local rolling window of chat request outcomes."""

import threading
from collections import deque
from dataclasses import dataclass

from app.models.schemas import ModelChoice
from app.services.routing_engine import estimate_cost

WINDOW = 10000


@dataclass(frozen=True)
class RequestRecord:
    model: ModelChoice
    latency_ms: float
    cost_usd: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    error: bool = False
    fallback: bool = False


def _percentile(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(pct / 100 * len(ordered) + 0.5) - 1))
    return round(ordered[index], 2)


class MetricsStore:
    def __init__(self, window: int = WINDOW):
        self._records: deque[RequestRecord] = deque(maxlen=window)
        self._lock = threading.Lock()

    def record(self, record: RequestRecord) -> None:
        with self._lock:
            self._records.append(record)

    def summary(self) -> dict:
        with self._lock:
            records = list(self._records)
        total = len(records)
        ok = [r for r in records if not r.error]
        priced = [r for r in ok if r.cost_usd is not None]
        latencies = [r.latency_ms for r in records]
        total_cost = sum(r.cost_usd for r in priced) if priced else None

        # Savings compare what was paid with what the same token split would cost on GPT-4.
        baseline = 0.0
        comparable = 0.0
        for r in priced:
            if r.prompt_tokens is None or r.completion_tokens is None:
                continue
            gpt = estimate_cost(r.prompt_tokens, ModelChoice.GPT4, r.completion_tokens)
            if gpt is None:
                continue
            baseline += gpt
            comparable += r.cost_usd
        savings = round((1 - comparable / baseline) * 100, 4) if baseline > 0 else None

        return {
            "total_requests": total,
            "gpt4_requests": sum(1 for r in ok if r.model == ModelChoice.GPT4),
            "claude_requests": sum(1 for r in ok if r.model == ModelChoice.CLAUDE),
            "failed_requests": total - len(ok),
            "fallback_requests": sum(1 for r in records if r.fallback),
            "priced_requests": len(priced),
            "avg_latency_ms": round(sum(latencies) / total, 2) if total else 0.0,
            "avg_cost_usd": round(total_cost / len(priced), 10) if priced else None,
            "total_cost_usd": round(total_cost, 10) if priced else None,
            "cost_savings_pct": savings,
            "p95_latency_ms": _percentile(latencies, 95),
            "p99_latency_ms": _percentile(latencies, 99),
            "error_rate_pct": round((total - len(ok)) / total * 100, 2) if total else 0.0,
        }


_store = MetricsStore()


def get_metrics_store() -> MetricsStore:
    return _store
