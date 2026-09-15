"""Automated correctness evaluations for statutory compliance and LangGraph agent.

Validates:
1. Statutory ESI ceiling: Gross <= 21,000 INR incurs 0.75% deduction; Gross > 21,000 INR is exempt.
2. Tax Regime 115BAC compliance: Old regime allows 80C up to ₹12.5k/mo; New regime disallows 80C.
3. LangGraph human-in-the-loop state machine: Interruption on anomalies and clean resumption via checkpointer.
4. Comprehensive gold dataset evaluation for zero-error payroll compliance.
"""

import pytest
from langgraph.types import Command
from langgraph.checkpoint.memory import MemorySaver

from app.models import PayrollInput
from app.tools import (
    compute_statutory_baseline,
    audit_statutory_and_anomalies,
    ESI_WAGE_CEILING,
    MONTHLY_80C_CEILING,
)
from app.graph import build_payroll_graph


# ============================================================================
# 1. Statutory ESI Baseline & Anomaly Rule Tests
# ============================================================================

def test_esi_below_ceiling_computed_correctly():
    """Employees earning <= 21,000 INR must have ESI computed at exact 0.75% rate."""
    gross = 20000.0
    payload = PayrollInput(
        employee_id="EMP-ESI-01",
        gross_pay=gross,
        esi_eligible=True,
        regime="new",
        declared_esi_deduction=150.0,  # 20,000 * 0.0075 = 150.00
    )
    
    baseline, anomalies = audit_statutory_and_anomalies(payload)
    
    assert baseline.esi_applicable is True
    assert baseline.computed_employee_esi == 150.0
    assert baseline.computed_employer_esi == 650.0  # 20,000 * 0.0325 = 650.00
    assert len(anomalies) == 0, f"Expected 0 anomalies, found: {anomalies}"


def test_esi_above_ceiling_is_exempt():
    """Employees earning > 21,000 INR must be exempt from ESI (0.0 INR)."""
    gross = 45000.0
    payload = PayrollInput(
        employee_id="EMP-ESI-02",
        gross_pay=gross,
        esi_eligible=True,
        regime="new",
        declared_esi_deduction=0.0,
    )
    
    baseline, anomalies = audit_statutory_and_anomalies(payload)
    
    assert baseline.esi_applicable is False
    assert baseline.computed_employee_esi == 0.0
    assert baseline.computed_employer_esi == 0.0
    assert len(anomalies) == 0


def test_esi_above_ceiling_with_improper_deduction_triggers_anomaly():
    """If ESI is deducted for employee earning > 21,000 INR, flag RULE-ESI-001."""
    gross = 30000.0
    payload = PayrollInput(
        employee_id="EMP-ESI-03",
        gross_pay=gross,
        esi_eligible=True,
        regime="new",
        declared_esi_deduction=225.0,  # Improperly deducted 0.75% on 30k
    )
    
    baseline, anomalies = audit_statutory_and_anomalies(payload)
    
    assert baseline.esi_applicable is False
    assert any(a.rule_id == "RULE-ESI-001" and a.severity == "CRITICAL" for a in anomalies)


def test_esi_under_ceiling_missing_deduction_triggers_anomaly():
    """If employee gross <= 21,000 INR has 0 ESI deducted, flag RULE-ESI-002."""
    gross = 18000.0
    payload = PayrollInput(
        employee_id="EMP-ESI-04",
        gross_pay=gross,
        esi_eligible=True,
        regime="new",
        declared_esi_deduction=0.0,
    )
    
    baseline, anomalies = audit_statutory_and_anomalies(payload)
    
    assert baseline.esi_applicable is True
    assert any(a.rule_id == "RULE-ESI-002" and a.severity == "CRITICAL" for a in anomalies)


# ============================================================================
# 2. Tax Regime 115BAC (Old vs. New) & Section 80C Deduction Tests
# ============================================================================

def test_old_regime_allows_80c_within_cap():
    """Under Old Regime, 80C claims <= ₹12,500/mo (₹1.5L/yr) are approved."""
    payload = PayrollInput(
        employee_id="EMP-TAX-01",
        gross_pay=60000.0,
        regime="old",
        investment_80c=10000.0,  # within 12,500/mo cap
    )
    
    baseline, anomalies = audit_statutory_and_anomalies(payload)
    
    assert baseline.regime == "old"
    assert baseline.allowable_80c_monthly == 10000.0
    assert len(anomalies) == 0


def test_new_regime_disallows_80c_and_flags_anomaly():
    """Under New Regime (Sec 115BAC), claiming 80C triggers RULE-TAX-001."""
    payload = PayrollInput(
        employee_id="EMP-TAX-02",
        gross_pay=60000.0,
        regime="new",
        investment_80c=10000.0,  # Disallowed in New Regime
    )
    
    baseline, anomalies = audit_statutory_and_anomalies(payload)
    
    assert baseline.regime == "new"
    assert baseline.allowable_80c_monthly == 0.0
    tax_anomalies = [a for a in anomalies if a.rule_id == "RULE-TAX-001"]
    assert len(tax_anomalies) == 1
    assert tax_anomalies[0].severity == "CRITICAL"


def test_old_regime_80c_exceeding_monthly_cap():
    """Under Old Regime, 80C claims > ₹12,500/mo are capped and flagged with warning."""
    payload = PayrollInput(
        employee_id="EMP-TAX-03",
        gross_pay=80000.0,
        regime="old",
        investment_80c=20000.0,  # Exceeds 12,500/mo
    )
    
    baseline, anomalies = audit_statutory_and_anomalies(payload)
    
    assert baseline.allowable_80c_monthly == 12500.0
    assert any(a.rule_id == "RULE-TAX-002" for a in anomalies)


