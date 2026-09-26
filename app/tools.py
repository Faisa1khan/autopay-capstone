"""Deterministic statutory compliance rules engine and anomaly detection tools.

Implements statutory computation rules under Indian Labor & Tax Laws:
- Employees' State Insurance (ESI) Act, 1948 (Ceiling: INR 21,000; Rate: 0.75% employee, 3.25% employer)
- Income Tax Act, 1961 (Old Regime vs. New Regime Sec 115BAC Chapter VI-A deductions)
- Employees' Provident Funds and Miscellaneous Provisions Act, 1952 (EPF standard 12%)
- Code on Wages / Net Pay sanity validation
"""

from datetime import date
from dataclasses import dataclass
from typing import List, Tuple, Dict, Any, Optional
from app.models import PayrollInput, StatutoryBreakdown, AnomalyItem

ESI_WAGE_CEILING = 21000.0
ESI_EMPLOYEE_RATE = 0.0075  # 0.75%
ESI_EMPLOYER_RATE = 0.0325  # 3.25%
ANNUAL_80C_CEILING = 150000.0
MONTHLY_80C_CEILING = ANNUAL_80C_CEILING / 12.0  # 12,500.0 INR/mo
EPF_RATE = 0.12  # 12%


# ---------------------------------------------------------------------------
# Effective-Dated Statutory EPF Rules (2026 Cabinet Enhancement: 15k -> 25k)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class EPFRule:
    effective_from: date
    ceiling: float
    employee_rate: float


EPF_RULES: tuple[EPFRule, ...] = (
    EPFRule(effective_from=date(2014, 9, 1), ceiling=15000.0, employee_rate=0.12),
    EPFRule(effective_from=date(2026, 9, 17), ceiling=25000.0, employee_rate=0.12),
)


def epf_rule_for(pay_date: Optional[date] = None) -> EPFRule:
    """Pure selector: returns the latest statutory rule active on pay_date."""
    effective_date = pay_date or date.today()
    applicable = [r for r in EPF_RULES if r.effective_from <= effective_date]
    if not applicable:
        raise ValueError(f"No statutory EPF rule found effective on or before {effective_date}")
    return max(applicable, key=lambda r: r.effective_from)


def compute_statutory_baseline(payroll: PayrollInput) -> StatutoryBreakdown:
    """Compute deterministic baseline statutory deductions for an employee."""
    gross = payroll.gross_pay
    basic = payroll.basic_pay if payroll.basic_pay is not None else round(gross * 0.50, 2)

    # 1. ESI Computation
    # An employee is covered if gross <= 21,000 INR OR if locked in an active 6-month contribution period
    esi_applicable = payroll.esi_eligible and (gross <= ESI_WAGE_CEILING or payroll.esi_contribution_period_active)
    if esi_applicable:
        computed_emp_esi = round(gross * ESI_EMPLOYEE_RATE, 2)
        computed_empr_esi = round(gross * ESI_EMPLOYER_RATE, 2)
    else:
        computed_emp_esi = 0.0
        computed_empr_esi = 0.0

    # 2. Tax Regime & 80C allowable deduction
    if payroll.regime == "new":
        allowable_80c = 0.0
    else:
        allowable_80c = min(payroll.investment_80c, MONTHLY_80C_CEILING)

    # 3. EPF Computation (standard 12% on min(basic, epf_rule.ceiling))
    epf_rule = epf_rule_for(payroll.pay_date)
    pf_wage_base = min(basic, epf_rule.ceiling)
    computed_emp_pf = round(pf_wage_base * epf_rule.employee_rate, 2)

    # 4. Total statutory and net pay
    tds = payroll.declared_tds or 0.0
    custom_total = sum(payroll.custom_deductions.values()) if payroll.custom_deductions else 0.0
    total_statutory = round(computed_emp_esi + computed_emp_pf + tds + custom_total, 2)
    estimated_net = round(gross - total_statutory, 2)

    return StatutoryBreakdown(
        gross_pay=gross,
        basic_pay=basic,
        esi_applicable=esi_applicable,
        computed_employee_esi=computed_emp_esi,
        computed_employer_esi=computed_empr_esi,
        esi_wage_ceiling=ESI_WAGE_CEILING,
        regime=payroll.regime,
        allowable_80c_monthly=allowable_80c,
        computed_employee_pf=computed_emp_pf,
        total_statutory_deductions=total_statutory,
        estimated_net_pay=estimated_net,
    )


