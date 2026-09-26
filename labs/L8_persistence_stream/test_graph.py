import os
import sqlite3
import tempfile
from datetime import date
import pytest

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from labs.L7_llm.test_graph import StubStructuredLLM
from labs.L7_llm.graph import LLMReviewDecision
from labs.L8_persistence_stream.graph import build_l8_graph, L8PayrollState


def test_sqlite_persistence_across_process_death():
    """
    CRITICAL ARCHITECTURAL PROOF:
    1. Process A evaluates payroll, pauses at HITL interrupt(), and saves to SQLite on disk.
    2. Process A exits (connection closed, graph object destroyed).
    3. Process B starts from scratch, opens the SQLite file, retrieves the paused thread,
       and resumes execution with Command(resume=...).
    """
    # 1. Create a real temporary SQLite database file on disk
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = tmp.name

    thread_id = "payroll-thread-persisted-101"
    config = {"configurable": {"thread_id": thread_id}}

    try:
        # -------------------------------------------------------------
        # SESSION 1: Process A runs and hits human approval interrupt
        # -------------------------------------------------------------
        conn_a = sqlite3.connect(db_path, check_same_thread=False)
        saver_a = SqliteSaver(conn_a)
        
        stub_llm = StubStructuredLLM(
            canned_decision=LLMReviewDecision(
                risk_summary="Flagged EPF calculation discrepancy under ₹25k ceiling.",
                recommended_action="review",
            )
        )
        graph_a = build_l8_graph(checkpointer=saver_a, llm_client=stub_llm)

        anomalous_payload: L8PayrollState = {
            "employee_id": "EMP-PERSIST-1",
            "gross_pay": 50000.0,
            "basic_pay": 25000.0,
            "regime": "new",
            "investment_80c": 0.0,
            "pay_date": date(2026, 9, 20),
            "declared_epf_deduction": 1800.0,  # Anomalous (should be 3000)
            "statutory_epf": 0.0,
            "anomalies": [],
            "risk_summary": None,
            "recommended_action": None,
            "review_source": None,
            "human_decision": None,
            "reviewer": None,
            "reviewer_notes": None,
        }

        # Run until paused at human_approval_gate
        result_a = graph_a.invoke(anomalous_payload, config=config)
        assert "__interrupt__" in result_a

        # State is safely persisted in the SQLite file!
        # Now simulate TOTAL PROCESS DEATH: close connection and destroy graph
        conn_a.close()
        del graph_a
        del saver_a
        del conn_a

        # -------------------------------------------------------------
        # SESSION 2: Process B boots up from scratch, connects to DB
        # -------------------------------------------------------------
        conn_b = sqlite3.connect(db_path, check_same_thread=False)
        saver_b = SqliteSaver(conn_b)
        graph_b = build_l8_graph(checkpointer=saver_b, llm_client=stub_llm)

        # Inspect checkpoint on disk
        persisted_state = graph_b.get_state(config)
        assert persisted_state.next == ("human_approval_gate",)
        assert persisted_state.values["employee_id"] == "EMP-PERSIST-1"
        assert persisted_state.values["statutory_epf"] == 3000.0
        assert len(persisted_state.values["anomalies"]) == 1

        # Resume the paused thread with human verdict
        resumed_result = graph_b.invoke(
            Command(resume={
                "action": "approved",
                "reviewer": "faisal_compliance_lead",
                "notes": "Verified transition period exception under HR policy.",
            }),
            config=config,
        )

        # Assert thread successfully completed
        assert resumed_result["human_decision"] == "approved"
        assert resumed_result["reviewer"] == "faisal_compliance_lead"
        assert "Verified transition" in resumed_result["reviewer_notes"]
        assert resumed_result["statutory_epf"] == 3000.0

        # State is now finished
        final_state = graph_b.get_state(config)
        assert final_state.next == ()

        conn_b.close()
    finally:
        if os.path.exists(db_path):
            os.remove(db_path)


def test_streaming_updates_emits_per_node_events():
    """
    Verifies that graph.stream(stream_mode='updates') yields discrete per-node events,
    which will drive the pulsing node borders in the React Flow frontend canvas.
    """
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = tmp.name

    conn = sqlite3.connect(db_path, check_same_thread=False)
    saver = SqliteSaver(conn)
    stub_llm = StubStructuredLLM(
        canned_decision=LLMReviewDecision(
            risk_summary="All statutory compliance rules passed.",
            recommended_action="approve",
        )
    )
    graph = build_l8_graph(checkpointer=saver, llm_client=stub_llm)

    clean_payload: L8PayrollState = {
        "employee_id": "EMP-STREAM-1",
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

    config = {"configurable": {"thread_id": "stream-thread-101"}}
    stream_chunks = list(graph.stream(clean_payload, config=config, stream_mode="updates"))

    # Assert sequential node execution events
    assert len(stream_chunks) == 2

    # Chunk 1: validate_statutory finished
    assert "validate_statutory" in stream_chunks[0]
    assert stream_chunks[0]["validate_statutory"]["statutory_epf"] == 3000.0
    assert stream_chunks[0]["validate_statutory"]["anomalies"] == []

    # Chunk 2: llm_review finished
    assert "llm_review" in stream_chunks[1]
    assert stream_chunks[1]["llm_review"]["recommended_action"] == "approve"

    conn.close()
    if os.path.exists(db_path):
        os.remove(db_path)


def test_streaming_with_pause_surfaces_interrupt():
    """
    Verifies that stream() surfaces the interrupt event when an anomaly routes to human approval.
    """
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = tmp.name

    conn = sqlite3.connect(db_path, check_same_thread=False)
    saver = SqliteSaver(conn)
    stub_llm = StubStructuredLLM(
        canned_decision=LLMReviewDecision(
            risk_summary="Section 80C disallowance violation.",
            recommended_action="review",
        )
    )
    graph = build_l8_graph(checkpointer=saver, llm_client=stub_llm)

    anomalous_payload: L8PayrollState = {
        "employee_id": "EMP-STREAM-PAUSE",
        "gross_pay": 50000.0,
        "basic_pay": 25000.0,
        "regime": "new",
        "investment_80c": 5000.0,  # Violation!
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

    config = {"configurable": {"thread_id": "stream-thread-pause-1"}}
    stream_chunks = list(graph.stream(anomalous_payload, config=config, stream_mode="updates"))

    # Must contain validate_statutory, llm_review, then __interrupt__
    assert len(stream_chunks) == 3
    assert "validate_statutory" in stream_chunks[0]
    assert "llm_review" in stream_chunks[1]
    assert "__interrupt__" in stream_chunks[2]

    # Verify interrupt payload
    interrupt_payload = stream_chunks[2]["__interrupt__"][0].value
    assert "Statutory anomaly flagged" in interrupt_payload["reason"]
    assert interrupt_payload["employee_id"] == "EMP-STREAM-PAUSE"

    conn.close()
    if os.path.exists(db_path):
        os.remove(db_path)
