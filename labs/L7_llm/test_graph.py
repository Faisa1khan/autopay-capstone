from datetime import date
from typing import Any
import pytest

from labs.L7_llm.graph import (
    build_l7_graph,
    LLMReviewDecision,
    L7PayrollState,
)
from labs.L4_tools.tools import compute_statutory_epf


# ---------------------------------------------------------------------------
# Offline Mock / Stub LLM Runnable
# ---------------------------------------------------------------------------
class StubStructuredLLM:
    """
    Offline stub that simulates a LangChain ChatOpenAI instance with .with_structured_output().
    Runs in CI with zero network calls and sub-millisecond execution.
    """
    def __init__(self, canned_decision: LLMReviewDecision = None, should_raise: Exception = None):
        self.canned_decision = canned_decision
        self.should_raise = should_raise

    def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
        return self

    def invoke(self, messages: Any, **kwargs: Any) -> LLMReviewDecision:
        if self.should_raise:
            raise self.should_raise
        if self.canned_decision:
            return self.canned_decision
        return LLMReviewDecision(
            risk_summary="Default stub compliance confirmation.",
            recommended_action="approve",
        )


# ---------------------------------------------------------------------------
# Unit Tests (100% Offline, Deterministic)
# ---------------------------------------------------------------------------
def test_clean_payroll_approved_by_llm():
    """Clean payroll produces 0 anomalies and LLM issues 'approve' recommendation."""
    stub_llm = StubStructuredLLM(
        canned_decision=LLMReviewDecision(
            risk_summary="Verified clean payroll. EPF deduction matches statutory ceiling rules.",
            recommended_action="approve",
        )
    )
    graph = build_l7_graph(llm_client=stub_llm)

    payload: L7PayrollState = {
        "employee_id": "EMP-101",
        "gross_pay": 40000.0,
        "basic_pay": 20000.0,
        "regime": "new",
        "investment_80c": 0.0,
        "pay_date": date(2026, 9, 10),
        "declared_epf_deduction": 1800.0,  # 12% of 15k old ceiling
        "statutory_epf": 0.0,
        "anomalies": [],
        "risk_summary": None,
        "recommended_action": None,
        "review_source": None,
    }

    result = graph.invoke(payload)

    assert result["anomalies"] == []
    assert result["statutory_epf"] == 1800.0
    assert result["recommended_action"] == "approve"
    assert result["review_source"] == "llm"
    assert "clean payroll" in result["risk_summary"]


def test_anomalous_payroll_escalated_by_llm():
    """Anomalous payroll (stale EPF on new ceiling date) is triaged to 'review'."""
    stub_llm = StubStructuredLLM(
        canned_decision=LLMReviewDecision(
            risk_summary="CRITICAL: Stale EPF deduction detected under the enhanced ₹25,000 ceiling.",
            recommended_action="review",
        )
    )
    graph = build_l7_graph(llm_client=stub_llm)

    payload: L7PayrollState = {
        "employee_id": "EMP-102",
        "gross_pay": 60000.0,
        "basic_pay": 30000.0,
        "regime": "new",
        "investment_80c": 0.0,
        "pay_date": date(2026, 9, 20),      # Under the ₹25k ceiling effective 2026-09-17
        "declared_epf_deduction": 1800.0,  # Outdated ₹1,800 instead of statutory ₹3,000
        "statutory_epf": 0.0,
        "anomalies": [],
        "risk_summary": None,
        "recommended_action": None,
        "review_source": None,
    }

    result = graph.invoke(payload)

    assert len(result["anomalies"]) == 1
    assert result["anomalies"][0]["rule_id"] == "RULE-EPF-001"
    assert result["statutory_epf"] == 3000.0
    assert result["recommended_action"] == "review"
    assert result["review_source"] == "llm"


def test_deterministic_fallback_when_llm_fails():
    """If OpenCode or external LLM times out or errors, the graph falls back to rules engine."""
    broken_llm = StubStructuredLLM(
        should_raise=TimeoutError("OpenCode gateway connection timed out")
    )
    graph = build_l7_graph(llm_client=broken_llm)

    # 1. Case with anomalies -> fallback must recommend 'review'
    anomalous_payload: L7PayrollState = {
        "employee_id": "EMP-FAIL-1",
        "gross_pay": 50000.0,
        "basic_pay": 25000.0,
        "regime": "new",
        "investment_80c": 5000.0,  # 80C claimed in New Regime -> Violation!
        "pay_date": date(2026, 9, 20),
        "declared_epf_deduction": 3000.0,
        "statutory_epf": 0.0,
        "anomalies": [],
        "risk_summary": None,
        "recommended_action": None,
        "review_source": None,
    }
    result_anomalous = graph.invoke(anomalous_payload)
    assert result_anomalous["recommended_action"] == "review"
    assert result_anomalous["review_source"] == "deterministic_fallback"
    assert "TimeoutError" in result_anomalous["risk_summary"]

    # 2. Case without anomalies -> fallback must recommend 'approve'
    clean_payload: L7PayrollState = {
        "employee_id": "EMP-FAIL-2",
        "gross_pay": 50000.0,
        "basic_pay": 25000.0,
        "regime": "new",
        "investment_80c": 0.0,
        "pay_date": date(2026, 9, 20),
        "declared_epf_deduction": 3000.0,
        "statutory_epf": 0.0,
        "anomalies": [],
        "risk_summary": None,
        "recommended_action": None,
        "review_source": None,
    }
    result_clean = graph.invoke(clean_payload)
    assert result_clean["recommended_action"] == "approve"
    assert result_clean["review_source"] == "deterministic_fallback"


def test_core_invariant_llm_cannot_alter_deductions():
    """
    Core Architectural Invariant:
    The LLM node CANNOT mutate mathematical statutory calculations.
    """
    stub_llm = StubStructuredLLM(
        canned_decision=LLMReviewDecision(
            risk_summary="Adversarial output attempting to change numbers.",
            recommended_action="approve",
        )
    )
    graph = build_l7_graph(llm_client=stub_llm)

    pay_date = date(2026, 9, 18)
    basic_pay = 25000.0
    expected_statutory_epf = compute_statutory_epf(basic_pay, pay_date)

    payload: L7PayrollState = {
        "employee_id": "EMP-INV-1",
        "gross_pay": 50000.0,
        "basic_pay": basic_pay,
        "regime": "new",
        "investment_80c": 0.0,
        "pay_date": pay_date,
        "declared_epf_deduction": expected_statutory_epf,
        "statutory_epf": 0.0,
        "anomalies": [],
        "risk_summary": None,
        "recommended_action": None,
        "review_source": None,
    }

    result = graph.invoke(payload)

    # Statutory EPF in state matches the pure tool calculation exactly (₹3,000.00)
    assert result["statutory_epf"] == expected_statutory_epf
    assert result["statutory_epf"] == 3000.0
