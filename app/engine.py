"""Async execution engine for the payroll workflow.

Why this module exists (W2, 2026-11-14)
--------------------------------------
The API used to call `payroll_graph.invoke(...)` from a synchronous route handler, against a
`SqliteSaver` built on a `sqlite3` connection opened at import time. That has two costs:

1. **The event loop is blocked.** `sqlite3` is a blocking driver: while it writes the checkpoint,
   every other request waits. A workflow API spends most of its life waiting — on a model, on a
   human approval — so a single blocking call serialises the whole process.
2. **The human gate holds a worker.** The approval interrupt can wait minutes. Synchronously that
   is a pinned thread; asynchronously the run is parked and the loop serves other runs.

This engine is the seam. It owns an `AsyncSqliteSaver` (aiosqlite underneath), a per-run thread id,
a concurrency bound, and a timeout. Routes call it with `await`; nothing on the request path opens a
blocking connection.

Design rules:
- **Per-run state only.** The engine holds no workflow state; each run is identified by its
  `thread_id` and persisted by the checkpointer.
- **Bounded.** `max_concurrency` caps simultaneous graph runs; excess waits rather than piling up.
- **Cancellable.** A timeout cancels the run and releases the slot; the engine stays usable.
- **Honest failures.** Unknown thread and not-awaiting-review are distinct exceptions, mapped to
  404/400 by the API, not swallowed into a 500.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from app.graph import build_payroll_graph
from app.models import PayrollInput


class EngineError(Exception):
    """Base class for engine failures the API can map to a status code."""


class ThreadNotFound(EngineError):
    """No checkpoint exists for the requested thread."""


class NotAwaitingReview(EngineError):
    """The thread exists but is not sitting at the human-approval interrupt."""


class EngineTimeout(EngineError):
    """The run exceeded the engine's timeout and was cancelled."""


@dataclass
class Outcome:
    """What a caller gets back from a check or a resume."""

    thread_id: str
    values: dict[str, Any] = field(default_factory=dict)
    paused: bool = False

    @property
    def status(self) -> str:
        return "paused_at_human_gate" if self.paused else "completed"


def _default_db_path() -> str:
    return os.environ.get("PAYROLL_CHECKPOINT_DB", "data/payroll_checkpoints.db")


class PayrollEngine:
    """Owns the compiled graph and the async checkpointer."""

    def __init__(
        self,
        db_path: Optional[str] = None,
        max_concurrency: int = 4,
        timeout: float = 30.0,
    ) -> None:
        self._db_path = db_path or _default_db_path()
        self._timeout = timeout
        self._sem = asyncio.Semaphore(max_concurrency)
        self._init_lock = asyncio.Lock()
        self._graph: Any = None
        self._conn: Optional[aiosqlite.Connection] = None

    # ------------------------------------------------------------------ lifecycle
    async def _ensure(self) -> Any:
        """Open the async checkpointer and compile the graph exactly once."""
        if self._graph is not None:
            return self._graph
        async with self._init_lock:
            if self._graph is not None:
                return self._graph
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = await aiosqlite.connect(self._db_path)
            saver = AsyncSqliteSaver(self._conn)
            self._graph = build_payroll_graph(checkpointer=saver)
        return self._graph

    async def aclose(self) -> None:
        if self._conn is not None:
            await self._conn.close()
        self._conn = None
        self._graph = None

    async def __aenter__(self) -> "PayrollEngine":
        await self._ensure()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _config(thread_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": thread_id}}

    @staticmethod
    def _initial_state(payload: PayrollInput) -> dict[str, Any]:
        return {
            "payroll_input": payload.model_dump(mode="json"),
            "employee_id": payload.employee_id,
            "gross_pay": payload.gross_pay,
            "regime": payload.regime,
            "audit_trail": [f"[init] Ingested payroll audit request for {payload.employee_id}"],
        }

    async def _paused(self, thread_id: str) -> bool:
        snapshot = await self._graph.aget_state(self._config(thread_id))
        tasks = getattr(snapshot, "tasks", ()) or ()
        return any(getattr(task, "interrupts", None) for task in tasks)

    async def _run(self, graph_input: Any, thread_id: str) -> dict[str, Any]:
        """Run one graph turn under the concurrency bound and the timeout."""
        async with self._sem:
            try:
                return await asyncio.wait_for(
                    self._graph.ainvoke(graph_input, config=self._config(thread_id)),
                    timeout=self._timeout,
                )
            except asyncio.TimeoutError as exc:
                raise EngineTimeout(f"run {thread_id} exceeded {self._timeout:g}s") from exc
            except asyncio.CancelledError:
                # Re-raised so callers see the cancellation; the semaphore is released by `async with`.
                raise

    # ------------------------------------------------------------------ API
    async def check(self, payload: PayrollInput, thread_id: Optional[str] = None) -> Outcome:
        """Start a run. Returns paused=True when the human gate was reached."""
        await self._ensure()
        thread_id = thread_id or f"payroll-thread-{uuid.uuid4().hex[:10]}"
        values = await self._run(self._initial_state(payload), thread_id)
        return Outcome(thread_id=thread_id, values=values, paused=await self._paused(thread_id))

    async def resume(
        self,
        thread_id: str,
        action: str,
        reviewer: str = "compliance_admin",
        notes: str = "",
    ) -> Outcome:
        """Resume a paused run with a human verdict."""
        await self._ensure()
        snapshot = await self._graph.aget_state(self._config(thread_id))
        if not getattr(snapshot, "values", None):
            raise ThreadNotFound(thread_id)
        if not await self._paused(thread_id):
            raise NotAwaitingReview(thread_id)
        verdict = {"action": action, "reviewer": reviewer, "reviewer_notes": notes}
        values = await self._run(Command(resume=verdict), thread_id)
        return Outcome(thread_id=thread_id, values=values, paused=False)

    async def snapshot(self, thread_id: str) -> dict[str, Any]:
        """Inspect a thread without changing it."""
        await self._ensure()
        state = await self._graph.aget_state(self._config(thread_id))
        values = getattr(state, "values", None)
        if not values:
            raise ThreadNotFound(thread_id)
        return {
            "thread_id": thread_id,
            "next_nodes": list(getattr(state, "next", ()) or ()),
            "values": values,
            "is_interrupted": await self._paused(thread_id),
        }


_engine: Optional[PayrollEngine] = None


def get_engine() -> PayrollEngine:
    """FastAPI dependency. One engine per process; tests override this."""
    global _engine
    if _engine is None:
        _engine = PayrollEngine()
    return _engine