# ============================================================================
# 3. Sanity and Edge Cases (Negative Net Pay, Variance)
# ============================================================================

def test_negative_net_pay_flagged_as_critical():
    """Excessive deductions reducing net pay to zero/negative must be blocked."""
    payload = PayrollInput(
        employee_id="EMP-SAN-01",
        gross_pay=30000.0,
        regime="new",
        declared_tds=25000.0,
        custom_deductions={"Loan Recovery": 10000.0},
    )
    
    _, anomalies = audit_statutory_and_anomalies(payload)
    
    assert any(a.rule_id == "RULE-SANITY-001" and a.severity == "CRITICAL" for a in anomalies)


# ============================================================================
# 4. LangGraph State Machine & Human-in-the-Loop Interrupt / Checkpointer Tests
# ============================================================================

def test_clean_payroll_auto_approves_in_langgraph():
    """A clean payroll runs to completion without hitting the human gate."""
    test_checkpointer = MemorySaver()
    graph = build_payroll_graph(checkpointer=test_checkpointer)
    
    config = {"configurable": {"thread_id": "test-clean-thread"}}
    initial_state = {
        "payroll_input": {
            "employee_id": "EMP-CLEAN-01",
            "gross_pay": 20000.0,
            "esi_eligible": True,
            "regime": "new",
            "declared_esi_deduction": 150.0,
        },
        "employee_id": "EMP-CLEAN-01",
        "gross_pay": 20000.0,
        "regime": "new",
    }
    
    result = graph.invoke(initial_state, config=config)
    
    assert result["decision"] == "approved"
    assert result["status"] == "completed"
    assert len(result["anomalies"]) == 0
    assert "Auto-approved" in result["reasoning"]
    
    # State inspection
    state_snap = graph.get_state(config)
    assert len(state_snap.next) == 0  # Reached END


def test_anomalous_payroll_pauses_at_human_gate_and_resumes():
    """Anomalous payroll halts at human_approval_gate; resumes upon compliance review."""
    test_checkpointer = MemorySaver()
    graph = build_payroll_graph(checkpointer=test_checkpointer)
    
    thread_id = "test-hitl-thread-01"
    config = {"configurable": {"thread_id": thread_id}}
    
    # Payload with 80C deduction in New Regime (Anomaly!)
    initial_state = {
        "payroll_input": {
            "employee_id": "EMP-ANOMALY-01",
            "gross_pay": 50000.0,
            "esi_eligible": False,
            "regime": "new",
            "investment_80c": 12000.0,
        },
        "employee_id": "EMP-ANOMALY-01",
        "gross_pay": 50000.0,
        "regime": "new",
    }
    
    # Step 1: Initial invocation halts at interrupt
    result_step1 = graph.invoke(initial_state, config=config)
    
    state_snap = graph.get_state(config)
    assert len(state_snap.tasks) > 0
    assert state_snap.tasks[0].name == "human_approval_gate"
    assert len(state_snap.tasks[0].interrupts) > 0
    interrupt_data = state_snap.tasks[0].interrupts[0].value
    assert interrupt_data["action"] == "human_approval_required"
    assert interrupt_data["anomalies_count"] == 1
    
    # Step 2: Human reviewer inspects and issues override approval
    resume_command = Command(resume={
        "action": "approve",
        "reviewer": "faisal_compliance_lead",
        "reviewer_notes": "Employee switched regime mid-year; approved 80C adjustment per HR policy exception."
    })
    
    result_step2 = graph.invoke(resume_command, config=config)
    
    assert result_step2["decision"] == "approved"
    assert result_step2["status"] == "completed"
    assert result_step2["human_review"]["reviewer"] == "faisal_compliance_lead"
    assert "HR policy exception" in result_step2["reasoning"]


# ============================================================================
# 5. Parametric Golden Dataset Accuracy Eval
# ============================================================================

GOLD_EVAL_CASES = [
    # (gross, esi_eligible, regime, 80c, declared_esi, expected_esi, expected_decision, expected_anomaly_count)
    (15000.0, True, "new", 0.0, 112.5, 112.5, "approved", 0),
    (21000.0, True, "old", 5000.0, 157.5, 157.5, "approved", 0),
    (21001.0, True, "new", 0.0, 0.0, 0.0, "approved", 0),
    (25000.0, True, "new", 0.0, 187.5, 0.0, "review", 1),       # ESI ceiling breach
    (18000.0, True, "new", 0.0, 0.0, 135.0, "review", 1),         # ESI under ceiling missing
    (75000.0, False, "new", 10000.0, 0.0, 0.0, "review", 1),      # 80C in New Regime
    (75000.0, False, "old", 10000.0, 0.0, 0.0, "approved", 0),    # 80C in Old Regime valid
]

@pytest.mark.parametrize(
    "gross,esi_eligible,regime,inv_80c,decl_esi,exp_esi,exp_decision,exp_anomaly_count",
    GOLD_EVAL_CASES
)
def test_gold_compliance_dataset(
    gross, esi_eligible, regime, inv_80c, decl_esi, exp_esi, exp_decision, exp_anomaly_count
):
    """Run regression eval across golden statutory payroll test suite."""
    payload = PayrollInput(
        employee_id="EMP-GOLD",
        gross_pay=gross,
        esi_eligible=esi_eligible,
        regime=regime,
        investment_80c=inv_80c,
        declared_esi_deduction=decl_esi,
    )
    
    baseline, anomalies = audit_statutory_and_anomalies(payload)
    
    assert baseline.computed_employee_esi == exp_esi
    assert len(anomalies) == exp_anomaly_count
    
    decision = "review" if anomalies else "approved"
    assert decision == exp_decision
