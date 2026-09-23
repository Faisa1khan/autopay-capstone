import pytest
from labs.L3_routing.graph import routing_graph


def test_case_1_under_ceiling_routes_to_applicable():
    input_payload = {
        "employee_id": "EMP-001",
        "gross_pay": 18000.0,
        "branch_executed": "",
    }

    final_state = routing_graph.invoke(input_payload)

    # Must have routed to the ESI applicable branch!
    assert final_state["branch_executed"] == "esi_applicable"
    assert final_state["gross_pay"] == 18000.0


def test_case_2_over_ceiling_routes_to_exempt():
    input_payload = {
        "employee_id": "EMP-002",
        "gross_pay": 45000.0,
        "branch_executed": "",
    }

    final_state = routing_graph.invoke(input_payload)

    # Must have routed to the ESI exempt branch!
    assert final_state["branch_executed"] == "esi_exempt"
    assert final_state["gross_pay"] == 45000.0
