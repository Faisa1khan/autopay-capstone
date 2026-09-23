from datetime import date
import pytest
from labs.L4_tools.tools import (
    PayrollInput,
    compute_statutory_epf,
    check_epf_compliance,
    check_80c_regime_compliance,
    epf_rule_for,
)


# Boundary 1: Day BEFORE enhancement (2026-09-16) -> Old ceiling ₹15,000 @ 12% = ₹1,800
def test_epf_boundary_old_ceiling():
    pay_date = date(2026, 9, 16)
    rule = epf_rule_for(pay_date)
    assert rule.ceiling == 15000.0

    # Basic is ₹25,000, but capped at ₹15,000
    deduction = compute_statutory_epf(basic_pay=25000.0, pay_date=pay_date)
    assert deduction == 1800.0  # 12% of 15,000


# Boundary 2 & 5: EXACT Effective Day (2026-09-17) -> New ceiling ₹25,000 @ 12% = ₹3,000
def test_epf_boundary_exact_effective_day_enhancement():
    pay_date = date(2026, 9, 17)
    rule = epf_rule_for(pay_date)
    assert rule.ceiling == 25000.0

    # Basic is ₹25,000, now fully eligible up to ₹25,000 ceiling!
    deduction = compute_statutory_epf(basic_pay=25000.0, pay_date=pay_date)
    assert deduction == 3000.0  # Exactly reproduces the official cabinet notification!


# Boundary 3: Basic pay above BOTH ceilings (e.g. ₹50,000 basic on 2026-09-20)
def test_epf_boundary_basic_above_both_ceilings():
    pay_date = date(2026, 9, 20)
    # Basic is ₹50,000, but capped at new ceiling ₹25,000
    deduction = compute_statutory_epf(basic_pay=50000.0, pay_date=pay_date)
    assert deduction == 3000.0


# Boundary 4: New Regime with Section 80C claimed triggers Critical Anomaly
def test_new_regime_with_80c_conflict():
    payroll = PayrollInput(
        employee_id="EMP-101",
        gross_pay=60000.0,
        basic_pay=30000.0,
        regime="new",
        investment_80c=5000.0,  # Disallowed in New Regime!
        pay_date=date(2026, 9, 20),
    )
    anomaly = check_80c_regime_compliance(payroll)
    assert anomaly is not None
    assert anomaly.rule_id == "RULE-TAX-001"
    assert anomaly.severity == "CRITICAL"
    assert anomaly.expected_value == 0.0
    assert anomaly.actual_value == 5000.0


# Anomaly Check: If payroll officer deducted old ₹1,800 after the new ceiling took effect
def test_stale_epf_deduction_flagged_as_anomaly():
    payroll = PayrollInput(
        employee_id="EMP-102",
        gross_pay=50000.0,
        basic_pay=25000.0,
        pay_date=date(2026, 9, 18),  # AFTER new rule
        declared_epf_deduction=1800.0,  # Stale deduction! Should be 3000.0
    )
    anomaly = check_epf_compliance(payroll)
    assert anomaly is not None
    assert anomaly.rule_id == "RULE-EPF-001"
    assert anomaly.expected_value == 3000.0
    assert anomaly.actual_value == 1800.0
