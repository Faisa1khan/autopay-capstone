"""Pure deterministic batch payroll generation and verification."""

from collections.abc import Iterable
from datetime import date
import random
from typing import Any

from app.models import PayrollInput
from app.tools import (
    ESI_EMPLOYEE_RATE,
    ESI_WAGE_CEILING,
    MONTHLY_80C_CEILING,
    audit_statutory_and_anomalies,
    epf_rule_for,
)

PAY_DATE = date(2026, 11, 1)

RULE_CODE_MAP: dict[str, str] = {
    "RULE-ESI-001": "ESI_ABOVE_CEILING",
    "RULE-ESI-002": "ESI_MISSING_DEDUCTION",
    "RULE-ESI-003": "ESI_DEDUCTION_MISMATCH",
    "RULE-TAX-001": "TAX_NEW_REGIME_80C",
    "RULE-TAX-002": "TAX_80C_CAP_EXCEEDED",
    "RULE-SANITY-001": "NET_PAY_INVALID",
    "RULE-VAR-001": "CUSTOM_DEDUCTION_VARIANCE",
    "RULE-PF-001": "PF_DEDUCTION_MISMATCH",
}


def _sample_gross_pay(rng: random.Random, defect: str | None) -> float:
    """Sample a deterministic Indian monthly gross pay amount."""
    if defect == "esi_above_ceiling":
        if rng.random() < 0.60:
            return round(rng.uniform(21500.0, 80000.0), 2)
        return round(rng.uniform(80001.0, 250000.0), 2)
    if defect == "esi_mismatch":
        return round(rng.uniform(12000.0, ESI_WAGE_CEILING), 2)

    band = rng.random()
    if band < 0.25:
        return round(rng.uniform(12000.0, ESI_WAGE_CEILING), 2)
    if band < 0.70:
        return round(rng.uniform(21001.0, 80000.0), 2)
    return round(rng.uniform(80001.0, 250000.0), 2)


def generate_batch(n: int = 5000, seed: int = 20261128) -> list[PayrollInput]:
    """Generate n deterministic PayrollInput records with a seeded minority of defects."""
    rng = random.Random(seed)
    epf_rule = epf_rule_for(PAY_DATE)
    records: list[PayrollInput] = []

    for idx in range(1, n + 1):
        roll = rng.random()
        if roll < 0.020:
            defect: str | None = "pf_mismatch"
        elif roll < 0.035:
            defect = "esi_above_ceiling"
        elif roll < 0.050:
            defect = "esi_mismatch"
        elif roll < 0.060:
            defect = "net_pay_invalid"
        else:
            defect = None

        gross_pay = _sample_gross_pay(rng, defect)
        basic_pay = round(gross_pay * rng.uniform(0.40, 0.60), 2)
        regime = "old" if rng.random() < 0.30 else "new"
        investment_80c = (
            round(rng.uniform(0.0, MONTHLY_80C_CEILING), 2) if regime == "old" else 0.0
        )

        esi_eligible = gross_pay <= ESI_WAGE_CEILING
        expected_esi = round(gross_pay * ESI_EMPLOYEE_RATE, 2) if esi_eligible else 0.0
        expected_pf = round(min(basic_pay, epf_rule.ceiling) * epf_rule.employee_rate, 2)

        declared_esi = expected_esi
        declared_pf = expected_pf
        declared_tds = round(max(0.0, (gross_pay - 60000.0) * 0.10), 2)

        if defect == "pf_mismatch":
            delta = rng.choice((-600.0, 600.0, 1200.0))
            declared_pf = max(0.0, round(expected_pf + delta, 2))
            if declared_pf == expected_pf:
                declared_pf = round(expected_pf + 600.0, 2)
        elif defect == "esi_above_ceiling":
            esi_eligible = True
            declared_esi = round(gross_pay * ESI_EMPLOYEE_RATE, 2)
        elif defect == "esi_mismatch":
            esi_eligible = True
            declared_esi = round(expected_esi + rng.uniform(25.0, 250.0), 2)
        elif defect == "net_pay_invalid":
            declared_tds = round(gross_pay + rng.uniform(500.0, 5000.0), 2)

        records.append(
            PayrollInput(
                employee_id=f"EMP-{idx:04d}",
                employee_name=f"Employee {idx:04d}",
                pay_date=PAY_DATE,
                gross_pay=gross_pay,
                basic_pay=basic_pay,
                esi_eligible=esi_eligible,
                esi_contribution_period_active=False,
                regime=regime,
                investment_80c=investment_80c,
                declared_esi_deduction=declared_esi,
                declared_pf_deduction=declared_pf,
                declared_tds=declared_tds,
                custom_deductions={},
            )
        )

    return records


def verify_record(record: PayrollInput) -> list[str]:
    """Verify a single PayrollInput via deterministic statutory rules and return sorted codes."""
    _, anomalies = audit_statutory_and_anomalies(record)
    return sorted({RULE_CODE_MAP.get(item.rule_id, item.rule_id) for item in anomalies})


def summarise(records: Iterable[PayrollInput]) -> dict[str, Any]:
    """Summarise verification outcomes across a sequence of PayrollInput records."""
    total = 0
    clean = 0
    violations = 0
    violation_codes: dict[str, int] = {}

    for record in records:
        total += 1
        codes = verify_record(record)
        if not codes:
            clean += 1
        else:
            violations += 1
            for code in codes:
                violation_codes[code] = violation_codes.get(code, 0) + 1

    return {
        "total": total,
        "clean": clean,
        "violations": violations,
        "violation_codes": dict(sorted(violation_codes.items())),
    }
