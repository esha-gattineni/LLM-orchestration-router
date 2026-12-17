"""Request and response shapes for the card-copilot tasks.

Field names match the card-auth-engine's JSON (snake_case, amounts in minor units).
"""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.models.schemas import ModelChoice, RoutingDecision, UsageStats

MCC_PATTERN = r"^\d{4}$"
Currency = Field(default="USD", pattern=r"^[A-Z]{3}$")


class CardControls(BaseModel):
    """Mirrors com.cardauth.engine.card.CardControls. null means "no rule of this type"."""

    per_txn_limit_minor: int | None = Field(default=None, gt=0)
    monthly_limit_minor: int | None = Field(default=None, gt=0)
    allowed_mccs: list[str] | None = None
    blocked_mccs: list[str] | None = None

    @field_validator("allowed_mccs", "blocked_mccs")
    @classmethod
    def clean_mccs(cls, value):
        if value is None:
            return None
        cleaned = sorted({str(v).strip() for v in value})
        bad = [v for v in cleaned if not (len(v) == 4 and v.isdigit())]
        if bad:
            raise ValueError(f"MCCs must be 4 digits: {bad}")
        return cleaned or None


class TaskMeta(BaseModel):
    request_id: str
    model_used: ModelChoice
    fallback_used: bool
    routing: RoutingDecision
    usage: UsageStats


# --- Plain-English rules -> controls --------------------------------------------------------


class RuleParseRequest(BaseModel):
    text: str = Field(min_length=3, max_length=2000)
    currency: str = Currency
    current_controls: CardControls | None = None
    cardholder_name: str | None = Field(default=None, max_length=100)


class RuleParseResponse(TaskMeta):
    controls: CardControls
    summary: str
    unsupported: list[str] = []
    assumptions: list[str] = []


# --- Explain a decision ---------------------------------------------------------------------


class RuleCheck(BaseModel):
    rule: str = Field(max_length=100)
    passed: bool
    detail: str = Field(max_length=500)


class ExplainRequest(BaseModel):
    approved: bool
    decline_reason: str | None = Field(default=None, max_length=64)
    amount_minor: int = Field(ge=0)
    currency: str = Currency
    merchant_name: str = Field(max_length=200)
    mcc: str = Field(pattern=MCC_PATTERN)
    cardholder_name: str | None = Field(default=None, max_length=100)
    rules_evaluated: list[RuleCheck] = Field(default=[], max_length=20)
    decided_by: str | None = Field(default=None, max_length=32)
    audience: Literal["cardholder", "admin"] = "cardholder"


class ExplainResponse(TaskMeta):
    headline: str
    explanation: str
    next_steps: list[str] = []


# --- Agent purchase intent ------------------------------------------------------------------


class AgentMandate(BaseModel):
    purpose: str = Field(min_length=3, max_length=1000)
    agent_name: str | None = Field(default=None, max_length=100)
    max_amount_minor: int | None = Field(default=None, gt=0)
    allowed_merchants: list[str] | None = None
    allowed_mccs: list[str] | None = None


class AgentPurchase(BaseModel):
    merchant_name: str = Field(max_length=200)
    mcc: str = Field(pattern=MCC_PATTERN)
    amount_minor: int = Field(gt=0)
    currency: str = Currency
    description: str = Field(min_length=3, max_length=2000)


class IntentCheckRequest(BaseModel):
    mandate: AgentMandate
    purchase: AgentPurchase
    latency_budget_ms: int | None = Field(default=None, gt=0, le=60000)


class IntentCheckResponse(TaskMeta):
    verdict: Literal["consistent", "inconsistent", "unclear"]
    reason: str
