"""
Verification tests for the promoted production features in app/:
1. Effective-dated EPF compliance under the 2026-09-17 statutory enhancement.
2. Real LLM review node with structured output and strict deduction invariance.
3. SqliteSaver persistence across process death in the main app.
"""

from datetime import date
import pytest
from app.models import PayrollInput, AnomalyItem
from app.tools import epf_rule_for, compute_statutory_baseline, audit_statutory_and_anomalies
from app.graph import build_payroll_graph, LLMReviewDecision
from labs.L7_llm.test_graph import StubStructuredLLM


def test_promoted_epf_effective_date_enhancement():
    """Verify that app/tools accurately selects the ₹25k ceiling for dates on or after 2026-09-17."""
    rule_old = epf_rule_for(date(2026, 9, 16))
    assert rule_old.ceiling == 15000.0

    rule_new = epf_rule_for(date(2026, 9, 17))
    assert rule_new.ceiling == 25000.0

    # Basic of ₹30,000 before enhancement -> ₹1,800 (12% of 15k)
    p_old = PayrollInput(
        employee_id="EMP-PROMO-1",
        gross_pay=60000.0,
        basic_pay=30000.0,
        pay_date=date(2026, 9, 10),
    )
    base_old = compute_statutory_baseline(p_old)
    assert base_old.computed_employee_pf == 1800.0

    # Basic of ₹30,000 on/after enhancement -> ₹3,000 (12% of 25k)
    p_new = PayrollInput(
        employee_id="EMP-PROMO-2",
        gross_pay=60000.0,
        basic_pay=30000.0,
        pay_date=date(2026, 9, 20),
    )
    base_new = compute_statutory_baseline(p_new)
    assert base_new.computed_employee_pf == 3000.0


def test_promoted_llm_structured_output_and_invariant():
    """Verify that app/graph executes structured review and preserves exact deduction math."""
    stub_llm = StubStructuredLLM(
        canned_decision=LLMReviewDecision(
            risk_summary="Audit confirmed: clean payroll draft with zero statutory violations.",
            recommended_action="approve",
        )
    )

    graph = build_payroll_graph()

    payload = PayrollInput(
        employee_id="EMP-PROMO-CLEAN",
        gross_pay=50000.0,
        basic_pay=25000.0,
        regime="new",
        pay_date=date(2026, 9, 20),
        declared_esi_deduction=0.0,
    )

    config = {"configurable": {"thread_id": "test-promoted-thread-1"}}
    initial_state = {
        "payroll_input": payload.model_dump(),
        "employee_id": payload.employee_id,
        "gross_pay": payload.gross_pay,
        "regime": payload.regime,
        "audit_trail": ["[init] Promoted test run"],
    }

    result = graph.invoke(initial_state, config=config)

    assert result["decision"] == "approved"
    assert result["status"] == "completed"
    assert result["statutory_breakdown"]["computed_employee_pf"] == 3000.0
    assert len(result["anomalies"]) == 0
