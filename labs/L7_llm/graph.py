import os
from datetime import date
from typing import TypedDict, Optional, Literal, Any, Callable
from pydantic import BaseModel, Field
from dotenv import load_dotenv

# Load local .env
load_dotenv()

from langchain_core.messages import SystemMessage, HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, START, END

from labs.L4_tools.tools import (
    PayrollInput,
    compute_statutory_epf,
    check_epf_compliance,
    check_80c_regime_compliance,
)


# ---------------------------------------------------------------------------
# 1. Pydantic Structured Output Contract
# ---------------------------------------------------------------------------
class LLMReviewDecision(BaseModel):
    risk_summary: str = Field(
        description="Concise, audit-grade explanation of statutory compliance risks or clean payroll confirmation"
    )
    recommended_action: Literal["approve", "review"] = Field(
        description="'approve' if fully compliant; 'review' if statutory anomalies require human sign-off"
    )


# ---------------------------------------------------------------------------
# 2. Graph State Schema
# ---------------------------------------------------------------------------
class L7PayrollState(TypedDict):
    employee_id: str
    gross_pay: float
    basic_pay: Optional[float]
    regime: Literal["old", "new"]
    investment_80c: float
    pay_date: date
    declared_epf_deduction: Optional[float]

    # Deterministic domain outputs (from L4 tools) - THE INVARIANT: LLM CANNOT MUTATE THESE
    statutory_epf: float
    anomalies: list[dict]

    # LLM review outputs (triage and explanation only)
    risk_summary: Optional[str]
    recommended_action: Optional[Literal["approve", "review"]]
    review_source: Optional[Literal["llm", "deterministic_fallback", "stub"]]


# ---------------------------------------------------------------------------
# 3. Node 1: Deterministic Statutory Engine (Pure L4 Tools)
# ---------------------------------------------------------------------------
def validate_statutory_node(state: L7PayrollState) -> dict:
    """
    Computes exact statutory numbers and checks compliance using closed-form rules.
    This runs BEFORE the LLM and establishes the immutable mathematical ground truth.
    """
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
# 4. Node 2: OpenCode DeepSeek-Flash LLM Review Node
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """You are an autonomous payroll compliance auditor.
You analyze payroll draft details and deterministic statutory engine findings.

NON-NEGOTIABLE INVARIANTS:
1. You explain, contextualize, and triage compliance risks.
2. You NEVER compute, adjust, or alter statutory deduction numbers.
3. You must base your assessment strictly on the provided calculation outputs and statutory anomalies.
4. Return recommended_action='approve' only when there are zero compliance anomalies.
5. Return recommended_action='review' whenever anomalies or conflicts are flagged.
6. Provide output strictly in JSON with fields 'risk_summary' and 'recommended_action'.
"""


def _load_opencode_deepseek_llm() -> ChatOpenAI:
    """Initializes OpenCode DeepSeek-Flash client using OPENCODE_API_KEY."""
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

    return ChatOpenAI(
        base_url="https://opencode.ai/zen/go/v1",
        api_key=opencode_key or "sk-dummy",
        model="deepseek-flash",
        temperature=0,
        timeout=15.0,
        default_headers={"x-opencode-session": "autopay-capstone-l7"},
    )


def create_llm_review_node(
    llm_client: Optional[Any] = None,
) -> Callable[[L7PayrollState], dict]:
    """
    Factory creating the LLM review node.
    Supports dependency injection of a stub/mock client for offline testing.
    """
    def llm_compliance_review(state: L7PayrollState) -> dict:
        client = llm_client if llm_client is not None else _load_opencode_deepseek_llm()

        human_prompt = f"""Evaluate payroll compliance for:
Employee ID: {state['employee_id']}
Gross Pay: ₹{state['gross_pay']:.2f}
Basic Pay: ₹{state.get('basic_pay', 0.0):.2f}
Tax Regime: {state['regime']}
80C Investment Claimed: ₹{state['investment_80c']:.2f}
Pay Date: {state['pay_date']}
Declared EPF Deduction: ₹{state.get('declared_epf_deduction') or 0.0:.2f}
Computed Statutory EPF (Deterministic): ₹{state['statutory_epf']:.2f}

Deterministic Anomalies Flagged ({len(state['anomalies'])}):
{state['anomalies']}

Assess the compliance risk and return JSON conforming to the schema.
"""

        messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(content=human_prompt),
        ]

        try:
            # Bind structured output schema (JSON mode compatible with OpenCode DeepSeek-Flash)
            try:
                structured_runnable = client.with_structured_output(
                    LLMReviewDecision, method="json_mode"
                )
            except TypeError:
                # Stub runnables in tests might not accept method parameter
                structured_runnable = client.with_structured_output(LLMReviewDecision)

            decision: LLMReviewDecision = structured_runnable.invoke(messages)

            return {
                "risk_summary": decision.risk_summary,
                "recommended_action": decision.recommended_action,
                "review_source": "llm",
            }
        except Exception as exc:
            # DETERMINISTIC FALLBACK: Zero downtime if model unreachable or malformed output
            has_anomalies = len(state["anomalies"]) > 0
            fallback_action: Literal["approve", "review"] = (
                "review" if has_anomalies else "approve"
            )
            fallback_summary = (
                f"Deterministic fallback triage: {len(state['anomalies'])} anomaly(s) flagged "
                f"(LLM error: {type(exc).__name__})."
                if has_anomalies
                else "Deterministic fallback triage: Clean payroll verified by rules engine (LLM unreachable)."
            )

            return {
                "risk_summary": fallback_summary,
                "recommended_action": fallback_action,
                "review_source": "deterministic_fallback",
            }

    return llm_compliance_review


# ---------------------------------------------------------------------------
# 5. Graph Assembly
# ---------------------------------------------------------------------------
def build_l7_graph(llm_client: Optional[Any] = None) -> Any:
    """Builds and compiles the L7 payroll graph with deterministic tools + LLM review node."""
    builder = StateGraph(L7PayrollState)

    builder.add_node("validate_statutory", validate_statutory_node)
    builder.add_node("llm_review", create_llm_review_node(llm_client))

    builder.add_edge(START, "validate_statutory")
    builder.add_edge("validate_statutory", "llm_review")
    builder.add_edge("llm_review", END)

    return builder.compile()
