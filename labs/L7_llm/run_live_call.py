#!/usr/bin/env python3
"""
Live execution script for Layer L7:
Invokes the LangGraph state machine with the live OpenCode DeepSeek-Flash model.
Measures latency, verifies structured Pydantic parsing, and prints audit output.
"""

import os
import sys
from pathlib import Path
import time
from datetime import date

# Ensure repo root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from labs.L7_llm.graph import build_l7_graph, L7PayrollState


def run_live_demonstration():
    print("=" * 70)
    print("Layer L7: Live OpenCode DeepSeek-Flash Verification")
    print("Provider: OpenCode Go (https://opencode.ai/zen/go/v1)")
    print("Model:    deepseek-flash (temperature=0, json_mode structured output)")
    print("=" * 70)

    graph = build_l7_graph()

    # Case 1: Live Clean Payroll Run
    print("\n--- [Run 1] Evaluating Clean Payroll Payload ---")
    clean_payload: L7PayrollState = {
        "employee_id": "EMP-LIVE-CLEAN",
        "gross_pay": 50000.0,
        "basic_pay": 25000.0,
        "regime": "new",
        "investment_80c": 0.0,
        "pay_date": date(2026, 9, 20),
        "declared_epf_deduction": 3000.0,  # Matches 12% of ₹25,000 enhanced ceiling
        "statutory_epf": 0.0,
        "anomalies": [],
        "risk_summary": None,
        "recommended_action": None,
        "review_source": None,
    }

    t0 = time.perf_counter()
    clean_result = graph.invoke(clean_payload)
    elapsed_clean = (time.perf_counter() - t0) * 1000

    print(f"Latency:            {elapsed_clean:.1f} ms")
    print(f"Computed EPF:       ₹{clean_result['statutory_epf']:.2f}")
    print(f"Anomalies Flagged:  {len(clean_result['anomalies'])}")
    print(f"Review Source:      {clean_result['review_source']}")
    print(f"Recommended Action: {clean_result['recommended_action']}")
    print(f"LLM Risk Summary:   \"{clean_result['risk_summary']}\"")

    assert clean_result["recommended_action"] == "approve"
    assert clean_result["review_source"] == "llm"
    assert clean_result["statutory_epf"] == 3000.0

    # Case 2: Live Anomalous Payroll Run (Stale EPF deduction)
    print("\n--- [Run 2] Evaluating Anomalous Payroll Payload ---")
    anomalous_payload: L7PayrollState = {
        "employee_id": "EMP-LIVE-ANOMALY",
        "gross_pay": 50000.0,
        "basic_pay": 25000.0,
        "regime": "new",
        "investment_80c": 0.0,
        "pay_date": date(2026, 9, 20),
        "declared_epf_deduction": 1800.0,  # STALE: Still using old ₹15,000 ceiling!
        "statutory_epf": 0.0,
        "anomalies": [],
        "risk_summary": None,
        "recommended_action": None,
        "review_source": None,
    }

    t1 = time.perf_counter()
    anomaly_result = graph.invoke(anomalous_payload)
    elapsed_anomaly = (time.perf_counter() - t1) * 1000

    print(f"Latency:            {elapsed_anomaly:.1f} ms")
    print(f"Computed EPF:       ₹{anomaly_result['statutory_epf']:.2f}")
    print(f"Anomalies Flagged:  {len(anomaly_result['anomalies'])}")
    print(f"Review Source:      {anomaly_result['review_source']}")
    print(f"Recommended Action: {anomaly_result['recommended_action']}")
    print(f"LLM Risk Summary:   \"{anomaly_result['risk_summary']}\"")

    assert anomaly_result["recommended_action"] == "review"
    assert anomaly_result["review_source"] == "llm"
    assert anomaly_result["statutory_epf"] == 3000.0

    print("\n" + "=" * 70)
    print("✅ Live OpenCode DeepSeek-Flash verification succeeded!")
    print("   Both clean approval and anomaly escalation verified with structured output.")
    print("=" * 70)


if __name__ == "__main__":
    run_live_demonstration()
