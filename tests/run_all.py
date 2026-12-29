"""
Runs every test file and prints one line per file.

  python tests/run_all.py          offline tests only (no database, no network, no phone calls)
  python tests/run_all.py --db     also the database tests (needs the TEST Postgres; NEVER point at production)

A file passes when every test line prints PASS and the process exits with code 0.
"""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = sys.executable

OFFLINE = [
    "test_plan1_offline.py",
    "test_opd_visits_offline.py",
    "test_scheduler_interval_offline.py",
    "test_booking_flow_offline.py",
    "test_doctor_answers_offline.py",
    "test_session_ending_offline.py",
    "test_opd_inbound_offline.py",
    "test_opd_outbound_offline.py",
    "test_outbound_safety_offline.py",
    "test_stages_offline.py",
    "test_preop_inbound_offline.py",
    "test_preop_outbound_offline.py",
    "test_postop_inbound_offline.py",
    "test_postop_outbound_offline.py",
]
DATABASE = [
    "test_opd_db_integration.py",
    "test_stage_services_db.py",
    "test_stage_instructions_db.py",
    "test_stage_api_db.py",
    "test_preop_inbound_db.py",
    "test_preop_outbound_db.py",
    "test_postop_staff_db.py",
    "test_postop_flow_db.py",
]


def run(name: str) -> tuple[bool, int]:
    result = subprocess.run([PY, str(HERE / name)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    passed = sum(1 for line in result.stdout.splitlines() if line.startswith("PASS"))
    return result.returncode == 0, passed


def main() -> int:
    files = OFFLINE + (DATABASE if "--db" in sys.argv else [])
    failed, total = [], 0
    for name in files:
        ok, passed = run(name)
        total += passed
        print(f"{'OK  ' if ok else 'FAIL'} {name:<40} {passed} passed")
        if not ok:
            failed.append(name)
    print(f"\n{total} tests passed in {len(files) - len(failed)}/{len(files)} files")
    if failed:
        print("FAILED:", ", ".join(failed))
        print("Run a failed file directly to see the details, e.g.  python tests/" + failed[0])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
