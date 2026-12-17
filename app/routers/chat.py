from fastapi import APIRouter, Request

from app.models.schemas import ChatRequest, ChatResponse
from app.services.llm_client import get_llm_client
from app.services.orchestrator import routed_completion

router = APIRouter()


@router.post("/completions", response_model=ChatResponse, summary="Route and complete a chat")
async def chat_completions(body: ChatRequest, request: Request):
    """Scores the conversation, picks a model, and completes it with automatic fallback."""
    request_id = request.state.request_id
    result = await routed_completion(
        get_llm_client(),
        [m.model_dump() for m in body.messages],
        preferred_model=body.model,
        max_tokens=body.max_tokens,
        latency_budget_ms=body.latency_budget_ms,
        request_id=request_id,
    )
    return ChatResponse(
        request_id=request_id,
        content=result.content,
        model_used=result.model_used,
        fallback_used=result.fallback_used,
        routing=result.routing,
        usage=result.usage,
    )
