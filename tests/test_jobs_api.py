"""Integration tests for ARQ batch compliance jobs and FastAPI job endpoints.

Every test in this module skips cleanly when ``REDIS_URL`` is unset.
When ``REDIS_URL`` is configured, tests exercise real Redis enqueueing, an
in-process ARQ worker, status polling, cooperative + ARQ cancellation,
idempotent chunk retries, and dead-letter recording.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import os
import time
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from arq.connections import RedisSettings, create_pool
from arq.worker import create_worker
from httpx import ASGITransport, AsyncClient
import pytest

from app.main import app
from app.workers.tasks import (
    DEAD_LETTER_KEY,
    cancel_flag_key,
    completed_chunks_key,
    decode_hash,
    process_batch,
    progress_hash_key,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("REDIS_URL"),
    reason="REDIS_URL is unset; skipping Redis/ARQ integration tests",
)


@pytest.fixture
async def api_client():
    """Yield an AsyncClient wired through FastAPI's real lifespan."""
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            yield client


@pytest.fixture
async def arq_worker():
    """Run an in-process ARQ worker against REDIS_URL for real job execution."""
    from app.workers.settings import WorkerSettings

    worker = create_worker(WorkerSettings, handle_signals=False, poll_delay=0.02)
    task = asyncio.create_task(worker.async_run())
    try:
        yield worker
    finally:
        await worker.close()
        with suppress(asyncio.CancelledError):
            await task


async def _poll_until(
    client: AsyncClient,
    status_url: str,
    target_statuses: set[str],
    *,
    timeout_s: float = 15.0,
    interval_s: float = 0.02,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        resp = await client.get(status_url)
        assert resp.status_code == 200
        body = resp.json()
        if body["status"] in target_statuses:
            return body
        await asyncio.sleep(interval_s)
    raise AssertionError(
        f"Job at {status_url} did not reach {target_statuses} within {timeout_s}s"
    )


async def test_batch_verify_returns_202_fast_and_reports_queued(api_client: AsyncClient) -> None:
    started = time.perf_counter()
    response = await api_client.post("/api/v1/compliance/batch-verify")
    elapsed = time.perf_counter() - started

    assert response.status_code == 202
    assert elapsed < 1.0
    body = response.json()
    assert body["job_id"]
    assert body["status_url"] == f"/api/v1/jobs/{body['job_id']}/status"

    status_resp = await api_client.get(body["status_url"])
    assert status_resp.status_code == 200
    status_body = status_resp.json()
    assert status_body["status"] in {"queued", "in_progress", "completed"}
    assert 0 <= status_body["progress"] <= 100


async def test_queued_job_without_progress_hash_answers_queued_progress_zero(
    api_client: AsyncClient,
) -> None:
    redis = await create_pool(RedisSettings.from_dsn(os.environ["REDIS_URL"]))
    job_id = f"queued-{uuid4().hex}"
    try:
        job = await redis.enqueue_job(
            "process_batch",
            job_id,
            5000,
            20261128,
            _job_id=job_id,
            _defer_by=60,
        )
        assert job is not None
        resp = await api_client.get(f"/api/v1/jobs/{job_id}/status")
        assert resp.status_code == 200
        assert resp.json() == {
            "status": "queued",
            "progress": 0,
            "processed": 0,
            "total": 5000,
            "errors": 0,
        }
    finally:
        await redis.zrem("arq:queue", job_id)
        await redis.delete(f"arq:job:{job_id}")
        await redis.aclose(close_connection_pool=True)


async def test_batch_verify_completes_with_5000_processed(
    api_client: AsyncClient,
    arq_worker: Any,
) -> None:
    response = await api_client.post("/api/v1/compliance/batch-verify")
    assert response.status_code == 202
    body = response.json()

    final_status = await _poll_until(
        api_client,
        body["status_url"],
        {"completed", "failed", "cancelled"},
    )
    assert final_status["status"] == "completed"
    assert final_status["progress"] == 100
    assert final_status["processed"] == 5000
    assert final_status["total"] == 5000
    assert final_status["errors"] == 302


async def test_cancel_mid_run_ends_cancelled_with_processed_under_5000(
    api_client: AsyncClient,
    arq_worker: Any,
) -> None:
    response = await api_client.post("/api/v1/compliance/batch-verify")
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    status_url = response.json()["status_url"]

    await _poll_until(
        api_client,
        status_url,
        {"in_progress", "completed", "cancelled", "failed"},
        interval_s=0.002,
    )

    cancel_resp = await api_client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert cancel_resp.status_code in (200, 202)

    final_status = await _poll_until(
        api_client,
        status_url,
        {"cancelled", "completed", "failed"},
        interval_s=0.01,
    )
    assert final_status["status"] == "cancelled"
    assert final_status["processed"] < 5000


async def test_cancel_on_finished_job_is_idempotent(
    api_client: AsyncClient,
    arq_worker: Any,
) -> None:
    response = await api_client.post("/api/v1/compliance/batch-verify")
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    status_url = response.json()["status_url"]

    completed = await _poll_until(api_client, status_url, {"completed"})
    assert completed["processed"] == 5000

    first_cancel = await api_client.post(f"/api/v1/jobs/{job_id}/cancel")
    second_cancel = await api_client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert first_cancel.status_code in (200, 202)
    assert second_cancel.status_code in (200, 202)

    status_after = await api_client.get(status_url)
    assert status_after.status_code == 200
    assert status_after.json()["status"] == "completed"
    assert status_after.json()["processed"] == 5000


async def test_unknown_job_id_returns_404(api_client: AsyncClient) -> None:
    unknown_id = f"unknown-{uuid4().hex}"
    status_resp = await api_client.get(f"/api/v1/jobs/{unknown_id}/status")
    cancel_resp = await api_client.post(f"/api/v1/jobs/{unknown_id}/cancel")
    assert status_resp.status_code == 404
    assert cancel_resp.status_code == 404


async def test_process_batch_idempotent_retry_and_dead_letter() -> None:
    redis = await create_pool(RedisSettings.from_dsn(os.environ["REDIS_URL"]))
    job_id = f"retry-{uuid4().hex}"
    dead_job_id = f"dead-{uuid4().hex}"
    try:
        first = await process_batch({"redis": redis}, job_id, n=5000, seed=20261128)
        second = await process_batch({"redis": redis}, job_id, n=5000, seed=20261128)
        assert first["processed"] == 5000
        assert second["processed"] == 5000

        progress = decode_hash(await redis.hgetall(progress_hash_key(job_id)))
        assert progress["status"] == "completed"
        assert int(progress["processed"]) == 5000
        assert int(progress["errors"]) == 302

        with patch("app.workers.tasks.verify_record", side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError, match="boom"):
                await process_batch({"redis": redis}, dead_job_id, n=10, seed=20261128)

        failed = decode_hash(await redis.hgetall(progress_hash_key(dead_job_id)))
        assert failed["status"] == "failed"
        dead_items = await redis.lrange(DEAD_LETTER_KEY, 0, -1)
        matching = [
            json.loads(item.decode("utf-8") if isinstance(item, bytes) else item)
            for item in dead_items
        ]
        assert any(
            entry["job_id"] == dead_job_id and "RuntimeError: boom" in entry["error"]
            for entry in matching
        )
    finally:
        await redis.delete(
            progress_hash_key(job_id),
            completed_chunks_key(job_id),
            cancel_flag_key(job_id),
            progress_hash_key(dead_job_id),
            completed_chunks_key(dead_job_id),
            cancel_flag_key(dead_job_id),
        )
        await redis.aclose(close_connection_pool=True)
