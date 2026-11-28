"""Async job submission, status polling, and cancellation endpoints backed by ARQ + Redis."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import os
from typing import Literal
from uuid import uuid4

from arq.connections import ArqRedis, RedisSettings, create_pool
from arq.jobs import Job, JobStatus
from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.workers.tasks import (
    KEEP_RESULT_SECONDS,
    cancel_flag_key,
    decode_hash,
    progress_hash_key,
)

JobState = Literal["queued", "in_progress", "completed", "cancelled", "failed"]
TERMINAL_STATUSES = {"completed", "cancelled", "failed"}

router = APIRouter(tags=["Batch Compliance Jobs"])


class BatchVerifyRequest(BaseModel):
    """Parameters for deterministic batch compliance verification."""

    n: int = Field(default=5000, ge=0, le=100_000)
    seed: int = 20261128


class BatchVerifyAcceptedResponse(BaseModel):
    """202 response payload for an enqueued compliance batch job."""

    job_id: str
    status_url: str


class JobStatusResponse(BaseModel):
    """Progress and terminal status payload for a batch job."""

    status: JobState
    progress: int = Field(ge=0, le=100)
    processed: int = Field(ge=0)
    total: int = Field(ge=0)
    errors: int = Field(ge=0)


class JobCancelResponse(BaseModel):
    """Response payload for cooperative + ARQ job cancellation."""

    job_id: str
    status: str


@asynccontextmanager
async def redis_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create a single ARQ Redis pool on startup and close it cleanly on shutdown."""
    pool: ArqRedis | None = None
    if "REDIS_URL" in os.environ:
        pool = await create_pool(RedisSettings.from_dsn(os.environ["REDIS_URL"]))
    app.state.redis_pool = pool
    try:
        yield
    finally:
        if pool is not None:
            await pool.aclose(close_connection_pool=True)
        app.state.redis_pool = None


async def get_redis_pool(request: Request) -> ArqRedis:
    """Return the shared lifespan-managed ARQ Redis pool."""
    pool: ArqRedis | None = getattr(request.app.state, "redis_pool", None)
    if pool is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis pool is not initialized (REDIS_URL is unset or lifespan not active).",
        )
    return pool


@router.post(
    "/api/v1/compliance/batch-verify",
    response_model=BatchVerifyAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_batch_verify(
    payload: BatchVerifyRequest | None = Body(default=None),
    redis: ArqRedis = Depends(get_redis_pool),
) -> BatchVerifyAcceptedResponse:
    """Enqueue a compliance batch verification job and immediately return 202."""
    params = payload or BatchVerifyRequest()
    job_id = uuid4().hex
    job = await redis.enqueue_job(
        "process_batch",
        job_id,
        params.n,
        params.seed,
        _job_id=job_id,
    )
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job '{job_id}' already exists.",
        )
    return BatchVerifyAcceptedResponse(
        job_id=job_id,
        status_url=f"/api/v1/jobs/{job_id}/status",
    )


@router.get(
    "/api/v1/jobs/{job_id}/status",
    response_model=JobStatusResponse,
)
async def get_job_status(
    job_id: str,
    redis: ArqRedis = Depends(get_redis_pool),
) -> JobStatusResponse:
    """Return current progress or terminal state for a batch job."""
    raw = await redis.hgetall(progress_hash_key(job_id))
    if raw:
        data = decode_hash(raw)
        raw_status = data.get("status", "in_progress")
        mapped_status: JobState = (
            raw_status
            if raw_status in {"queued", "in_progress", "completed", "cancelled", "failed"}
            else "failed"
        )
        return JobStatusResponse(
            status=mapped_status,
            progress=int(data.get("progress", "0")),
            processed=int(data.get("processed", "0")),
            total=int(data.get("total", "0")),
            errors=int(data.get("errors", "0")),
        )

    job = Job(job_id, redis=redis)
    arq_status = await job.status()
    if arq_status == JobStatus.not_found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job '{job_id}' not found.",
        )

    if arq_status in (JobStatus.queued, JobStatus.deferred):
        is_cancelled = await redis.exists(cancel_flag_key(job_id))
        info = await job.info()
        total = int(info.args[1]) if info and len(info.args) >= 2 else 0
        return JobStatusResponse(
            status="cancelled" if is_cancelled else "queued",
            progress=0,
            processed=0,
            total=total,
            errors=0,
        )

    if arq_status == JobStatus.in_progress:
        return JobStatusResponse(
            status="in_progress",
            progress=0,
            processed=0,
            total=0,
            errors=0,
        )

    # JobStatus.complete fallback if the progress hash is absent
    result_info = await job.result_info()
    if result_info is not None and isinstance(result_info.result, asyncio.CancelledError):
        return JobStatusResponse(status="cancelled", progress=0, processed=0, total=0, errors=0)
    if result_info is not None and result_info.success:
        res = result_info.result if isinstance(result_info.result, dict) else {}
        total = int(res.get("total", 0))
        processed = int(res.get("processed", total))
        errors = int(res.get("errors", 0))
        return JobStatusResponse(
            status="completed",
            progress=100,
            processed=processed,
            total=total,
            errors=errors,
        )
    return JobStatusResponse(status="failed", progress=0, processed=0, total=0, errors=0)


@router.post(
    "/api/v1/jobs/{job_id}/cancel",
    response_model=JobCancelResponse,
)
async def cancel_job(
    job_id: str,
    redis: ArqRedis = Depends(get_redis_pool),
) -> JSONResponse:
    """Request cooperative and ARQ cancellation for a batch job idempotently."""
    raw = await redis.hgetall(progress_hash_key(job_id))
    job = Job(job_id, redis=redis)
    arq_status = await job.status()

    if not raw and arq_status == JobStatus.not_found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job '{job_id}' not found.",
        )

    current_status = decode_hash(raw).get("status") if raw else None

    await redis.set(cancel_flag_key(job_id), "1", ex=KEEP_RESULT_SECONDS)
    try:
        await job.abort(timeout=0.05, poll_delay=0.01)
    except asyncio.TimeoutError:
        pass

    if current_status in TERMINAL_STATUSES:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"job_id": job_id, "status": current_status},
        )

    # Re-read status in case the worker transitioned to cancelled during abort()
    updated_raw = await redis.hgetall(progress_hash_key(job_id))
    updated_status = decode_hash(updated_raw).get("status") if updated_raw else None
    if updated_status in TERMINAL_STATUSES:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"job_id": job_id, "status": updated_status},
        )

    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={"job_id": job_id, "status": "cancelling"},
    )
