"""LangGraph workflow for Payroll & Compliance Anomaly Agent with Human-in-the-Loop Gate.

Architecture:
  START -> validate_statutory -> analyze_anomalies -> [conditional edge]
              |
              +--> [if anomalies] -> human_approval_gate (interrupts for human action) -> END
              +--> [if clean]     -> END

Offline & Deterministic by Design:
  This graph executes statutory computations deterministically via domain tools (app/tools.py).
  OpenCode DeepSeek-Flash is integrated in `analyze_anomalies` to provide audit explanations
  and triage recommendations via structured Pydantic output, with a deterministic fallback.
  State persistence across process restarts is provided by SqliteSaver.
"""

import os
import sqlite3
from typing import TypedDict, List, Optional, Dict, Any, Literal
from pydantic import BaseModel, Field
from dotenv import load_dotenv

# Load local .env if present
load_dotenv()

from langchain_core.messages import SystemMessage, HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import interrupt

from app.models import PayrollInput, AnomalyItem, StatutoryBreakdown
from app.tools import audit_statutory_and_anomalies


# ---------------------------------------------------------------------------
# Structured Output Contract for LLM Review
# ---------------------------------------------------------------------------
class LLMReviewDecision(BaseModel):
    risk_summary: str = Field(
        description="Concise, audit-grade explanation of statutory compliance risks or clean payroll confirmation"
    )
    recommended_action: Literal["approve", "review"] = Field(
        description="'approve' if fully compliant; 'review' if statutory anomalies require human sign-off"
    )


def _load_opencode_llm() -> Optional[ChatOpenAI]:
    """Initializes OpenCode DeepSeek-Flash client if credentials exist."""
    opencode_key = os.environ.get("OPENCODE_API_KEY")
    if not opencode_key:
        hermes_env = "/home/ubuntu/.hermes/.env"
        if os.path.exists(hermes_env):
            with open(hermes_env) as f:
                for line in f:
                    if "=" in line and not line.startswith("#"):
                        k, v = line.strip().split("=", 1)
                        if k == "OPENCODE_API_KEY":
                            opencode_key = v
                            break

    if not opencode_key:
        return None

    return ChatOpenAI(
        base_url="https://opencode.ai/zen/go/v1",
        api_key=opencode_key,
        model="deepseek-flash",
        temperature=0,
        timeout=15.0,
        default_headers={"x-opencode-session": "autopay-capstone-studio"},
    )


class PayrollAgentState(TypedDict, total=False):
    """LangGraph state schema for payroll compliance agent."""
    # Input payload
    payroll_input: Dict[str, Any]
    employee_id: str
    gross_pay: float
    regime: str
    
    # Statutory computation outputs
    statutory_breakdown: Optional[Dict[str, Any]]
    
    # Anomaly detection results
    anomalies: List[Dict[str, Any]]
    
    # Decision and reasoning
    decision: Literal["approved", "review", "rejected"]
    status: Literal["completed", "paused_at_human_gate"]
    reasoning: str
    
    # Human in the loop audit metadata
    human_review: Optional[Dict[str, Any]]
    audit_trail: List[str]


def validate_statutory(state: PayrollAgentState) -> Dict[str, Any]:
    """Node 1: Execute deterministic statutory compliance rules.
    
    Calculates ESI applicability (₹21,000 ceiling, 0.75% rate),
    effective-dated EPF compliance (12% baseline), and Income Tax Regime 80C allowances.
    """
    payroll_dict = state.get("payroll_input", {})
    payroll_obj = PayrollInput(**payroll_dict)
    
    baseline, anomalies = audit_statutory_and_anomalies(payroll_obj)
    
    audit_entry = f"[validate_statutory] Audited employee {payroll_obj.employee_id}: {len(anomalies)} anomalies identified."
    audit_trail = list(state.get("audit_trail", []))
    audit_trail.append(audit_entry)
    
    return {
        "statutory_breakdown": baseline.model_dump(),
        "anomalies": [a.model_dump() for a in anomalies],
        "audit_trail": audit_trail,
    }


