"""Card-copilot tasks for the card-auth-engine.

Each task builds a fixed prompt, routes it like any other request (so cheap tasks land on the
cheaper model), and validates the model's JSON before returning it. Nothing here changes a
card: the engine shows the result to a person or applies its own deterministic rules.
"""

import json
import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ValidationError

from app.models.card_tasks import (
    CardControls,
    ExplainRequest,
    ExplainResponse,
    IntentCheckRequest,
    IntentCheckResponse,
    RuleParseRequest,
    RuleParseResponse,
)
from app.services import card_prompts
from app.services.llm_client import get_llm_client
from app.services.orchestrator import Completion, routed_completion

router = APIRouter()

FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_json_object(content: str) -> dict:
    """The model's reply as a dict. Tolerates code fences and text around one JSON object."""
    text = FENCE.sub("", content.strip())
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise HTTPException(502, "Model did not return JSON") from None
        try:
            value = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            raise HTTPException(502, "Model did not return JSON") from None
    if not isinstance(value, dict):
        raise HTTPException(502, "Model did not return a JSON object")
    return value


def meta(request: Request, result: Completion) -> dict:
    return {
        "request_id": request.state.request_id,
        "model_used": result.model_used,
        "fallback_used": result.fallback_used,
        "routing": result.routing,
        "usage": result.usage,
    }


def build(model: type[BaseModel], fields: dict, request: Request, result: Completion):
    try:
        return model(**fields, **meta(request, result))
    except ValidationError as exc:
        problems = "; ".join(e["msg"] for e in exc.errors()[:3])
        raise HTTPException(502, f"Model returned an invalid answer: {problems}") from None


def _strings(value) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


@router.post(
    "/rules/parse",
    response_model=RuleParseResponse,
    summary="Turn a plain-English spending policy into card controls",
)
async def parse_rules(body: RuleParseRequest, request: Request):
    current = body.current_controls.model_dump() if body.current_controls else None
    messages = card_prompts.rule_parse_messages(
        body.text, body.currency, current, body.cardholder_name
    )
    result = await routed_completion(
        get_llm_client(),
        messages,
        request_id=request.state.request_id,
        task="rules.parse",
        routing_messages=[{"role": "user", "content": body.text}],
        max_tokens=800,
    )
    data = parse_json_object(result.content)
    try:
        controls = CardControls(**(data.get("controls") or {}))
    except (ValidationError, TypeError):
        raise HTTPException(502, "Model returned invalid controls") from None
    return build(
        RuleParseResponse,
        {
            "controls": controls,
            "summary": str(data.get("summary") or ""),
            "unsupported": _strings(data.get("unsupported")),
            "assumptions": _strings(data.get("assumptions")),
        },
        request,
        result,
    )


@router.post(
    "/decisions/explain",
    response_model=ExplainResponse,
    summary="Explain an approve or decline in plain words",
)
async def explain_decision(body: ExplainRequest, request: Request):
    decision = body.model_dump()
    messages = card_prompts.explain_messages(decision)
    # Score only the facts that vary; explaining a decision is a simple task by design.
    facts = f"{body.decline_reason or 'approved'} at {body.merchant_name}"
    result = await routed_completion(
        get_llm_client(),
        messages,
        request_id=request.state.request_id,
        task="decisions.explain",
        routing_messages=[{"role": "user", "content": facts}],
        max_tokens=400,
    )
    data = parse_json_object(result.content)
    return build(
        ExplainResponse,
        {
            "headline": str(data.get("headline") or ""),
            "explanation": str(data.get("explanation") or ""),
            "next_steps": _strings(data.get("next_steps")),
        },
        request,
        result,
    )


@router.post(
    "/agent-purchases/check-intent",
    response_model=IntentCheckResponse,
    summary="Check an AI agent's purchase against the purpose of its spending mandate",
)
async def check_intent(body: IntentCheckRequest, request: Request):
    messages = card_prompts.intent_messages(
        body.mandate.model_dump(exclude_none=True), body.purchase.model_dump()
    )
    result = await routed_completion(
        get_llm_client(),
        messages,
        request_id=request.state.request_id,
        task="agent.check_intent",
        routing_messages=[
            {"role": "user", "content": body.mandate.purpose},
            {"role": "user", "content": body.purchase.description},
        ],
        latency_budget_ms=body.latency_budget_ms,
        max_tokens=200,
    )
    data = parse_json_object(result.content)
    verdict = str(data.get("verdict", "")).lower()
    return build(
        IntentCheckResponse,
        {"verdict": verdict, "reason": str(data.get("reason") or "")},
        request,
        result,
    )
