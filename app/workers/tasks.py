"""ARQ worker tasks for chunked, idempotent batch compliance verification."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from app.jobs.batch import generate_batch, verify_record

CHUNK_SIZE = 250
KEEP_RESULT_SECONDS = 3600
DEAD_LETTER_KEY = "jobs:dead"


def progress_hash_key(job_id: str) -> str:
    """Return the Redis hash key tracking progress for a batch job."""
    return f"job:{job_id}"


def completed_chunks_key(job_id: str) -> str:
    """Return the Redis set key tracking completed chunk indexes for idempotency."""
    return f"job:{job_id}:chunks"


def cancel_flag_key(job_id: str) -> str:
    """Return the Redis key used for cooperative job cancellation."""
    return f"job:{job_id}:cancel"


def decode_hash(raw: dict[bytes | str, bytes | str]) -> dict[str, str]:
    """Decode Redis hash keys and values into UTF-8 strings."""
    return {
        (k.decode("utf-8") if isinstance(k, bytes) else k): (
            v.decode("utf-8") if isinstance(v, bytes) else v
        )
        for k, v in raw.items()
    }


def _compute_progress(processed: int, total: int) -> int:
    if total <= 0:
        return 100
    return min(100, int((processed * 100) // total))


async def _write_progress(
    redis: Any,
    job_id: str,
    *,
    status: str,
    progress: int,
    processed: int,
    total: int,
    errors: int,
    ttl: int,
) -> None:
    key = progress_hash_key(job_id)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.hset(
            key,
            mapping={
                "status": status,
                "progress": str(progress),
                "processed": str(processed),
                "total": str(total),
                "errors": str(errors),
            },
        )
        pipe.expire(key, ttl)
        await pipe.execute()


async def process_batch(
    ctx: dict[str, Any],
    job_id: str,
    n: int = 5000,
    seed: int = 20261128,
) -> dict[str, Any]:
    """Verify a deterministic compliance batch in 250-record chunks.

    The batch is rebuilt inside the worker from ``(n, seed)`` via ``generate_batch``
    rather than serialized into the ARQ queue payload. Because ``generate_batch`` is
    pure and deterministic, passing two scalars keeps Redis queue payloads tiny and
    avoids pickling thousands of Pydantic models across the broker.
    """
    redis = ctx["redis"]
    ttl = int(ctx.get("keep_result", KEEP_RESULT_SECONDS))
    p_key = progress_hash_key(job_id)
    c_key = completed_chunks_key(job_id)
    x_key = cancel_flag_key(job_id)

    existing = decode_hash(await redis.hgetall(p_key))
    processed = int(existing.get("processed", "0"))
    errors = int(existing.get("errors", "0"))
    total = int(existing.get("total", str(n))) if existing else n

    try:
        if await redis.exists(x_key):
            raise asyncio.CancelledError()

        await _write_progress(
            redis,
            job_id,
            status="in_progress",
            progress=_compute_progress(processed, total) if total > 0 else 0,
            processed=processed,
            total=total,
            errors=errors,
            ttl=ttl,
        )

        records = generate_batch(n=n, seed=seed)
        total = len(records)

        for chunk_idx, start in enumerate(range(0, total, CHUNK_SIZE)):
            if await redis.exists(x_key):
                raise asyncio.CancelledError()

            if await redis.sismember(c_key, str(chunk_idx)):
                continue

            chunk = records[start : start + CHUNK_SIZE]
            chunk_errors = sum(1 for record in chunk if verify_record(record))

            next_processed = processed + len(chunk)
            next_errors = errors + chunk_errors
            next_progress = _compute_progress(next_processed, total)

            async with redis.pipeline(transaction=True) as pipe:
                pipe.sadd(c_key, str(chunk_idx))
                pipe.expire(c_key, ttl)
                pipe.hset(
                    p_key,
                    mapping={
                        "status": "in_progress",
                        "progress": str(next_progress),
                        "processed": str(next_processed),
                        "total": str(total),
                        "errors": str(next_errors),
                    },
                )
                pipe.expire(p_key, ttl)
                await pipe.execute()

            processed = next_processed
            errors = next_errors

        if await redis.exists(x_key):
            raise asyncio.CancelledError()

        await _write_progress(
            redis,
            job_id,
            status="completed",
            progress=100,
            processed=processed,
            total=total,
            errors=errors,
            ttl=ttl,
        )
        return {
            "job_id": job_id,
            "status": "completed",
            "processed": processed,
            "total": total,
            "errors": errors,
        }
    except asyncio.CancelledError:
        await asyncio.shield(
            _write_progress(
                redis,
                job_id,
                status="cancelled",
                progress=_compute_progress(processed, total) if total > 0 else 0,
                processed=processed,
                total=total,
                errors=errors,
                ttl=ttl,
            )
        )
        raise
    except Exception as exc:
        await _write_progress(
            redis,
            job_id,
            status="failed",
            progress=_compute_progress(processed, total) if total > 0 else 0,
            processed=processed,
            total=total,
            errors=errors,
            ttl=ttl,
        )
        dead_payload = json.dumps(
            {
                "job_id": job_id,
                "n": n,
                "seed": seed,
                "error": f"{type(exc).__name__}: {exc}",
            }
        )
        await redis.rpush(DEAD_LETTER_KEY, dead_payload)
        raise
