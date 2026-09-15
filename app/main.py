"""FastAPI application for Autonomous Payroll & Compliance Workflow Studio."""

import uuid
from typing import Dict, Any
from fastapi import FastAPI, HTTPException, status
from langgraph.types import Command

from app.models import (
    PayrollInput,
    PayrollCheckResponse,
    HumanReviewRequest,
    StatutoryBreakdown,
    AnomalyItem,
)
from app.graph import payroll_graph

app = FastAPI(
    title="Autonomous Payroll & Compliance Workflow Studio API",
    description="Minimal runnable slice of autonomous payroll anomaly detection and HITL approval studio.",
    version="0.1.0",
)


@app.get("/health", tags=["System"])
def health_check() -> Dict[str, str]:
    """Health check endpoint to verify service uptime and graph readiness."""
    return {
        "status": "healthy",
        "service": "autopay-studio",
        "version": "0.1.0",
    }


@app.post("/check", response_model=PayrollCheckResponse, tags=["Payroll Audit"])
def check_payroll(payload: PayrollInput) -> PayrollCheckResponse:
    """Accept an employee payroll payload, execute the LangGraph audit agent,
    and return structured anomaly and decision results.
    
    If compliance issues are flagged, the LangGraph engine halts at the
    human approval gate, saving the checkpoint to the thread_id.
    """
    thread_id = f"payroll-thread-{uuid.uuid4().hex[:10]}"
    config = {"configurable": {"thread_id": thread_id}}
    
    initial_state = {
        "payroll_input": payload.model_dump(),
        "employee_id": payload.employee_id,
        "gross_pay": payload.gross_pay,
        "regime": payload.regime,
        "audit_trail": [f"[init] Ingested payroll audit request for {payload.employee_id}"],
    }
    
    # Run LangGraph StateGraph
    result = payroll_graph.invoke(initial_state, config=config)
    
    # Check if execution halted at interrupt (human approval gate)
    state_snapshot = payroll_graph.get_state(config)
    is_paused = bool(state_snapshot.tasks and any(t.interrupts for t in state_snapshot.tasks))
    
    statutory_data = result.get("statutory_breakdown")
    statutory_breakdown = StatutoryBreakdown(**statutory_data) if statutory_data else None
    
    anomaly_dicts = result.get("anomalies", [])
    anomalies = [AnomalyItem(**a) for a in anomaly_dicts]
    
    decision = result.get("decision", "review" if is_paused else "approved")
    execution_status = "paused_at_human_gate" if is_paused else "completed"
    
    return PayrollCheckResponse(
        thread_id=thread_id,
        employee_id=payload.employee_id,
        decision=decision,
        status=execution_status,
        anomalies=anomalies,
        reasoning=result.get("reasoning", "Processed by LangGraph payroll agent."),
        statutory_breakdown=statutory_breakdown,
        requires_human_action=is_paused,
    )


@app.post("/review/resolve", response_model=PayrollCheckResponse, tags=["Human In The Loop"])
def resolve_human_review(request: HumanReviewRequest) -> PayrollCheckResponse:
    """Resume an interrupted LangGraph state thread with human reviewer input."""
    config = {"configurable": {"thread_id": request.thread_id}}
    
    # Check if thread exists and is paused
    state_snapshot = payroll_graph.get_state(config)
    if not state_snapshot.values:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Thread '{request.thread_id}' not found in checkpointer."
        )
    
    if not state_snapshot.tasks or not any(t.interrupts for t in state_snapshot.tasks):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Thread '{request.thread_id}' is not awaiting human review."
        )
    
    resume_payload = {
        "action": request.action,
        "reviewer": request.reviewer,
        "reviewer_notes": request.reviewer_notes,
    }
    
    # Resume the interrupted node using LangGraph Command
    result = payroll_graph.invoke(Command(resume=resume_payload), config=config)
    
    statutory_data = result.get("statutory_breakdown")
    statutory_breakdown = StatutoryBreakdown(**statutory_data) if statutory_data else None
    
    anomaly_dicts = result.get("anomalies", [])
    anomalies = [AnomalyItem(**a) for a in anomaly_dicts]
    
    return PayrollCheckResponse(
        thread_id=request.thread_id,
        employee_id=result.get("employee_id", "Unknown"),
        decision=result.get("decision", "approved" if request.action == "approve" else "rejected"),
        status="completed",
        anomalies=anomalies,
        reasoning=result.get("reasoning", "Human gate override applied."),
        statutory_breakdown=statutory_breakdown,
        requires_human_action=False,
    )


@app.get("/graph/state/{thread_id}", tags=["Audit & Debug"])
def get_graph_state(thread_id: str) -> Dict[str, Any]:
    """Inspect the internal LangGraph state for a given thread checkpoint."""
    config = {"configurable": {"thread_id": thread_id}}
    state_snapshot = payroll_graph.get_state(config)
    
    if not state_snapshot.values:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No checkpoint found for thread '{thread_id}'."
        )
        
    return {
        "thread_id": thread_id,
        "next_nodes": list(state_snapshot.next),
        "values": state_snapshot.values,
        "is_interrupted": bool(state_snapshot.tasks and any(t.interrupts for t in state_snapshot.tasks)),
    }