def analyze_anomalies(state: PayrollAgentState) -> Dict[str, Any]:
    """Node 2: Synthesize findings with DeepSeek-Flash and decide routing.
    
    Uses structured output with Pydantic contract (LLMReviewDecision).
    Enforces invariant: LLM only explains and triages; deterministic L4 tools compute math.
    Falls back gracefully to deterministic rule synthesis when offline.
    """
    anomalies = state.get("anomalies", [])
    gross = state.get("gross_pay", 0.0)
    emp_id = state.get("employee_id", "Unknown")
    audit_trail = list(state.get("audit_trail", []))
    
    llm = _load_opencode_llm()
    decision: Literal["approved", "review", "rejected"] = "review" if anomalies else "approved"
    status: Literal["completed", "paused_at_human_gate"] = "paused_at_human_gate" if anomalies else "completed"
    reasoning: Optional[str] = None

    if llm is not None:
        try:
            structured = llm.with_structured_output(LLMReviewDecision, method="json_mode")
            human_prompt = (
                f"Evaluate payroll compliance for employee {emp_id}:\n"
                f"Gross Pay: ₹{gross:,.2f}\n"
                f"Statutory Anomalies Detected: {len(anomalies)}\n"
                f"Details: {anomalies}\n"
                f"Provide concise audit explanation and recommended_action ('approve' or 'review')."
            )
            res: LLMReviewDecision = structured.invoke([
                SystemMessage(content=(
                    "You are an expert payroll compliance auditor. "
                    "Analyze statutory findings. Explain legal risks under Indian labor & tax laws. "
                    "You NEVER calculate or alter deduction numbers."
                )),
                HumanMessage(content=human_prompt)
            ])
            reasoning = res.risk_summary
            if anomalies:
                decision = "review"
                status = "paused_at_human_gate"
            else:
                decision = "approved" if res.recommended_action == "approve" else "review"
                status = "completed" if decision == "approved" else "paused_at_human_gate"
            audit_trail.append(f"[analyze_anomalies] Evaluated by DeepSeek-Flash: action={decision}")
        except Exception as exc:
            audit_trail.append(f"[analyze_anomalies] LLM fallback active ({type(exc).__name__})")

    if not reasoning:
        # Deterministic fallback (runs in CI and offline test mode)
        if not anomalies:
            reasoning = (
                f"Payroll draft for employee {emp_id} (Gross: ₹{gross:,.2f}) satisfies all statutory compliance rules. "
                f"ESI deduction, EPF, and Tax Regime rules verified. Auto-approved."
            )
            audit_trail.append("[analyze_anomalies] No anomalies detected. State marked as approved.")
        else:
            critical_count = sum(1 for a in anomalies if a.get("severity") == "CRITICAL")
            warning_count = sum(1 for a in anomalies if a.get("severity") == "WARNING")
            
            reasons_list = [f"- [{a.get('category')}] {a.get('message')}" for a in anomalies]
            reasons_str = "\n".join(reasons_list)
            
            reasoning = (
                f"Flagged {len(anomalies)} compliance issue(s) ({critical_count} CRITICAL, {warning_count} WARNING) "
                f"for employee {emp_id}:\n{reasons_str}\n"
                f"Payroll execution paused. Routed to Human Approval Gate for compliance officer sign-off."
            )
            audit_trail.append(f"[analyze_anomalies] {len(anomalies)} anomalies found. Routing to human_approval_gate.")
        
    return {
        "decision": decision,
        "status": status,
        "reasoning": reasoning,
        "audit_trail": audit_trail,
    }


def human_approval_gate(state: PayrollAgentState) -> Dict[str, Any]:
    """Node 3: Human-in-the-loop Gate using LangGraph native interrupt.
    
    Halts graph execution and checkpoints the entire state into SqliteSaver.
    When a human compliance officer reviews the issue and submits an action
    (approve or reject with notes), the graph resumes from this exact checkpoint.
    """
    anomalies = state.get("anomalies", [])
    emp_id = state.get("employee_id", "Unknown")
    
    interrupt_payload = {
        "action": "human_approval_required",
        "employee_id": emp_id,
        "anomalies_count": len(anomalies),
        "anomalies": anomalies,
        "reasoning": state.get("reasoning"),
    }
    
    human_verdict = interrupt(interrupt_payload)
    
    action = human_verdict.get("action", "approve") if isinstance(human_verdict, dict) else "approve"
    reviewer = human_verdict.get("reviewer", "compliance_admin") if isinstance(human_verdict, dict) else "admin"
    notes = human_verdict.get("reviewer_notes", "") if isinstance(human_verdict, dict) else ""
    
    final_decision: Literal["approved", "review", "rejected"] = "approved" if action == "approve" else "rejected"
    final_status: Literal["completed", "paused_at_human_gate"] = "completed"
    
    audit_trail = list(state.get("audit_trail", []))
    audit_trail.append(
        f"[human_approval_gate] Human review completed by '{reviewer}'. Action: {action.upper()}. Notes: {notes or 'None'}"
    )
    
    prior_reasoning = state.get("reasoning", "")
    override_reasoning = (
        f"{prior_reasoning}\n\n[Human Review Resolution]: Manually {final_decision.upper()} by {reviewer}. "
        f"Reviewer Rationale: {notes or 'Approved under policy override.'}"
    )
    
    return {
        "decision": final_decision,
        "status": final_status,
        "reasoning": override_reasoning,
        "human_review": {
            "action": action,
            "reviewer": reviewer,
            "reviewer_notes": notes,
        },
        "audit_trail": audit_trail,
    }


def route_after_analysis(state: PayrollAgentState) -> Literal["human_approval_gate", "__end__"]:
    """Conditional routing edge: Route to human gate if review required, else finish."""
    if state.get("decision") == "review" or len(state.get("anomalies", [])) > 0:
        return "human_approval_gate"
    return END


def build_payroll_graph(checkpointer: Optional[Any] = None):
    """Build and compile the LangGraph Payroll Anomaly StateGraph."""
    workflow = StateGraph(PayrollAgentState)
    
    workflow.add_node("validate_statutory", validate_statutory)
    workflow.add_node("analyze_anomalies", analyze_anomalies)
    workflow.add_node("human_approval_gate", human_approval_gate)
    
    workflow.add_edge(START, "validate_statutory")
    workflow.add_edge("validate_statutory", "analyze_anomalies")
    workflow.add_conditional_edges(
        "analyze_anomalies",
        route_after_analysis,
        {
            "human_approval_gate": "human_approval_gate",
            END: END,
        }
    )
    workflow.add_edge("human_approval_gate", END)
    
    # Default to SqliteSaver checkpointer for state preservation and HITL interrupts
    if checkpointer is not None:
        cp = checkpointer
    else:
        os.makedirs("data", exist_ok=True)
        conn = sqlite3.connect("data/payroll_checkpoints.db", check_same_thread=False)
        cp = SqliteSaver(conn)

    return workflow.compile(checkpointer=cp)


# Shared global graph instance with persistent SQLite checkpointer
os.makedirs("data", exist_ok=True)
_default_db_conn = sqlite3.connect("data/payroll_checkpoints.db", check_same_thread=False)
global_checkpointer = SqliteSaver(_default_db_conn)
payroll_graph = build_payroll_graph(checkpointer=global_checkpointer)
