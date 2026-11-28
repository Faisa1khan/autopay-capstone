# W3 measurements — async batch boundary

Measured 2026-11-28 on the VPS (aarch64, Python 3.12.3, Redis 7.4.11 in Docker on
`127.0.0.1:6380`, uvicorn + a real `arq` worker as separate processes).
Branch `feat/arq-jobs`, commits `69602e2` (pure batch) and `5fc3500` (worker + contract).

The measurement script is `scripts/measure_pure_batch.py` for the pure path; the live
HTTP numbers came from a 50-POST run plus one 5,000-record and one 100,000-record job.

## 1. Request path — 202 latency (n = 50 POSTs, sequential, warm pool)

| p50 | p95 | max |
|---|---|---|
| 2.87 ms | 3.98 ms | 4.92 ms |

Target was sub-15 ms. The route only enqueues: one `enqueue_job` on the shared pool from
the lifespan. No record is verified on the request path.

## 2. Pure path — the compute floor (single thread)

`generate_batch(5000)` 46.2 ms · `verify_record` over all 5,000 41.9 ms · 119,376 records/s ·
302 violations across 4 codes (107 PF mismatch, 77 ESI above ceiling, 68 ESI mismatch,
50 invalid net pay).

**Consequence:** 5,000 records is ~42 ms of CPU. Sharding is not a throughput measure
here — chunking exists so the loop yields (cancellation, progress), not so it is fast.

## 3. Batch to terminal

| batch | wall time | processed | errors | notes |
|---|---|---|---|---|
| 5,000 | 1,334 ms | 5,000 | 302 | ~1.2 s of this is ARQ pickup (poll interval) + 20 chunk round-trips, not compute |
| 100,000 | 9,632 ms | 100,000 | 6,053 | 400 chunks, 10,383 records/s — Redis round-trips now dominate |

Both reached `status=completed`, `progress=100`, and `processed == total`.

## 4. Non-blocking proof — `/health` while the batch runs

| window | probes | p50 | p95 | max |
|---|---|---|---|---|
| idle | 50 | 1.74 ms | 2.72 ms | 4.10 ms |
| during a 100,000-record batch | 1,703 | 1.88 ms | 2.74 ms | 17.09 ms |

p95 is flat to within 0.02 ms. One 17 ms outlier, no sustained drift. This is the
number the sitting exists to produce: the HTTP process is unaffected while the worker
burns through the batch.

Why 100,000 and not 5,000: a 42 ms stall cannot be distinguished from noise by any
`/health` measurement. 100,000 records is ~0.9 s of CPU and the API's own request cap
(`n <= 100_000`), so it is the largest honest in-product proof available. At 5,000 the
boundary is still real, but it is proven structurally (202 + separate process), not by
a latency delta.

## 5. Cancellation at ~40 %

Cancel requested at `progress=40`; final state:

```json
{"status": "cancelled", "progress": 40, "processed": 40500, "total": 100000, "errors": 2454}
```

`processed` froze at 40,500 (40.5 %), and a second cancel returned `200` — idempotent, no 500.

## 6. Worker restart — what was observed, and what is documented

- **Observed:** a job enqueued while no worker was running stayed `queued` across a
  `SIGKILL` of the worker and completed normally when a worker came back. The queue
  survives process death; nothing is lost on the API side.
- **Not cleanly observed:** killing the worker *mid-chunk* and watching ARQ re-queue the
  in-progress job. ARQ re-queues an in-progress job only after `job_timeout` (300 s in
  `WorkerSettings`), which is longer than this session budgeted. The behaviour is ARQ's
  documented "pessimistic execution": the job stays in progress until the timeout, then
  runs again — which is exactly why the chunk set (`job:<id>:chunks`) exists, so a second
  run skips chunks already recorded instead of double-counting `processed`.
- **Correction worth keeping:** this sitting's brief said a killed worker means the job
  "runs again" immediately. It does not — it runs again after the timeout expires. The
  idempotency requirement is unchanged; the timing claim was wrong.

## Known debt

The independent re-run on a machine that did not author the code is **owed**. The VPS is
both author and verifier for this sitting, so these numbers are self-verified.
