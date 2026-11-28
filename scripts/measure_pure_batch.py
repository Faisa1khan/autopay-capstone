"""Measure pure single-threaded batch generation and verification throughput."""

from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.jobs.batch import generate_batch, verify_record  # noqa: E402


def main() -> None:
    t0 = time.perf_counter()
    records = generate_batch(5000)
    t1 = time.perf_counter()
    generation_ms = (t1 - t0) * 1000.0

    t2 = time.perf_counter()
    results = [verify_record(record) for record in records]
    t3 = time.perf_counter()
    verify_total_ms = (t3 - t2) * 1000.0

    records_per_sec = len(records) / (verify_total_ms / 1000.0) if verify_total_ms > 0 else 0.0
    total_violations = sum(1 for codes in results if codes)
    distinct_codes = sorted({code for codes in results for code in codes})

    print(f"generation_ms={generation_ms:.2f}")
    print(f"verify_total_ms={verify_total_ms:.2f}")
    print(f"records_per_sec={records_per_sec:.2f}")
    print(f"total_violations={total_violations}")
    print(f"distinct_codes={len(distinct_codes)} ({', '.join(distinct_codes)})")


if __name__ == "__main__":
    main()
