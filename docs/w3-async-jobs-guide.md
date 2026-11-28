# W3 — Async batch boundary: what we built, why, and how to use it

This is the guide for the `feat/arq-jobs` branch. It exists so a future session (or an
interviewer) can read one page and understand the shape, the reason for each piece, and
the exact commands to run it.

Branch: `feat/arq-jobs`, cut from `feat/fastapi-async` (`c77bf38`).
Sitting record and measured numbers: `docs/w3-measurements.md`.

---

## 1. The problem this layer solves

A compliance batch of 5,000 records cannot be verified inside an HTTP request. It is pure
CPU work (no waiting on a network), so `async def` around it buys nothing: the event loop
only switches tasks at an `await`, and a tight loop never yields. Every other request
queues behind it, and the client waits for a response that has no business being that
large.

So the work leaves the request:

```
POST /api/v1/compliance/batch-verify   -> 202 {job_id, status_url}     (enqueue only)
GET  /api/v1/jobs/{job_id}/status      -> {status, progress, processed, total, errors}
POST /api/v1/jobs/{job_id}/cancel      -> 200/202, idempotent
```

States: `queued -> in_progress -> completed | cancelled | failed`.

## 2. Why ARQ and not `BackgroundTasks`

| | `BackgroundTasks` | ARQ + Redis |
|---|---|---|
| Runs in | the API process | a separate worker process |
| Survives an API restart | no — the task dies with the process | yes — it is in a Redis queue |
| Retries | none | pessimistic: the job is re-run |
| Progress visible to a poller | no | yes, via the status hash |
| Right for | fire-and-forget work you accept losing (analytics ping, email you won't chase) | durable work whose result someone waits for |

Background work that must not be lost belongs in a queue with a worker. That is the whole
argument for the extra process.

## 3. The files

| Path | Owns |
|---|---|
| `app/jobs/batch.py` | `generate_batch(n=5000, seed)` — deterministic records; `verify_record(record)` — pure, returns violation codes; `summarise(records)` |
| `app/workers/settings.py` | `WorkerSettings` — `functions`, `redis_settings` from `REDIS_URL`, `max_jobs`, `job_timeout`, `keep_result`, `allow_abort_jobs` |
| `app/workers/tasks.py` | `process_batch` — chunks of 250, progress hash, idempotent chunk set, cancellation, dead-letter |
| `app/routers/jobs.py` | the three routes, the shared Redis pool in the lifespan, the ARQ status fallback |
| `app/main.py` | wires the router and the lifespan |
| `tests/test_jobs_batch.py` | determinism, purity (AST check), stable violation counts |
| `tests/test_jobs_api.py` | real Redis + in-process ARQ worker: 202, completion, cancel, idempotent cancel, 404; skips when `REDIS_URL` is unset |
| `scripts/measure_pure_batch.py` | the compute floor: generation vs verification time over 5,000 records |

## 4. Three design decisions worth defending

**The queue carries `(n, seed)`, not 5,000 records.** `generate_batch` is pure and
deterministic, so the worker rebuilds the batch. Serialising thousands of Pydantic models
into Redis makes the payload megabytes and re-delivers all of it on every retry.

**Chunking exists for yielding, not throughput.** 5,000 records verify in ~42 ms
(119,376 rec/s). The batch is not slow; chunking exists so the loop awaits a real Redis
write between chunks, which is what creates a cancellation point and a progress number.
ARQ has no concept of "40% done" — only the chunk loop can produce one.

**Idempotency is per chunk, and it commits with the counter.** The completed-chunk set and
the `processed`/`errors` counters are written in one transaction. A retried job skips the
chunks already recorded, so `processed` cannot double-count. ARQ is pessimistic: a job
that was interrupted runs again, so this is not optional.

Also deliberate: one Redis pool, created in the app lifespan. A connection per request is
the usual reason a 202 stops being fast.

## 5. Run it on a laptop

Prerequisites: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker.

```bash
# 1. clone and enter the branch
git clone git@github.com:Faisa1khan/autopay-capstone.git
cd autopay-capstone
git checkout feat/arq-jobs

# 2. environment — Python 3.12 and the dev extras
#    (plain `uv sync` installs no pytest: dev is an optional dependency group)
uv venv --python 3.12
uv sync --extra dev

# 3. Redis (compose.yaml lives on feat/docker-containerise, NOT on this branch)
docker run -d --name capstone-redis -p 6379:6379 redis:7-alpine
docker exec capstone-redis redis-cli ping        # expect PONG

# 4. the suite — 91 passed with Redis, 84 passed + 7 skipped without
REDIS_URL=redis://127.0.0.1:6379/0 .venv/bin/python -m pytest tests labs -q

# 5. the compute floor
.venv/bin/python scripts/measure_pure_batch.py
#   generation_ms=46.18  verify_total_ms=41.88  records_per_sec=119376.30
#   total_violations=302 distinct_codes=4
```

Port note: if something else already owns 6379 (another project's Redis), publish the
container elsewhere — `-p 6380:6379` — and use `REDIS_URL=redis://127.0.0.1:6380/0`.

### Run the two processes

```bash
# terminal A — API
export REDIS_URL=redis://127.0.0.1:6379/0
.venv/bin/uvicorn app.main:app --reload --port 8000

# terminal B — worker
export REDIS_URL=redis://127.0.0.1:6379/0
.venv/bin/arq app.workers.settings.WorkerSettings
```

Both need the **same** `REDIS_URL`, including the database index. If the worker points at
a different DB you get the confusing failure where the API says `queued` forever and the
worker logs "0 jobs".

### Drive it

```bash
# enqueue
curl -s -X POST localhost:8000/api/v1/compliance/batch-verify \
  -H 'content-type: application/json' -d '{"n":5000}' | tee /tmp/job.json

JOB=$(python3 -c "import json;print(json.load(open('/tmp/job.json'))['job_id'])")

# poll
curl -s localhost:8000/api/v1/jobs/$JOB/status

# cancel (idempotent — a second call still answers 200)
curl -s -X POST localhost:8000/api/v1/jobs/$JOB/cancel
```

Expected status payload: `{"status":"completed","progress":100,"processed":5000,"total":5000,"errors":302}`.

## 6. Traps, in the order they bit us

1. **`uv sync` alone has no pytest.** `dev = [...]` is an optional dependency group; use `--extra dev`.
2. **Default Python is too new.** uv picked 3.14; the project targets 3.12 (`uv venv --python 3.12`).
3. **`compose.yaml` is not on this branch.** The Docker/CI work lives on `feat/docker-containerise` and was never merged into `feat/fastapi-async`, so `docker compose up -d redis` fails here. Run Redis as a plain container.
4. **A Redis flag alone is not cancellation.** ARQ's abort works only when the worker has `allow_abort_jobs = True`; the flag is what the chunk loop checks between iterations. The actual interruption is `asyncio.CancelledError` delivered at an `await`.
5. **Swallowing `CancelledError` reports `completed`.** Catch it, write `cancelled` with the frozen count (under `asyncio.shield` so the write is not cancelled too), then re-raise.
6. **A killed worker does not retry immediately.** An in-progress job is only re-queued after `job_timeout` (300 s in `WorkerSettings`), not on restart — which is exactly why chunk writes must be idempotent.
7. **Status can vanish before the client polls.** Our status hash and ARQ's result have separate TTLs. Hash gone + result present → the route falls back to the result; **both** gone → `404`. A late poller must treat that as unknown, not as failure.

## 7. Where this lands next

W4 replaces Arrivo's polling `live-queue-position-bar` with `text/event-stream`. The batch
boundary built here (worker, progress, cancellation) is the producer side of that stream:
progress becomes an event instead of a polled number.
