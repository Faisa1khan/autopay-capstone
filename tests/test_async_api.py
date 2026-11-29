"""API-level async tests (W2, 2026-11-14).

The routes are exercised through httpx's ASGITransport against the real FastAPI app, with the engine
dependency overridden to a temporary database so the suite never touches `data/`.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest
from httpx import ASGITransport, AsyncClient

from app.engine import PayrollEngine, get_engine
from app.main import app

CLEAN = {
    "employee_id": "EMP-API-1",
    "gross_pay": 20000.0,
    "basic_pay": 10000.0,
    "esi_eligible": True,
    "regime": "new",
    "investment_80c": 0.0,
    "declared_esi_deduction": 150.0,
    "declared_pf_deduction": 1200.0,
}
ANOMALY = {**CLEAN, "employee_id": "EMP-API-2", "declared_esi_deduction": 0.0}


@pytest.fixture
async def client(tmp_path):
    engine = PayrollEngine(db_path=str(tmp_path / "api.db"))
    app.dependency_overrides[get_engine] = lambda: engine
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
    app.dependency_overrides.clear()
    await engine.aclose()


async def test_health_is_async_and_cheap(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


async def test_check_clean_payroll_approves(client: AsyncClient) -> None:
    response = await client.post("/check", json=CLEAN)
    assert response.status_code == 200
    body = response.json()
    assert body["decision"] == "approved"
    assert body["status"] == "completed"
    assert body["requires_human_action"] is False
    assert body["statutory_breakdown"]["computed_employee_esi"] == 150.0


async def test_check_flagged_payroll_pauses(client: AsyncClient) -> None:
    response = await client.post("/check", json=ANOMALY)
    body = response.json()
    assert body["status"] == "paused_at_human_gate"
    assert body["requires_human_action"] is True
    assert body["anomalies"]


async def test_review_resolve_approves_a_paused_thread(client: AsyncClient) -> None:
    paused = (await client.post("/check", json=ANOMALY)).json()
    resolved = await client.post(
        "/review/resolve",
        json={"thread_id": paused["thread_id"], "action": "approve", "reviewer": "qa-lead"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["decision"] == "approved"


async def test_review_resolve_rejects_with_notes(client: AsyncClient) -> None:
    paused = (await client.post("/check", json=ANOMALY)).json()
    resolved = await client.post(
        "/review/resolve",
        json={
            "thread_id": paused["thread_id"],
            "action": "reject",
            "reviewer": "qa-lead",
            "reviewer_notes": "ESI deduction missing",
        },
    )
    assert resolved.json()["decision"] == "rejected"


async def test_review_resolve_unknown_thread_is_404(client: AsyncClient) -> None:
    response = await client.post(
        "/review/resolve",
        json={"thread_id": "payroll-thread-0000000000", "action": "approve"},
    )
    assert response.status_code == 404


async def test_review_resolve_finished_thread_is_400(client: AsyncClient) -> None:
    finished = (await client.post("/check", json=CLEAN)).json()
    response = await client.post(
        "/review/resolve",
        json={"thread_id": finished["thread_id"], "action": "approve"},
    )
    assert response.status_code == 400


async def test_graph_state_returns_values(client: AsyncClient) -> None:
    paused = (await client.post("/check", json=ANOMALY)).json()
    response = await client.get(f"/graph/state/{paused['thread_id']}")
    assert response.status_code == 200
    body = response.json()
    assert body["is_interrupted"] is True
    assert body["values"]["employee_id"] == "EMP-API-2"


async def test_graph_state_unknown_thread_is_404(client: AsyncClient) -> None:
    response = await client.get("/graph/state/payroll-thread-0000000000")
    assert response.status_code == 404


async def test_concurrent_requests_stay_isolated(client: AsyncClient) -> None:
    clean, dirty = await asyncio.gather(
        client.post("/check", json=CLEAN),
        client.post("/check", json=ANOMALY),
    )
    assert clean.json()["employee_id"] == "EMP-API-1"
    assert dirty.json()["employee_id"] == "EMP-API-2"
    assert clean.json()["thread_id"] != dirty.json()["thread_id"]
    assert clean.json()["requires_human_action"] is False
    assert dirty.json()["requires_human_action"] is True


def test_every_route_handler_is_a_coroutine() -> None:
    endpoints = [
        route.endpoint
        for route in app.routes
        if getattr(route, "endpoint", None) and not str(getattr(route, "path", "")).startswith("/openapi")
    ]
    assert endpoints
    sync_ones = [fn.__name__ for fn in endpoints if not inspect.iscoroutinefunction(fn)]
    assert sync_ones == [], f"sync route handlers reintroduce blocking: {sync_ones}"
