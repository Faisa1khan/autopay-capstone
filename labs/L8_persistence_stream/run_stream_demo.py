#!/usr/bin/env python3
"""
Demonstration script for Layer L8:
Demonstrates per-node streaming execution and SQLite file-backed thread resumption.
"""

import os
import sys
import sqlite3
from pathlib import Path
from datetime import date
import time

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from labs.L8_persistence_stream.graph import build_l8_graph, L8PayrollState


def run_stream_demonstration():
    db_file = REPO_ROOT / "labs" / "L8_persistence_stream" / "demo_checkpoints.db"
    if db_file.exists():
        db_file.unlink()

    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    saver = SqliteSaver(conn)
    graph = build_l8_graph(checkpointer=saver)

    print("=" * 70)
    print("Layer L8: Persistence & Real-Time Streaming Demonstration")
    print(f"Checkpointer: SqliteSaver ({db_file.name})")
    print("=" * 70)

    # -----------------------------------------------------------------
    # Demonstration 1: Streaming a clean auto-approved payroll run
    # -----------------------------------------------------------------
    print("\n>>> [1] Streaming Clean Payroll Run (Auto-Approved)...")
    clean_payload: L8PayrollState = {
        "employee_id": "EMP-STREAM-001",
        "gross_pay": 50000.0,
        "basic_pay": 25000.0,
        "regime": "new",
        "investment_80c": 0.0,
        "pay_date": date(2026, 9, 20),
        "declared_epf_deduction": 3000.0,
        "statutory_epf": 0.0,
        "anomalies": [],
        "risk_summary": None,
        "recommended_action": None,
        "review_source": None,
        "human_decision": None,
        "reviewer": None,
        "reviewer_notes": None,
    }

    config_clean = {"configurable": {"thread_id": "thread-clean-001"}}

    # In stream_mode="updates", each event is pushed as each node completes
    for update in graph.stream(clean_payload, config=config_clean, stream_mode="updates"):
        for node_name, state_patch in update.items():
            print(f"  ⚡ [STREAM EVENT] Node '{node_name}' finished!")
            if node_name == "validate_statutory":
                print(f"     -> Calculated statutory EPF: ₹{state_patch['statutory_epf']:.2f}")
                print(f"     -> Flagged anomalies: {len(state_patch['anomalies'])}")
            elif node_name == "llm_review":
                print(f"     -> Recommended action: {state_patch['recommended_action']}")
                print(f"     -> Risk summary: {state_patch['risk_summary']}")

    # -----------------------------------------------------------------
    # Demonstration 2: Streaming an anomalous payroll run (Pauses at HITL)
    # -----------------------------------------------------------------
    print("\n>>> [2] Streaming Anomalous Payroll Run (Halts at Human Gate)...")
    anomalous_payload: L8PayrollState = {
        "employee_id": "EMP-STREAM-002",
        "gross_pay": 60000.0,
        "basic_pay": 30000.0,
        "regime": "new",
        "investment_80c": 10000.0,  # Violation in New Tax Regime!
        "pay_date": date(2026, 9, 20),
        "declared_epf_deduction": 1800.0,  # Outdated EPF deduction!
        "statutory_epf": 0.0,
        "anomalies": [],
        "risk_summary": None,
        "recommended_action": None,
        "review_source": None,
        "human_decision": None,
        "reviewer": None,
        "reviewer_notes": None,
    }

    config_anomalous = {"configurable": {"thread_id": "thread-paused-002"}}

    for update in graph.stream(anomalous_payload, config=config_anomalous, stream_mode="updates"):
        for node_name, state_patch in update.items():
            if node_name == "__interrupt__":
                print(f"  🛑 [PAUSE EVENT] Execution halted by interrupt()!")
                print(f"     -> Interrupt payload: {state_patch[0].value['reason']}")
            else:
                print(f"  ⚡ [STREAM EVENT] Node '{node_name}' finished!")

    # -----------------------------------------------------------------
    # Demonstration 3: Resuming the thread from SQLite persistence
    # -----------------------------------------------------------------
    print("\n>>> [3] Resuming Paused Thread from SQLite Checkpointer...")
    # Verify the paused state exists in the database
    current_state = graph.get_state(config_anomalous)
    print(f"  State on disk: next={current_state.next}, employee={current_state.values['employee_id']}")

    # Human reviewer submits approval
    for update in graph.stream(
        Command(resume={
            "action": "approved",
            "reviewer": "faisal_compliance_lead",
            "notes": "Verified transition waiver under HR policy amendment.",
        }),
        config=config_anomalous,
        stream_mode="updates",
    ):
        for node_name, state_patch in update.items():
            print(f"  ⚡ [STREAM EVENT] Node '{node_name}' finished!")
            if node_name == "human_approval_gate":
                print(f"     -> Human decision: {state_patch['human_decision']}")
                print(f"     -> Sign-off reviewer: {state_patch['reviewer']}")
                print(f"     -> Notes: {state_patch['reviewer_notes']}")

    final_state = graph.get_state(config_anomalous)
    print(f"\n  Final State on disk: next={final_state.next} (Run fully completed!)")

    conn.close()
    if db_file.exists():
        db_file.unlink()

    print("\n" + "=" * 70)
    print("✅ Layer L8 Streaming & SQLite Persistence Demonstration Complete!")
    print("=" * 70)


if __name__ == "__main__":
    run_stream_demonstration()
