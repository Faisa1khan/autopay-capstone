"""Data models for Autonomous Payroll & Compliance Studio."""

from datetime import date
from typing import List, Optional, Literal, Dict, Any
from pydantic import BaseModel, Field


class PayrollInput(BaseModel):
    """Employee payroll input payload for anomaly checking."""
    employee_id: str = Field(..., description="Unique employee identifier (e.g. EMP-101)")
    employee_name: Optional[str] = Field(default="Employee", description="Employee name")
    pay_date: Optional[date] = Field(
        default_factory=date.today,
        description="Pay date used to select the effective statutory compliance rule window"
    )
    gross_pay: float = Field(..., ge=0.0, description="Gross monthly pay in INR")
    basic_pay: Optional[float] = Field(default=None, ge=0.0, description="Basic pay component in INR")
    esi_eligible: bool = Field(default=True, description="Whether employee is eligible for ESI coverage")
    esi_contribution_period_active: bool = Field(
        default=False,
        description="Whether employee is currently locked in an active 6-month ESI contribution period"
    )
    regime: Literal["old", "new"] = Field(
        default="new",
        description="Income tax regime selected by the employee ('old' or 'new' Sec 115BAC)"
    )
    investment_80c: float = Field(
        default=0.0,
        ge=0.0,
        description="Section 80C monthly claimed investment amount in INR"
    )
    declared_esi_deduction: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="ESI deduction amount present on the draft payslip"
    )
    declared_pf_deduction: Optional[float] = Field(
        default=None,
        ge=0.0,
        description="EPF deduction amount present on the draft payslip"
    )
    declared_tds: Optional[float] = Field(
        default=0.0,
        ge=0.0,
        description="TDS / Income Tax deduction on payslip"
    )
    custom_deductions: Optional[Dict[str, float]] = Field(
        default_factory=dict,
        description="Any one-off custom deductions or adjustments"
    )


class StatutoryBreakdown(BaseModel):
    """Calculated statutory compliance breakdown."""
    gross_pay: float
    basic_pay: float
    esi_applicable: bool
    computed_employee_esi: float
    computed_employer_esi: float
    esi_wage_ceiling: float = 21000.0
    regime: Literal["old", "new"]
    allowable_80c_monthly: float
    computed_employee_pf: float
    total_statutory_deductions: float
    estimated_net_pay: float


class AnomalyItem(BaseModel):
    """Individual payroll anomaly item."""
    rule_id: str = Field(..., description="Unique identifier for the compliance rule")
    severity: Literal["CRITICAL", "WARNING", "INFO"] = Field(..., description="Anomaly severity level")
    category: Literal["ESI_COMPLIANCE", "TAX_REGIME", "PF_COMPLIANCE", "NET_PAY_SANITY", "VARIANCE"]
    message: str = Field(..., description="Human-readable description of the anomaly")
    expected_value: Any = Field(None, description="Statutorily expected value")
    actual_value: Any = Field(None, description="Actual draft value provided")


class PayrollCheckResponse(BaseModel):
    """Structured response returned by the payroll anomaly agent."""
    thread_id: str = Field(..., description="LangGraph checkpoint thread ID")
    employee_id: str = Field(..., description="Employee identifier")
    decision: Literal["approved", "review", "rejected"] = Field(
        ...,
        description="Agent decision: 'approved' if clean, 'review' if human approval gate triggered"
    )
    status: Literal["completed", "paused_at_human_gate"] = Field(
        ...,
        description="Execution status in LangGraph state machine"
    )
    anomalies: List[AnomalyItem] = Field(
        default_factory=list,
        description="List of detected anomalies or compliance discrepancies"
    )
    reasoning: str = Field(..., description="Agent synthesis and decision rationale")
    statutory_breakdown: Optional[StatutoryBreakdown] = Field(
        default=None,
        description="Statutorily computed baseline values"
    )
    requires_human_action: bool = Field(
        default=False,
        description="True if payroll draft is currently halted at the human approval gate"
    )


class HumanReviewRequest(BaseModel):
    """Payload to resume a paused LangGraph thread at the human approval gate."""
    thread_id: str = Field(..., description="LangGraph thread ID to resume")
    action: Literal["approve", "reject"] = Field(..., description="Human approver's verdict")
    reviewer: str = Field(default="payroll_admin", description="Name/ID of the human reviewer")
    reviewer_notes: Optional[str] = Field(default="", description="Audit comments or override justification")
