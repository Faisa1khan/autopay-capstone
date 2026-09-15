"""LangGraph workflow for Payroll & Compliance Anomaly Agent with Human-in-the-Loop Gate.

Architecture:
  START -> validate_statutory -> analyze_anomalies -> [conditional edge]
              |
              +--> [if anomalies] -> human_approval_gate (interrupts for human action) -> END
              +--> [if clean]     -> END

Offline & Deterministic by Design:
  This graph executes statutory computations deterministically via domain tools (app/tools.py).
  An LLM slot-in is documented inside `analyze_anomalies` where an LLM (e.g. GPT-4o, Claude 3.5 Sonnet,
  or Gemini 1.5 Pro) can be plugged in to provide conversational explanations and complex policy triage
  without compromising financial precision.
"""

from typing import TypedDict, List, Optional, Dict, Any, Literal
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import interrupt

from app.models import PayrollInput, AnomalyItem, StatutoryBreakdown
from app.tools import audit_statutory_and_anomalies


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
    EPF compliance (12% baseline), and Income Tax Regime 80C allowances.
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
    """Node 2: Synthesize findings and decide whether human approval is required.
    
    -------------------------------------------------------------------------
    LLM SLOT-IN DOCUMENTATION:
    -------------------------------------------------------------------------
    In a full production cloud environment, an LLM call slots in here:
    
    ```python
    # Example LLM Slot-in:
    # from langchain_openai import ChatOpenAI
    # from langchain_core.prompts import ChatPromptTemplate
    #
    # llm = ChatOpenAI(model="gpt-4o", temperature=0.0)
    # prompt = ChatPromptTemplate.from_template(
    #     "You are an expert Indian payroll compliance officer. Review the statutory breakdown "
    #     "and anomalies: {anomalies}. Explain the legal risk under the ESI Act 1948 and IT Act 1961."
    # )
    # chain = prompt | llm
    # llm_explanation = chain.invoke({"anomalies": state["anomalies"]}).content
    ```
    
    In this minimal runnable slice, we synthesize structured rationale deterministically
    so that tests run 100% offline with zero external API dependencies or latency.
    -------------------------------------------------------------------------
    """
    anomalies = state.get("anomalies", [])
    gross = state.get("gross_pay", 0.0)
    emp_id = state.get("employee_id", "Unknown")
    audit_trail = list(state.get("audit_trail", []))
    
    if not anomalies:
        decision: Literal["approved", "review", "rejected"] = "approved"
        reasoning = (
            f"Payroll draft for employee {emp_id} (Gross: ₹{gross:,.2f}) satisfies all statutory compliance rules. "
            f"ESI deduction, EPF, and Tax Regime rules verified. Auto-approved."
        )
        status: Literal["completed", "paused_at_human_gate"] = "completed"
        audit_trail.append("[analyze_anomalies] No anomalies detected. State marked as approved.")
    else:
        decision = "review"
        critical_count = sum(1 for a in anomalies if a.get("severity") == "CRITICAL")
        warning_count = sum(1 for a in anomalies if a.get("severity") == "WARNING")
        
        reasons_list = [f"- [{a.get('category')}] {a.get('message')}" for a in anomalies]
        reasons_str = "\n".join(reasons_list)
        
        reasoning = (
            f"Flagged {len(anomalies)} compliance issue(s) ({critical_count} CRITICAL, {warning_count} WARNING) "
            f"for employee {emp_id}:\n{reasons_str}\n"
            f"Payroll execution paused. Routed to Human Approval Gate for compliance officer sign-off."
        )
        status = "paused_at_human_gate"
        audit_trail.append(f"[analyze_anomalies] {len(anomalies)} anomalies found. Routing to human_approval_gate.")
        
    return {
        "decision": decision,
        "status": status,
        "reasoning": reasoning,
        "audit_trail": audit_trail,
    }


def human_approval_gate(state: PayrollAgentState) -> Dict[str, Any]:
    """Node 3: Human-in-the-loop Gate using LangGraph native interrupt.
    
    Halts graph execution and checkpoints the entire state in memory/database.
    When a human compliance officer reviews the issue and submits an action
    (approve or reject with notes), the graph resumes from this exact checkpoint.
    """
    anomalies = state.get("anomalies", [])
    emp_id = state.get("employee_id", "Unknown")
    
    # LangGraph native interrupt: pauses execution and returns payload to caller
    interrupt_payload = {
        "action": "human_approval_required",
        "employee_id": emp_id,
        "anomalies_count": len(anomalies),
        "anomalies": anomalies,
        "reasoning": state.get("reasoning"),
    }
    
    # Execution halts here until graph is resumed with Command(resume=...)
    human_verdict = interrupt(interrupt_payload)
    
    # Process the human decision upon resumption
    action = human_verdict.get("action", "approve") if isinstance(human_verdict, dict) else "approve"
    reviewer = human_verdict.get("reviewer", "compliance_admin") if isinstance(human_verdict, dict) else "admin"
    notes = human_verdict.get("reviewer_notes", "") if isinstance(human_verdict, dict) else ""
    
    final_decision: Literal["approved", "review", "rejected"] = "approved" if action == "approve" else "rejected"
    final_status: Literal["completed", "paused_at_human_gate"] = "completed"
    
    audit_trail = list(state.get("audit_trail", []))
    audit_trail.append(
        f"[human_approval_gate] Resumed by {reviewer} with verdict '{final_decision.upper()}'. Note: {notes}"
    )
    
    return {
        "decision": final_decision,
        "status": final_status,
        "reasoning": (
            f"Human Gate Resolution by {reviewer}: {final_decision.upper()}. "
            f"Reviewer Note: {notes or 'Approved compliance override'}"
        ),
        "human_review": {
            "reviewer": reviewer,
            "action": action,
            "notes": notes,
        },
        "audit_trail": audit_trail,
    }


def route_after_analysis(state: PayrollAgentState) -> Literal["human_approval_gate", "__end__"]:
    """Conditional routing edge: Route to human gate if review required, else finish."""
    if state.get("decision") == "review":
        return "human_approval_gate"
    return END


def build_payroll_graph(checkpointer: Optional[MemorySaver] = None):
    """Build and compile the LangGraph Payroll Anomaly StateGraph."""
    workflow = StateGraph(PayrollAgentState)
    
    # Register Nodes
    workflow.add_node("validate_statutory", validate_statutory)
    workflow.add_node("analyze_anomalies", analyze_anomalies)
    workflow.add_node("human_approval_gate", human_approval_gate)
    
    # Define Edge Flow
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
    
    # Default to MemorySaver checkpointer for state preservation and HITL interrupts
    cp = checkpointer if checkpointer is not None else MemorySaver()
    return workflow.compile(checkpointer=cp)


# Shared global graph instance with in-memory checkpointer
global_checkpointer = MemorySaver()
payroll_graph = build_payroll_graph(checkpointer=global_checkpointer)
