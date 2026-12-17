"""Complexity scoring, cost estimation and model selection.

Each query is scored on four signals, each normalised to [0, 1]:

| Signal             | Weight | What it measures                         |
|--------------------|--------|------------------------------------------|
| Token length       | 0.30   | Longer context hints at a harder task    |
| Code density       | 0.30   | Code fences, keywords, technical terms   |
| Reasoning keywords | 0.25   | analyze, design, compare, explain, ...   |
| Conversation depth | 0.15   | Multi-turn conversations carry context   |
"""

import math
import re
from dataclasses import dataclass

from app.config import settings
from app.models.schemas import ModelChoice, RoutingDecision

WEIGHTS = {"length": 0.30, "code": 0.30, "reasoning": 0.25, "depth": 0.15}

# Tokens at which the length signal saturates.
LENGTH_SATURATION_TOKENS = 100
# Distinct code patterns / reasoning keywords at which each signal saturates.
CODE_SATURATION = 3
REASONING_SATURATION = 2
# Messages at which conversation depth saturates.
DEPTH_SATURATION = 8

# Below this budget only the fast model is fast enough.
FAST_ONLY_BUDGET_MS = 1500
# A query scoring within this margin of the threshold is "borderline" and the cost gate applies.
BORDERLINE_MARGIN = 0.10

CODE_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"```",
        r"\bdef\s+\w+\s*\(",
        r"\bclass\b",
        r"\bfunction\b",
        r"\bimport\b",
        r"\basync\b|\bawait\b",
        r"\b(select|insert|update|delete)\b.+\b(from|into|set|where)\b",
        r"[{};]\s*$",
        r"\b(python|java|javascript|typescript|sql|rust|golang|c\+\+)\b",
        r"\b(redis|postgres|kafka|kubernetes|docker|api|json|regex)\b",
        r"\b(algorithm|complexity|recursion|concurren\w*|distributed|thread\w*)\b",
        r"\b(implement\w*|refactor\w*|debug\w*|compile\w*)\b",
    )
]

REASONING_KEYWORDS = re.compile(
    r"\b(analy[sz]e|design|compare|contrast|explain|why|evaluate|tradeoffs?|trade-offs?|"
    r"architect\w*|optimi[sz]e|prove|derive|reason|justify|critique|implement)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ComplexityResult:
    score: float
    estimated_tokens: int
    signals: dict[str, float]


def estimate_tokens(messages) -> int:
    """Rough token count: about 4 characters per token, plus a small per-message overhead."""
    chars = sum(len(m["content"]) for m in messages)
    return max(1, math.ceil(chars / 4) + 3 * len(messages))


def score_complexity(messages) -> ComplexityResult:
    text = "\n".join(m["content"] for m in messages)
    tokens = estimate_tokens(messages)
    code_hits = sum(1 for p in CODE_PATTERNS if p.search(text))
    reasoning_hits = len({m.group(0).lower() for m in REASONING_KEYWORDS.finditer(text)})
    signals = {
        "length": min(tokens / LENGTH_SATURATION_TOKENS, 1.0),
        "code": min(code_hits / CODE_SATURATION, 1.0),
        "reasoning": min(reasoning_hits / REASONING_SATURATION, 1.0),
        "depth": min((len(messages) - 1) / (DEPTH_SATURATION - 1), 1.0) if messages else 0.0,
    }
    score = sum(WEIGHTS[k] * v for k, v in signals.items())
    return ComplexityResult(round(min(max(score, 0.0), 1.0), 4), tokens, signals)


def _rates(model: ModelChoice):
    if model == ModelChoice.GPT4:
        return settings.OPENAI_INPUT_USD_PER_MILLION, settings.OPENAI_OUTPUT_USD_PER_MILLION
    return settings.ANTHROPIC_INPUT_USD_PER_MILLION, settings.ANTHROPIC_OUTPUT_USD_PER_MILLION


def estimate_cost(prompt_tokens, model, completion_tokens=None) -> float | None:
    """USD cost of a call. Returns None when the model's rates are not configured."""
    input_rate, output_rate = _rates(model)
    if input_rate is None or output_rate is None:
        return None
    completion = (
        settings.ESTIMATED_OUTPUT_TOKENS if completion_tokens is None else completion_tokens
    )
    cost = (prompt_tokens * input_rate + completion * output_rate) / 1_000_000
    return round(cost, 10)


class RoutingEngine:
    def route(
        self,
        messages,
        latency_budget_ms=None,
        preferred_model=None,
        available_models=None,
    ) -> RoutingDecision:
        budget = settings.LATENCY_BUDGET_MS if latency_budget_ms is None else latency_budget_ms
        complexity = score_complexity(messages)
        available = (
            {ModelChoice.GPT4, ModelChoice.CLAUDE} if available_models is None else available_models
        )
        fast = ModelChoice(settings.FAST_MODEL)
        threshold = settings.COMPLEXITY_THRESHOLD
        score = complexity.score

        if preferred_model is not None and preferred_model != ModelChoice.AUTO:
            model, reason = preferred_model, f"Caller requested {preferred_model.value}"
        elif budget < FAST_ONLY_BUDGET_MS:
            model = fast
            reason = f"Latency budget {budget}ms < {FAST_ONLY_BUDGET_MS}ms → {fast.value}"
        elif score >= threshold:
            ratio = self._cost_ratio(complexity.estimated_tokens)
            if (
                ratio is not None
                and ratio > settings.MAX_TOKEN_COST_RATIO
                and score < threshold + BORDERLINE_MARGIN
            ):
                model = ModelChoice.CLAUDE
                reason = (
                    f"Borderline complexity {score:.2f} and cost ratio {ratio:.2f}x "
                    f"> {settings.MAX_TOKEN_COST_RATIO}x → claude"
                )
            else:
                model = ModelChoice.GPT4
                reason = f"Complexity {score:.2f} ≥ threshold {threshold} → gpt-4"
        else:
            model = ModelChoice.CLAUDE
            reason = f"Complexity {score:.2f} < threshold {threshold} → claude"

        if model not in available and available:
            other = next(iter(available))
            reason += f"; {model.value} not configured → {other.value}"
            model = other

        return RoutingDecision(
            model_selected=model,
            complexity_score=score,
            estimated_tokens=complexity.estimated_tokens,
            estimated_output_tokens=settings.ESTIMATED_OUTPUT_TOKENS,
            estimated_cost_usd=estimate_cost(complexity.estimated_tokens, model),
            latency_budget_ms=budget,
            reason=reason,
        )

    @staticmethod
    def _cost_ratio(tokens) -> float | None:
        gpt = estimate_cost(tokens, ModelChoice.GPT4)
        claude = estimate_cost(tokens, ModelChoice.CLAUDE)
        if gpt is None or not claude:
            return None
        return gpt / claude


_engine = RoutingEngine()


def get_routing_engine() -> RoutingEngine:
    return _engine
