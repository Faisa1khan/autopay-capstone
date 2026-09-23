from datetime import date
from dataclasses import dataclass
from typing import Literal, Optional
from pydantic import BaseModel, Field


# -------------------------------------------------------------
# 1. Pydantic Models: Strong Type Contracts & Input Validation
# -------------------------------------------------------------
class PayrollInput(BaseModel):
    employee_id: str
    gross_pay: float = Field(ge=0.0, description="Gross monthly pay must be >= 0")
    basic_pay: Optional[float] = Field(default=None, ge=0.0, description="Basic pay")
    regime: Literal["old", "new"] = "new"
    investment_80c: float = Field(default=0.0, ge=0.0, description="Monthly 80C claim")
    pay_date: date = Field(description="Pay date determines statutory rule window")
    declared_epf_deduction: Optional[float] = Field(default=None, ge=0.0)


class AnomalyItem(BaseModel):
    rule_id: str
    severity: Literal["CRITICAL", "WARNING"]
    category: str
    message: str
    expected_value: float
    actual_value: float


# -------------------------------------------------------------
# 2. Effective-Dated Statutory Rules (Never hardcode numbers!)
# -------------------------------------------------------------
@dataclass(frozen=True)
class EPFRule:
    effective_from: date
    ceiling: float
    employee_rate: float


# Official statutory records:
# 2014-09-01: ₹15,000 ceiling @ 12%
# 2026-09-17: ₹25,000 ceiling @ 12% (Cabinet enhancement)
EPF_RULES: tuple[EPFRule, ...] = (
    EPFRule(effective_from=date(2014, 9, 1), ceiling=15000.0, employee_rate=0.12),
    EPFRule(effective_from=date(2026, 9, 17), ceiling=25000.0, employee_rate=0.12),
)


# Pure Selector: returns the latest rule whose effective_from <= pay_date
def epf_rule_for(pay_date: date) -> EPFRule:
    applicable = [r for r in EPF_RULES if r.effective_from <= pay_date]
    if not applicable:
        raise ValueError(f"No statutory EPF rule found effective on or before {pay_date}")
    return max(applicable, key=lambda r: r.effective_from)


# Pure Calculation Tool: Closed-form arithmetic (No LLM hallucinations!)
def compute_statutory_epf(basic_pay: float, pay_date: date) -> float:
    rule = epf_rule_for(pay_date)
    capped_basic = min(basic_pay, rule.ceiling)
    return round(capped_basic * rule.employee_rate, 2)


# -------------------------------------------------------------
# 3. Pure Compliance Validation Rules
# -------------------------------------------------------------
def check_epf_compliance(payroll: PayrollInput) -> Optional[AnomalyItem]:
    effective_basic = payroll.basic_pay if payroll.basic_pay is not None else (payroll.gross_pay * 0.5)
    expected_epf = compute_statutory_epf(effective_basic, payroll.pay_date)

    if payroll.declared_epf_deduction is not None:
        if round(payroll.declared_epf_deduction, 2) != expected_epf:
            rule = epf_rule_for(payroll.pay_date)
            return AnomalyItem(
                rule_id="RULE-EPF-001",
                severity="CRITICAL",
                category="EPF_COMPLIANCE",
                message=(
                    f"Declared EPF ₹{payroll.declared_epf_deduction:.2f} does not match statutory EPF ₹{expected_epf:.2f} "
                    f"(Rule ceiling: ₹{rule.ceiling:.2f} effective from {rule.effective_from})."
                ),
                expected_value=expected_epf,
                actual_value=payroll.declared_epf_deduction,
            )
    return None


def check_80c_regime_compliance(payroll: PayrollInput) -> Optional[AnomalyItem]:
    # Section 115BAC (New Tax Regime) completely disallows Section 80C deductions
    if payroll.regime == "new" and payroll.investment_80c > 0.0:
        return AnomalyItem(
            rule_id="RULE-TAX-001",
            severity="CRITICAL",
            category="TAX_REGIME",
            message=(
                f"Employee selected 'New Tax Regime' (Sec 115BAC) which disallows 80C deductions, "
                f"but declared ₹{payroll.investment_80c:.2f}."
            ),
            expected_value=0.0,
            actual_value=payroll.investment_80c,
        )
    return None
