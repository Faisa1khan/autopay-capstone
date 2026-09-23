import pytest
from langgraph.types import Command
from labs.L6_hitl.graph import hitl_graph


def test_hitl_pause_and_resumption():
    config = {"configurable": {"thread_id": "payroll-review-EMP-999"}}

    initial_input = {
        "employee_id": "EMP-999",
        "gross_pay": 45000.0,
        "decision": None,
        "reviewer": None,
        "notes": None,
    }

    # =========================================================================
    # STEP 1: First invoke triggers the interrupt() and PAUSES!
    # =========================================================================
    result = hitl_graph.invoke(initial_input, config=config)

    # 1. Result surfaces the interrupt object
    assert "__interrupt__" in result
    interrupt_payload = result["__interrupt__"][0].value
    assert interrupt_payload["employee_id"] == "EMP-999"
    assert "Human sign-off required" in interrupt_payload["reason"]

    # 2. Check the thread snapshot in the checkpointer
    snapshot = hitl_graph.get_state(config)
    # The next node scheduled is STILL 'human_approval_gate' (waiting to complete)
    assert snapshot.next == ("human_approval_gate",)
    # The tasks queue has our pending interrupt!
    assert len(snapshot.tasks[0].interrupts) > 0
    assert snapshot.tasks[0].interrupts[0].value["employee_id"] == "EMP-999"

    # =========================================================================
    # STEP 2: Human reviews the anomaly in the dashboard and clicks "APPROVE"
    # =========================================================================
    human_verdict = {
        "action": "approved",
        "reviewer": "faisal_compliance_lead",
        "notes": "Verified under 6-month contribution continuity rule.",
    }

    # Resume the paused thread using Command(resume=...)
    resumed_result = hitl_graph.invoke(Command(resume=human_verdict), config=config)

    # 3. Graph has now finished!
    assert resumed_result["decision"] == "approved"
    assert resumed_result["reviewer"] == "faisal_compliance_lead"
    assert "6-month contribution continuity" in resumed_result["notes"]

    # 4. Check the snapshot: graph has finished at END!
    final_snapshot = hitl_graph.get_state(config)
    assert final_snapshot.next == ()  # No more steps scheduled!
