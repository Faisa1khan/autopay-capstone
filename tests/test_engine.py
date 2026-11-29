"""Engine-level async tests (W2, 2026-11-14).

Each test pins one failure mode that a happy-path smoke test cannot see: shared state between
concurrent runs, a leaked semaphore after cancellation, a timeout that leaves the engine unusable,
or a resume that cannot tell "unknown thread" from "not waiting for a human".
"""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.engine import (
    EngineTimeout,
    NotAwaitingReview,
    PayrollEngine,
    ThreadNotFound,
)
from app.models import PayrollInput

CLEAN = {
    "employee_id": "EMP-A1",
    "gross_pay": 20000.0,
    "basic_pay": 10000.0,
    "esi_eligible": True,
    "regime": "new",
    "investment_80c": 0.0,
    "declared_esi_deduction": 150.0,
    "declared_pf_deduction": 1200.0,
}

ANOMALY = {**CLEAN, "employee_id": "EMP-A2", "declared_esi_deduction": 0.0}


def payload(data: dict | None = None) -> PayrollInput:
    return PayrollInput(**(data or CLEAN))


class FakeGraph:
    """Records overlap and latency so the engine's bounds can be asserted without a real run."""

    def __init__(self, delay: float = 0.0, values: dict | None = None) -> None:
        self.delay = delay
        self.values = values or {"decision": "approved", "audit_trail": []}
        self.active = 0
        self.max_active = 0

    async def ainvoke(self, _input, config=None):  # noqa: ANN001
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay)
            return dict(self.values)
        finally:
            self.active -= 1

    async def aget_state(self, config=None):  # noqa: ANN001
        return SimpleNamespace(values=self.values, tasks=[], next=())


@pytest.fixture
async def engine(tmp_path):
    eng = PayrollEngine(db_path=str(tmp_path / "checkpoints.db"))
    yield eng
    await eng.aclose()


# ---------------------------------------------------------------- basic runs
async def test_clean_payroll_completes(engine: PayrollEngine) -> None:
    outcome = await engine.check(payload())
    assert outcome.paused is False
    assert outcome.status == "completed"
    assert outcome.values["decision"] == "approved"


async def test_clean_payroll_has_no_anomalies(engine: PayrollEngine) -> None:
    outcome = await engine.check(payload())
    assert outcome.values["anomalies"] == []


async def test_anomaly_pauses_at_the_human_gate(engine: PayrollEngine) -> None:
    outcome = await engine.check(payload(ANOMALY))
    assert outcome.paused is True
    assert outcome.status == "paused_at_human_gate"
    assert outcome.values["anomalies"]


async def test_every_run_gets_its_own_thread_id(engine: PayrollEngine) -> None:
    first = await engine.check(payload())
    second = await engine.check(payload({**CLEAN, "employee_id": "EMP-B2"}))
    assert first.thread_id != second.thread_id
    assert first.thread_id.startswith("payroll-thread-") and len(first.thread_id) == 25


async def test_concurrent_runs_do_not_share_state(engine: PayrollEngine) -> None:
    clean, dirty = await asyncio.gather(
        engine.check(payload()),
        engine.check(payload(ANOMALY)),
    )
    assert clean.paused is False
    assert dirty.paused is True
    assert clean.values["employee_id"] == "EMP-A1"
    assert dirty.values["employee_id"] == "EMP-A2"


async def test_audit_trail_starts_with_the_init_entry(engine: PayrollEngine) -> None:
    outcome = await engine.check(payload())
    assert outcome.values["audit_trail"][0] == "[init] Ingested payroll audit request for EMP-A1"


# ---------------------------------------------------------------- bounds
async def test_concurrency_bound_is_respected(tmp_path) -> None:
    eng = PayrollEngine(db_path=str(tmp_path / "c.db"), max_concurrency=1)
    fake = FakeGraph(delay=0.05)
    eng._graph = fake  # inject: the bound is the engine's, not the graph's
    try:
        await asyncio.gather(*(eng.check(payload()) for _ in range(3)))
        assert fake.max_active == 1
    finally:
        await eng.aclose()


async def test_timeout_raises_engine_timeout(tmp_path) -> None:
    eng = PayrollEngine(db_path=str(tmp_path / "t.db"), timeout=0.01)
    eng._graph = FakeGraph(delay=0.2)
    try:
        with pytest.raises(EngineTimeout):
            await eng.check(payload())
    finally:
        await eng.aclose()


async def test_engine_survives_a_timeout(tmp_path) -> None:
    eng = PayrollEngine(db_path=str(tmp_path / "t2.db"), timeout=0.01)
    eng._graph = FakeGraph(delay=0.2)
    with pytest.raises(EngineTimeout):
        await eng.check(payload())
    eng._graph = FakeGraph(delay=0.0)
    outcome = await eng.check(payload())
    assert outcome.status == "completed"
    await eng.aclose()


async def test_cancellation_releases_the_slot(tmp_path) -> None:
    eng = PayrollEngine(db_path=str(tmp_path / "x.db"), max_concurrency=1)
    eng._graph = FakeGraph(delay=5.0)
    task = asyncio.create_task(eng.check(payload()))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    eng._graph = FakeGraph(delay=0.0)
    outcome = await eng.check(payload())
    assert outcome.status == "completed"
    await eng.aclose()


# ---------------------------------------------------------------- resume
async def test_resume_approve_completes_the_run(engine: PayrollEngine) -> None:
    paused = await engine.check(payload(ANOMALY))
    resumed = await engine.resume(paused.thread_id, action="approve", reviewer="qa")
    assert resumed.paused is False
    assert resumed.values["decision"] == "approved"
    assert resumed.values["human_review"]["reviewer"] == "qa"


async def test_resume_reject_sets_rejected(engine: PayrollEngine) -> None:
    paused = await engine.check(payload(ANOMALY))
    resumed = await engine.resume(paused.thread_id, action="reject", notes="wrong ESI")
    assert resumed.values["decision"] == "rejected"


async def test_resume_unknown_thread_raises(engine: PayrollEngine) -> None:
    with pytest.raises(ThreadNotFound):
        await engine.resume("payroll-thread-does-not-exist", action="approve")


async def test_resume_a_finished_thread_raises(engine: PayrollEngine) -> None:
    finished = await engine.check(payload())
    with pytest.raises(NotAwaitingReview):
        await engine.resume(finished.thread_id, action="approve")


# ---------------------------------------------------------------- snapshot
async def test_snapshot_returns_values(engine: PayrollEngine) -> None:
    outcome = await engine.check(payload(ANOMALY))
    view = await engine.snapshot(outcome.thread_id)
    assert view["thread_id"] == outcome.thread_id
    assert view["is_interrupted"] is True
    assert view["values"]["employee_id"] == "EMP-A2"


async def test_snapshot_unknown_thread_raises(engine: PayrollEngine) -> None:
    with pytest.raises(ThreadNotFound):
        await engine.snapshot("payroll-thread-nope")


# ---------------------------------------------------------------- persistence
async def test_state_survives_a_new_engine_instance(tmp_path) -> None:
    db = str(tmp_path / "shared.db")
    first = PayrollEngine(db_path=db)
    paused = await first.check(payload(ANOMALY))
    await first.aclose()

    second = PayrollEngine(db_path=db)
    view = await second.snapshot(paused.thread_id)
    assert view["values"]["employee_id"] == "EMP-A2"
    resumed = await second.resume(paused.thread_id, action="approve")
    assert resumed.values["decision"] == "approved"
    await second.aclose()
