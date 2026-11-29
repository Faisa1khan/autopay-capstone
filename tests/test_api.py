"""Integration tests for the API, async client (converted 2026-11-14 with the W2 engine).

These used to drive `fastapi.testclient.TestClient`, which spins a fresh event loop per request and
therefore cannot share an async SQLite connection. They now use httpx's ASGITransport on one loop and
override the engine dependency to a temporary database.
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.engine import PayrollEngine, get_engine
from app.main import app

CLEAN = {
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

ANOMALOUS = {
    "employee_id": "EMP-API-02",
    "employee_name": "Priya Patel",
    "gross_pay": 45000.0,
    "basic_pay": 22500.0,
    "esi_eligible": True,
    "regime": "new",
    "investment_80c": 10000.0,
    "declared_esi_deduction": 337.50,
}


@pytest.fixture
async def client(tmp_path):
    engine = PayrollEngine(db_path=str(tmp_path / "legacy.db"))
    app.dependency_overrides[get_engine] = lambda: engine
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http
    app.dependency_overrides.clear()
    await engine.aclose()


async def test_health_endpoint(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["service"] == "autopay-studio"
    assert data["version"] == "0.2.0"


async def test_check_clean_payroll(client: AsyncClient) -> None:
    response = await client.post("/check", json=CLEAN)
    assert response.status_code == 200
    data = response.json()
    assert data["decision"] == "approved"
    assert data["status"] == "completed"
    assert data["requires_human_action"] is False
    assert len(data["anomalies"]) == 0
    assert data["statutory_breakdown"]["computed_employee_esi"] == 150.0


async def test_check_anomalous_payroll_and_resolve_via_hitl(client: AsyncClient) -> None:
    response = await client.post("/check", json=ANOMALOUS)
    assert response.status_code == 200
    data = response.json()
    assert data["decision"] == "review"
    assert data["status"] == "paused_at_human_gate"
    assert data["requires_human_action"] is True
    assert len(data["anomalies"]) >= 2
    thread_id = data["thread_id"]

    state = await client.get(f"/graph/state/{thread_id}")
    assert state.status_code == 200
    assert state.json()["is_interrupted"] is True

    resolved = await client.post(
        "/review/resolve",
        json={
            "thread_id": thread_id,
            "action": "approve",
            "reviewer": "compliance_lead_faisal",
            "reviewer_notes": "Exception approved after verifying tax declaration documents.",
        },
    )
    assert resolved.status_code == 200
    body = resolved.json()
    assert body["decision"] == "approved"
    assert body["status"] == "completed"
    assert body["requires_human_action"] is False
    assert "Exception approved" in body["reasoning"]