def audit_statutory_and_anomalies(payroll: PayrollInput) -> Tuple[StatutoryBreakdown, List[AnomalyItem]]:
    """Execute complete deterministic audit rules against employee draft payroll."""
    baseline = compute_statutory_baseline(payroll)
    anomalies: List[AnomalyItem] = []

    gross = payroll.gross_pay

    # --- Rule 1: ESI Wage Ceiling Exceeded Check ---
    if gross > ESI_WAGE_CEILING and not payroll.esi_contribution_period_active:
        if payroll.declared_esi_deduction is not None and payroll.declared_esi_deduction > 0.0:
            anomalies.append(
                AnomalyItem(
                    rule_id="RULE-ESI-001",
                    severity="CRITICAL",
                    category="ESI_COMPLIANCE",
                    message=(
                        f"Gross wage ₹{gross:,.2f} exceeds statutory ceiling of ₹{ESI_WAGE_CEILING:,.2f}. "
                        f"Employee is statutory-exempt, but draft payslip deducts ESI ₹{payroll.declared_esi_deduction:,.2f}."
                    ),
                    expected_value=0.0,
                    actual_value=payroll.declared_esi_deduction,
                )
            )

    # --- Rule 2: ESI Under-Ceiling Missing Deduction Check ---
    if gross <= ESI_WAGE_CEILING and payroll.esi_eligible:
        if payroll.declared_esi_deduction is not None and payroll.declared_esi_deduction == 0.0:
            anomalies.append(
                AnomalyItem(
                    rule_id="RULE-ESI-002",
                    severity="CRITICAL",
                    category="ESI_COMPLIANCE",
                    message=(
                        f"Gross wage ₹{gross:,.2f} is under ESI ceiling ₹{ESI_WAGE_CEILING:,.2f} with active eligibility, "
                        f"but zero ESI was deducted. Statutory employee rate is 0.75% (₹{baseline.computed_employee_esi:,.2f})."
                    ),
                    expected_value=baseline.computed_employee_esi,
                    actual_value=0.0,
                )
            )

    # --- Rule 3: ESI Rate Miscalculation (Variance > ₹1.00) ---
    if baseline.esi_applicable and payroll.declared_esi_deduction is not None:
        if payroll.declared_esi_deduction > 0.0:
            diff = abs(payroll.declared_esi_deduction - baseline.computed_employee_esi)
            if diff > 1.00:
                anomalies.append(
                    AnomalyItem(
                        rule_id="RULE-ESI-003",
                        severity="WARNING",
                        category="ESI_COMPLIANCE",
                        message=(
                            f"Declared ESI deduction ₹{payroll.declared_esi_deduction:,.2f} deviates from statutory "
                            f"0.75% rate (expected ₹{baseline.computed_employee_esi:,.2f}, diff ₹{diff:,.2f})."
                        ),
                        expected_value=baseline.computed_employee_esi,
                        actual_value=payroll.declared_esi_deduction,
                    )
                )

    # --- Rule 4: Tax Regime 80C Deduction Conflict (Sec 115BAC) ---
    if payroll.regime == "new" and payroll.investment_80c > 0.0:
        anomalies.append(
            AnomalyItem(
                rule_id="RULE-TAX-001",
                severity="CRITICAL",
                category="TAX_REGIME",
                message=(
                    f"Employee selected 'New Tax Regime' (Sec 115BAC) which disallows Chapter VI-A deductions, "
                    f"but claimed Section 80C investment of ₹{payroll.investment_80c:,.2f}/month."
                ),
                expected_value=0.0,
                actual_value=payroll.investment_80c,
            )
        )

    # --- Rule 5: Old Regime 80C Monthly Cap Exceeded ---
    if payroll.regime == "old" and payroll.investment_80c > MONTHLY_80C_CEILING:
        anomalies.append(
            AnomalyItem(
                rule_id="RULE-TAX-002",
                severity="WARNING",
                category="TAX_REGIME",
                message=(
                    f"Claimed 80C investment ₹{payroll.investment_80c:,.2f}/month exceeds monthly statutory cap "
                    f"of ₹{MONTHLY_80C_CEILING:,.2f} (₹1,50,000 annual limit under Section 80CCE)."
                ),
                expected_value=MONTHLY_80C_CEILING,
                actual_value=payroll.investment_80c,
            )
        )

    # --- Rule 6: Net Pay Sanity Check ---
    actual_esi = payroll.declared_esi_deduction if payroll.declared_esi_deduction is not None else baseline.computed_employee_esi
    actual_pf = payroll.declared_pf_deduction if payroll.declared_pf_deduction is not None else baseline.computed_employee_pf
    actual_tds = payroll.declared_tds or 0.0
    custom_total = sum(payroll.custom_deductions.values()) if payroll.custom_deductions else 0.0
    total_deductions = actual_esi + actual_pf + actual_tds + custom_total
    actual_net_pay = gross - total_deductions

    if actual_net_pay <= 0.0:
        anomalies.append(
            AnomalyItem(
                rule_id="RULE-SANITY-001",
                severity="CRITICAL",
                category="NET_PAY_SANITY",
                message=(
                    f"Gross pay ₹{gross:,.2f} is exceeded or eliminated by total deductions ₹{total_deductions:,.2f}, "
                    f"resulting in invalid net pay of ₹{actual_net_pay:,.2f}."
                ),
                expected_value=f"> 0.00",
                actual_value=actual_net_pay,
            )
        )

    # --- Rule 7: High Custom Deduction Variance Check ---
    if payroll.custom_deductions:
        for ded_name, amount in payroll.custom_deductions.items():
            if gross > 0 and (amount / gross) > 0.40:
                anomalies.append(
                    AnomalyItem(
                        rule_id="RULE-VAR-001",
                        severity="WARNING",
                        category="VARIANCE",
                        message=(
                            f"Custom deduction '{ded_name}' of ₹{amount:,.2f} represents {(amount/gross)*100:.1f}% "
                            f"of gross pay, exceeding the 40% single-component variance threshold."
                        ),
                        expected_value=f"<= 40% of Gross (₹{gross * 0.40:,.2f})",
                        actual_value=amount,
                    )
                )

    # --- Rule 8: EPF Deduction Compliance Check ---
    if payroll.declared_pf_deduction is not None:
        if round(payroll.declared_pf_deduction, 2) != baseline.computed_employee_pf:
            epf_rule = epf_rule_for(payroll.pay_date)
            diff = abs(payroll.declared_pf_deduction - baseline.computed_employee_pf)
            anomalies.append(
                AnomalyItem(
                    rule_id="RULE-PF-001",
                    severity="CRITICAL",
                    category="PF_COMPLIANCE",
                    message=(
                        f"Declared EPF deduction ₹{payroll.declared_pf_deduction:,.2f} deviates from statutory "
                        f"12% rate (expected ₹{baseline.computed_employee_pf:,.2f}, diff ₹{diff:,.2f}) "
                        f"under statutory ceiling ₹{epf_rule.ceiling:,.2f} (effective from {epf_rule.effective_from})."
                    ),
                    expected_value=baseline.computed_employee_pf,
                    actual_value=payroll.declared_pf_deduction,
                )
            )

    return baseline, anomalies
