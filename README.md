# Autonomous Payroll & Compliance Workflow Studio

**A personal learning capstone, not a product.** I built this to learn LangGraph, FastAPI,
human-in-the-loop checkpoints and async job queues by rebuilding a payroll-compliance workflow from
first principles. It is public so the work can be read, run and checked.

Nothing here comes from an employer. The rules are public Indian statutory law (ESI ceiling, EPF,
Section 80C, old and new tax regime), every payroll record is synthetic, and no customer data or
employer code is involved. It is offered as no service and has never processed a real payroll.

## What it demonstrates

- **A deterministic rules engine** that computes the statutory baseline before any model is involved,
  so the LLM never decides a number: ESI eligibility and rate, EPF with the effective-dated ceiling,
  80C limits, regime conflicts, and net-pay sanity.
- **A real human gate.** Flagged anomalies stop the graph at a LangGraph `interrupt`; state is
  checkpointed to SQLite, survives a process restart, and resumes only when a person approves.
- **A contract around the model.** Structured output with a Pydantic schema and a deterministic
  fallback, so a missing or malformed model response cannot invent a deduction.
- **An async batch boundary.** 5,000-record compliance batches run in an ARQ worker behind a
  `202 Accepted` job contract, with progress, idempotent chunk retries and cancellation.
- **Evals that assert behaviour**, not just that code ran: the gate, the deduction invariance, the
  persistence and the batch verifier.
- **A small container**: a multi-stage image cut from 411MB to 319MB, run as a non-root user, published
  by CI rather than built by hand.

## What is real, and what is not

| Real, and checkable in this repo | Not claimed |
|---|---|
| The rules engine, the interrupt, the checkpoint, the job API, the tests | A production payroll system, or one that has filed anything |
| 62 passing tests, 7 skipped on a machine without Redis (the seven are the ARQ integration tests) | Coverage of every Indian statutory edge case |
| Measured batch and latency numbers in `docs/w3-measurements.md` | A multi-tenant service, auth, or customer data |
| A multi-arch image published to GHCR by CI | Any employer code, data, or customer information |

## Repository map

| Path | What it is |
|---|---|
| `app/` | The shipped slice: FastAPI service, LangGraph state machine, statutory tools, job router and worker |
| `labs/L1…L9` | Hand-written learning layers, one concept per folder, each with its own test. The study record, not the product |
| `docs/` | The W3 async/jobs guide, the measured numbers, and the interview defence guide |
| `tests/` | The application suite. `pytest -q` from the repo root |
| `scripts/` | Measurement helpers used to produce the numbers in `docs/` |

## Start here

1. `docs/w3-async-jobs-guide.md` — what the async boundary is, why each piece exists, and how to run it.
2. `docs/INTERVIEW_GUIDE.md` — the architecture explained, with the questions it is designed to survive.
3. `labs/README.md` — how the layers were built and what "done" meant for each.

---

## Architecture Overview

```
                        +---------------------------------------+
                        |  Incoming Payroll Payload (JSON)      |
                        +-------------------+-------------------+
                                            |
                                            v
                                  [ validate_statutory ]
                                  (ESI 21k check, 80C)
                                            |
                                            v
                                  [ analyze_anomalies ]
                                  (Statutory synthesis)
                                            |
                         +------------------+------------------+
                         |                                     |
               (No anomalies detected)                 (Anomalies flagged)
                         |                                     |
                         v                                     v
                       [ END ]                    [ human_approval_gate ]
                     (Approved)                     (LangGraph Interrupt)
                                                               |
                                                   (Persisted in Checkpoint)
                                                               |
                                                   (Human Approves/Rejects)
                                                               |
                                                               v
                                                            [ END ]
```

---

## Quickstart & Setup

This project uses Python 3.12 and `uv` for fast package management.

### 1. Environment Setup

```bash
cd autopay-capstone

# Create the environment and install from the committed lockfile, with the dev extra
uv sync --extra dev
```

`requirements.txt` is kept in step with `pyproject.toml` for anyone who prefers pip:
`uv pip install -r requirements.txt`.

### 2. Run the Tests

```bash
.venv/bin/pytest -q
```

Deterministic and offline: **62 passed, 7 skipped** on a machine with no Redis (the seven are the ARQ
integration tests, which need `REDIS_URL`). The correctness evals alone are `tests/test_eval.py`.

### 3. Start the FastAPI Server

```bash
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

---

## API Usage & cURL Examples

### 1. Health Check (`GET /health`)

```bash
curl -X GET http://localhost:8000/health
```

**Response:**
```json
{
  "status": "healthy",
  "service": "autopay-studio",
  "version": "0.1.0"
}
```

---

### 2. Check Clean Payroll (`POST /check`) - Auto Approved

Employee earning ₹20,000 gross with 0.75% ESI deduction (₹150.00):

```bash
curl -X POST http://localhost:8000/check \
  -H "Content-Type: application/json" \
  -d '{
    "employee_id": "EMP-101",
    "employee_name": "Aarav Sharma",
    "gross_pay": 20000.0,
    "basic_pay": 10000.0,
    "esi_eligible": true,
    "regime": "new",
    "investment_80c": 0.0,
    "declared_esi_deduction": 150.0
  }'
