"""Integration and API endpoint tests using FastAPI TestClient."""

from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health_endpoint():
    """Verify /health returns 200 and expected service info."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["service"] == "autopay-studio"
    assert data["version"] == "0.1.0"


def test_check_clean_payroll():
    """Verify POST /check auto-approves valid payroll payload."""
    payload = {
        "employee_id": "EMP-API-01",
        "employee_name": "Aarav Sharma",
        "gross_pay": 20000.0,
        "basic_pay": 10000.0,
        "esi_eligible": True,
        "regime": "new",
        "investment_80c": 0.0,
        "declared_esi_deduction": 150.0,
        "declared_pf_deduction": 1200.0,
    }
    
    response = client.post("/check", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["decision"] == "approved"
    assert data["status"] == "completed"
    assert data["requires_human_action"] is False
    assert len(data["anomalies"]) == 0
    assert data["statutory_breakdown"]["computed_employee_esi"] == 150.0


def test_check_anomalous_payroll_and_resolve_via_hitl():
    """Verify POST /check flags anomaly, pauses at gate, and resumes via POST /review/resolve."""
    # 1. Post payroll with anomaly (80C in New Regime + ESI deduction on salary > 21k)
    payload = {
        "employee_id": "EMP-API-02",
        "employee_name": "Priya Patel",
        "gross_pay": 45000.0,
        "basic_pay": 22500.0,
        "esi_eligible": True,
        "regime": "new",
        "investment_80c": 10000.0,
        "declared_esi_deduction": 337.50,
    }
    
    response = client.post("/check", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["decision"] == "review"
    assert data["status"] == "paused_at_human_gate"
    assert data["requires_human_action"] is True
    assert len(data["anomalies"]) >= 2
    thread_id = data["thread_id"]
    
    # 2. Inspect graph state
    state_resp = client.get(f"/graph/state/{thread_id}")
    assert state_resp.status_code == 200
    state_data = state_resp.json()
    assert state_data["is_interrupted"] is True
    
    # 3. Resolve via human approval gate
    resolve_payload = {
        "thread_id": thread_id,
        "action": "approve",
        "reviewer": "compliance_lead_faisal",
        "reviewer_notes": "Exception approved after verifying tax declaration documents.",
    }
    
    res_response = client.post("/review/resolve", json=resolve_payload)
    assert res_response.status_code == 200
    res_data = res_response.json()
    assert res_data["decision"] == "approved"
    assert res_data["status"] == "completed"
    assert res_data["requires_human_action"] is False
    assert "Exception approved" in res_data["reasoning"]
