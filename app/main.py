"""FastAPI application for the Autonomous Payroll & Compliance Workflow Studio.

Async by construction (W2, 2026-11-14): every route is a coroutine and every workflow call is
awaited through `app.engine.PayrollEngine`, which owns an async SQLite checkpointer. Nothing on the
request path opens a blocking connection or calls `invoke`/`get_state` on the graph.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import Depends, FastAPI, HTTPException, status

from app.engine import (
    EngineTimeout,
    NotAwaitingReview,
    Outcome,
    PayrollEngine,
    ThreadNotFound,
    get_engine,
)
from app.models import (
    AnomalyItem,
    HumanReviewRequest,
    PayrollCheckResponse,
    PayrollInput,
    StatutoryBreakdown,
)
from app.routers.jobs import redis_lifespan, router as jobs_router

app = FastAPI(
    title="Autonomous Payroll & Compliance Workflow Studio API",
    description="Async runnable slice of autonomous payroll anomaly detection and HITL approval studio.",
    version="0.2.0",
    lifespan=redis_lifespan,
)
app.include_router(jobs_router)


def _to_response(outcome: Outcome, *, fallback_employee: str = "Unknown") -> PayrollCheckResponse:
    values = outcome.values or {}
    statutory_data = values.get("statutory_breakdown")
    statutory_breakdown = StatutoryBreakdown(**statutory_data) if statutory_data else None
    anomalies = [AnomalyItem(**item) for item in values.get("anomalies", [])]
    decision = values.get("decision", "review" if outcome.paused else "approved")
    return PayrollCheckResponse(
        thread_id=outcome.thread_id,
        employee_id=values.get("employee_id", fallback_employee),
        decision=decision,
        status="paused_at_human_gate" if outcome.paused else "completed",
        anomalies=anomalies,
        reasoning=values.get("reasoning", "Processed by LangGraph payroll agent."),
        statutory_breakdown=statutory_breakdown,
        requires_human_action=outcome.paused,
    )


@app.get("/health", tags=["System"])
async def health_check() -> Dict[str, str]:
    """Liveness only: no graph call, no database touch."""
    return {"status": "healthy", "service": "autopay-studio", "version": "0.2.0"}


@app.post("/check", response_model=PayrollCheckResponse, tags=["Payroll Audit"])
async def check_payroll(
    payload: PayrollInput,
    engine: PayrollEngine = Depends(get_engine),
) -> PayrollCheckResponse:
    """Run the audit. Returns paused_at_human_gate when the interrupt was reached."""
    try:
        outcome = await engine.check(payload)
    except EngineTimeout as exc:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(exc)) from exc
    return _to_response(outcome, fallback_employee=payload.employee_id)


@app.post("/review/resolve", response_model=PayrollCheckResponse, tags=["Human In The Loop"])
async def resolve_human_review(
    request: HumanReviewRequest,
    engine: PayrollEngine = Depends(get_engine),
) -> PayrollCheckResponse:
    """Resume an interrupted thread with the reviewer's verdict."""
    try:
        outcome = await engine.resume(
            request.thread_id,
            action=request.action,
            reviewer=request.reviewer,
            notes=request.reviewer_notes or "",
        )
    except ThreadNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread '{request.thread_id}' not found in checkpointer.",
        ) from exc
    except NotAwaitingReview as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Thread '{request.thread_id}' is not awaiting human review.",
        ) from exc
    except EngineTimeout as exc:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=str(exc)) from exc
    return _to_response(outcome)


@app.get("/graph/state/{thread_id}", tags=["Audit & Debug"])
async def get_graph_state(
    thread_id: str,
    engine: PayrollEngine = Depends(get_engine),
) -> Dict[str, Any]:
    """Inspect a thread's checkpoint without changing it."""
    try:
        return await engine.snapshot(thread_id)
    except ThreadNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No checkpoint found for thread '{thread_id}'.",
        ) from exc