```

**Response:**
```json
{
  "thread_id": "payroll-thread-c1d4a8f9b2",
  "employee_id": "EMP-101",
  "decision": "approved",
  "status": "completed",
  "anomalies": [],
  "reasoning": "Payroll draft for employee EMP-101 (Gross: ₹20,000.00) satisfies all statutory compliance rules. ESI deduction, EPF, and Tax Regime rules verified. Auto-approved.",
  "statutory_breakdown": {
    "gross_pay": 20000.0,
    "basic_pay": 10000.0,
    "esi_applicable": true,
    "computed_employee_esi": 150.0,
    "computed_employer_esi": 650.0,
    "esi_wage_ceiling": 21000.0,
    "regime": "new",
    "allowable_80c_monthly": 0.0,
    "computed_employee_pf": 1200.0,
    "total_statutory_deductions": 1350.0,
    "estimated_net_pay": 18650.0
  },
  "requires_human_action": false
}
```

---

### 3. Check Anomalous Payroll (`POST /check`) - Pauses at Human Gate

Employee earning ₹45,000 with improper ESI deduction and Section 80C claimed in New Tax Regime:

```bash
curl -X POST http://localhost:8000/check \
  -H "Content-Type: application/json" \
  -d '{
    "employee_id": "EMP-102",
    "employee_name": "Priya Patel",
    "gross_pay": 45000.0,
    "basic_pay": 22500.0,
    "esi_eligible": true,
    "regime": "new",
    "investment_80c": 10000.0,
    "declared_esi_deduction": 337.50
  }'
```

**Response:**
```json
{
  "thread_id": "payroll-thread-98b7a6e123",
  "employee_id": "EMP-102",
  "decision": "review",
  "status": "paused_at_human_gate",
  "anomalies": [
    {
      "rule_id": "RULE-ESI-001",
      "severity": "CRITICAL",
      "category": "ESI_COMPLIANCE",
      "message": "Gross wage ₹45,000.00 exceeds statutory ceiling of ₹21,000.00. Employee is statutory-exempt, but draft payslip deducts ESI ₹337.50.",
      "expected_value": 0.0,
      "actual_value": 337.5
    },
    {
      "rule_id": "RULE-TAX-001",
      "severity": "CRITICAL",
      "category": "TAX_REGIME",
      "message": "Employee selected 'New Tax Regime' (Sec 115BAC) which disallows Chapter VI-A deductions, but claimed Section 80C investment of ₹10,000.00/month.",
      "expected_value": 0.0,
      "actual_value": 10000.0
    }
  ],
  "reasoning": "Flagged 2 compliance issue(s) (2 CRITICAL, 0 WARNING) for employee EMP-102...",
  "requires_human_action": true
}
```

---

### 4. Human-in-the-Loop Override / Approval (`POST /review/resolve`)

Resume the paused LangGraph checkpoint thread:

```bash
curl -X POST http://localhost:8000/review/resolve \
  -H "Content-Type: application/json" \
  -d '{
    "thread_id": "payroll-thread-98b7a6e123",
    "action": "approve",
    "reviewer": "faisal_compliance_lead",
    "reviewer_notes": "Employee verified under 6-month contribution continuity exception and declared 80C under manual IT correction."
  }'
```

---

## Deliverables Summary

- **FastAPI Core**: `app/main.py`
- **LangGraph State Graph**: `app/graph.py`
- **Async Engine + checkpointer**: `app/engine.py`
- **Statutory Rules Engine**: `app/tools.py`
- **Pydantic Schemas**: `app/models.py`
- **Batch jobs**: `app/jobs/batch.py`, `app/routers/jobs.py`, `app/workers/`
- **Tests**: `tests/` (evals in `tests/test_eval.py`, jobs in `tests/test_jobs_*.py`)
- **Interview Defense Guide**: `docs/INTERVIEW_GUIDE.md` (deep architectural explanations and 15 QA pairs)
- **Async/jobs guide**: `docs/w3-async-jobs-guide.md`

### API surface

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness, including during a running batch |
| POST | `/check` | Audit one payroll record; returns approved, or pauses at the human gate |
| POST | `/review/resolve` | Resume an interrupted review with a human decision |
| GET | `/graph/state/{thread_id}` | Inspect the paused state of a thread |
| POST | `/api/v1/compliance/batch-verify` | Enqueue a 5,000-record batch (`202` + `job_id`) |
| GET | `/api/v1/jobs/{job_id}/status` | Progress, counts and result for a job |
| POST | `/api/v1/jobs/{job_id}/cancel` | Idempotent cancellation |
