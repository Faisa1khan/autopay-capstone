"""Tests for pure deterministic batch payroll generation and verification."""

import ast
from datetime import date
import hashlib
import json
from pathlib import Path

from app.jobs import generate_batch, summarise, verify_record
from app.models import PayrollInput


def _canonical_sha256(records: list[PayrollInput]) -> str:
    payload = [record.model_dump(mode="json") for record in records]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_generate_batch_count_and_fixed_pay_date() -> None:
    batch = generate_batch()
    assert len(batch) == 5000
    assert batch[0].employee_id == "EMP-0001"
    assert batch[-1].employee_id == "EMP-5000"
    assert all(record.pay_date == date(2026, 11, 1) for record in batch)


def test_generate_batch_determinism_and_seed_sensitivity() -> None:
    first = generate_batch()
    second = generate_batch()
    other = generate_batch(seed=19990101)

    assert first == second
    assert _canonical_sha256(first) == _canonical_sha256(second)
    assert other != first
    assert _canonical_sha256(other) != _canonical_sha256(first)


def test_batch_source_purity_ast() -> None:
    batch_path = Path(__file__).resolve().parent.parent / "app" / "jobs" / "batch.py"
    source = batch_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(batch_path))

    forbidden_modules = {"time", "uuid", "os", "socket", "redis", "sqlite3", "httpx", "requests"}
    forbidden_attrs = {"today", "now", "utcnow", "uuid4", "uuid1", "sleep", "perf_counter", "monotonic"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                assert root_mod not in forbidden_modules, f"Forbidden import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                root_mod = node.module.split(".")[0]
                assert root_mod not in forbidden_modules, f"Forbidden import from: {node.module}"
                assert root_mod != "random", "Import random module only; instantiate random.Random(seed)"
        elif isinstance(node, ast.Attribute):
            assert node.attr not in forbidden_attrs, f"Forbidden impure attribute access: .{node.attr}"
            if isinstance(node.value, ast.Name) and node.value.id == "random":
                assert node.attr == "Random", f"Disallowed random module attribute: random.{node.attr}"

    # Verify random.Random is only called inside generate_batch, never at module level
    gen_fn = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "generate_batch"
    )
    gen_random_calls = [
        node
        for node in ast.walk(gen_fn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "random"
    ]
    all_random_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "random"
    ]
    assert len(gen_random_calls) == 1
    assert len(all_random_calls) == 1


def test_batch_violations_stable_exact_counts() -> None:
    batch = generate_batch()
    summary = summarise(batch)

    assert summary == {
        "total": 5000,
        "clean": 4698,
        "violations": 302,
        "violation_codes": {
            "ESI_ABOVE_CEILING": 77,
            "ESI_DEDUCTION_MISMATCH": 68,
            "NET_PAY_INVALID": 50,
            "PF_DEDUCTION_MISMATCH": 107,
        },
    }
    assert summary["violations"] > 0
    assert len(summary["violation_codes"]) >= 2


def test_verify_record_returns_empty_for_clean_records() -> None:
    clean_esi_record = PayrollInput(
        employee_id="EMP-CLEAN-1",
        employee_name="Clean ESI Employee",
        pay_date=date(2026, 11, 1),
        gross_pay=18000.0,
        basic_pay=9000.0,
        esi_eligible=True,
        regime="old",
        investment_80c=5000.0,
        declared_esi_deduction=135.0,
        declared_pf_deduction=1080.0,
        declared_tds=0.0,
    )
    clean_exempt_record = PayrollInput(
        employee_id="EMP-CLEAN-2",
        employee_name="Clean Exempt Employee",
        pay_date=date(2026, 11, 1),
        gross_pay=80000.0,
        basic_pay=40000.0,
        esi_eligible=False,
        regime="new",
        investment_80c=0.0,
        declared_esi_deduction=0.0,
        declared_pf_deduction=3000.0,
        declared_tds=2000.0,
    )

    assert verify_record(clean_esi_record) == []
    assert verify_record(clean_exempt_record) == []


def test_verify_record_deterministic_sorted_codes() -> None:
    bad_record = PayrollInput(
        employee_id="EMP-BAD-1",
        employee_name="Multi Defect",
        pay_date=date(2026, 11, 1),
        gross_pay=40000.0,
        basic_pay=20000.0,
        esi_eligible=True,
        regime="new",
        investment_80c=0.0,
        declared_esi_deduction=300.0,
        declared_pf_deduction=1200.0,
        declared_tds=42000.0,
    )
    codes_1 = verify_record(bad_record)
    codes_2 = verify_record(bad_record)
    assert codes_1 == codes_2
    assert codes_1 == ["ESI_ABOVE_CEILING", "NET_PAY_INVALID", "PF_DEDUCTION_MISMATCH"]
