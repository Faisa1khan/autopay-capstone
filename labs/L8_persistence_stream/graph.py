import os
import sqlite3
from datetime import date
from typing import TypedDict, Optional, Literal, Any, Callable
from pydantic import BaseModel, Field

from langchain_core.messages import SystemMessage, HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt, Command
from langgraph.checkpoint.sqlite import SqliteSaver

from labs.L4_tools.tools import (
    PayrollInput,
    compute_statutory_epf,
    check_epf_compliance,
    check_80c_regime_compliance,
)
from labs.L7_llm.graph import LLMReviewDecision, create_llm_review_node


# ---------------------------------------------------------------------------
# 1. State Schema
# ---------------------------------------------------------------------------
class L8PayrollState(TypedDict):
    employee_id: str
    gross_pay: float
    basic_pay: Optional[float]
    regime: Literal["old", "new"]
    investment_80c: float
    pay_date: date
    declared_epf_deduction: Optional[float]

    # Deterministic domain outputs (from L4 tools)
    statutory_epf: float
    anomalies: list[dict]

    # LLM review outputs (from L7 node)
    risk_summary: Optional[str]
    recommended_action: Optional[Literal["approve", "review"]]
    review_source: Optional[Literal["llm", "deterministic_fallback", "stub"]]

    # Human-in-the-loop audit fields (from L6 gate)
    human_decision: Optional[str]
    reviewer: Optional[str]
    reviewer_notes: Optional[str]


# ---------------------------------------------------------------------------
# 2. Node 1: Deterministic Statutory Engine
# ---------------------------------------------------------------------------
def validate_statutory_node(state: L8PayrollState) -> dict:
    effective_basic = (
        state["basic_pay"]
        if state.get("basic_pay") is not None
        else (state["gross_pay"] * 0.5)
    )
    computed_epf = compute_statutory_epf(effective_basic, state["pay_date"])

    payroll_input = PayrollInput(
        employee_id=state["employee_id"],
        gross_pay=state["gross_pay"],
        basic_pay=state.get("basic_pay"),
        regime=state["regime"],
        investment_80c=state.get("investment_80c", 0.0),
        pay_date=state["pay_date"],
        declared_epf_deduction=state.get("declared_epf_deduction"),
    )

    anomalies: list[dict] = []
    epf_anomaly = check_epf_compliance(payroll_input)
    if epf_anomaly:
        anomalies.append(epf_anomaly.model_dump())

    tax_anomaly = check_80c_regime_compliance(payroll_input)
    if tax_anomaly:
        anomalies.append(tax_anomaly.model_dump())

    return {
        "statutory_epf": computed_epf,
        "anomalies": anomalies,
    }


# ---------------------------------------------------------------------------
# 3. Node 3: Human Approval Gate (HITL with interrupt)
# ---------------------------------------------------------------------------
def human_approval_gate_node(state: L8PayrollState) -> dict:
    """
    Pauses execution via interrupt() and surfaces the anomaly payload to reviewer.
    On resume with Command(resume=...), records the human verdict.
    """
    human_verdict = interrupt({
        "reason": "Statutory anomaly flagged during payroll evaluation. Human review required.",
        "employee_id": state["employee_id"],
        "anomalies": state["anomalies"],
        "risk_summary": state.get("risk_summary", ""),
        "statutory_epf": state["statutory_epf"],
    })

    # Resumed run: parse the human verdict payload
    return {
        "human_decision": human_verdict.get("action", "unknown"),
        "reviewer": human_verdict.get("reviewer", "anonymous"),
        "reviewer_notes": human_verdict.get("notes", ""),
    }


# ---------------------------------------------------------------------------
# 4. Routing Logic
# ---------------------------------------------------------------------------
def route_after_llm_review(state: L8PayrollState) -> str:
    """
    Routes to human_approval_gate if recommended_action is 'review' or anomalies exist;
    otherwise routes directly to END.
    """
    if state.get("recommended_action") == "review" or len(state.get("anomalies", [])) > 0:
        return "human_approval_gate"
    return END


# ---------------------------------------------------------------------------
# 5. Graph Assembly with SqliteSaver Checkpointing
# ---------------------------------------------------------------------------
def build_l8_graph(checkpointer: Any, llm_client: Optional[Any] = None) -> Any:
    """
    Builds the L8 graph compiled with a persistence checkpointer (such as SqliteSaver).
    """
    builder = StateGraph(L8PayrollState)

    builder.add_node("validate_statutory", validate_statutory_node)
    builder.add_node("llm_review", create_llm_review_node(llm_client))
    builder.add_node("human_approval_gate", human_approval_gate_node)

    builder.add_edge(START, "validate_statutory")
    builder.add_edge("validate_statutory", "llm_review")
    
    # Conditional edge routing to human review or auto-approval
    builder.add_conditional_edges(
        "llm_review",
        route_after_llm_review,
        {
            "human_approval_gate": "human_approval_gate",
            END: END,
        }
    )
    builder.add_edge("human_approval_gate", END)

    return builder.compile(checkpointer=checkpointer)
