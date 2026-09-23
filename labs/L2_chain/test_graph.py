import pytest
from labs.L2_chain.graph import fixed_graph, broken_graph


def test_chain_with_reducer_preserves_both_entries():
    initial_input = {
        "employee_id": "EMP-101",
        "gross_pay": 20000.0,
        "audit_trail": [],
    }

    final_state = fixed_graph.invoke(initial_input)

    # SUCCESS: Both entries exist in exact chronological order!
    assert final_state["audit_trail"] == [
        "Checked ESI: gross within 21k",
        "Checked EPF: basic within 25k",
    ]
    assert len(final_state["audit_trail"]) == 2


def test_chain_without_reducer_overwrites_entries():
    initial_input = {
        "employee_id": "EMP-101",
        "gross_pay": 20000.0,
        "audit_trail": [],
    }

    final_state = broken_graph.invoke(initial_input)

    # BUG PROVEN: Without a reducer, last-write-wins erased node 1's entry!
    assert final_state["audit_trail"] == ["Checked EPF: basic within 25k"]
    assert len(final_state["audit_trail"]) == 1
