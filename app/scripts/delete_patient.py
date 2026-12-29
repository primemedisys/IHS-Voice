from sqlalchemy import text
from app.database import engine

NUMBER = "7008857139"
NAME_A, NAME_B = "subham", "pratap"


def ph(col):
    return f"regexp_replace(COALESCE({col}, ''), '[^0-9]', '', 'g') LIKE '%{NUMBER}'"


SETUP = [
    f"""CREATE TEMP TABLE _pids ON COMMIT DROP AS
        SELECT id FROM patients
        WHERE {ph("phone_number")}
           OR (full_name ILIKE '%{NAME_A}%' AND full_name ILIKE '%{NAME_B}%')""",
    f"""CREATE TEMP TABLE _cids ON COMMIT DROP AS
        SELECT id FROM callers
        WHERE {ph("phone")} OR patient_id IN (SELECT id FROM _pids)""",
    f"""CREATE TEMP TABLE _aids ON COMMIT DROP AS
        SELECT id FROM appointments
        WHERE {ph("phone")} OR patient_id IN (SELECT id FROM _pids)""",
    f"""CREATE TEMP TABLE _callids ON COMMIT DROP AS
        SELECT call_id FROM call_logs
        WHERE {ph("caller_phone")} OR patient_id IN (SELECT id FROM _pids)
           OR caller_id IN (SELECT id FROM _cids)
        UNION SELECT call_id FROM callbacks
        WHERE {ph("phone")} OR caller_id IN (SELECT id FROM _cids)
        UNION SELECT call_id FROM inbound_inquiries
        WHERE {ph("phone")} OR patient_id IN (SELECT id FROM _pids)
           OR caller_id IN (SELECT id FROM _cids)
        UNION SELECT call_id FROM call_messages
        WHERE {ph("phone")} OR caller_id IN (SELECT id FROM _cids)
        UNION SELECT call_uuid FROM appointments
        WHERE id IN (SELECT id FROM _aids) AND call_uuid IS NOT NULL""",
]

DELETES = [
    ("appointment_attempts", """DELETE FROM appointment_attempts
        WHERE appointment_id IN (SELECT id FROM _aids)
           OR provider_call_id IN (SELECT call_id FROM _callids)"""),
    ("call_messages", f"""DELETE FROM call_messages
        WHERE {ph("phone")} OR caller_id IN (SELECT id FROM _cids)
           OR call_id IN (SELECT call_id FROM _callids)"""),
    ("call_summaries", "DELETE FROM call_summaries WHERE call_id IN (SELECT call_id FROM _callids)"),
    ("callbacks", f"""DELETE FROM callbacks
        WHERE {ph("phone")} OR caller_id IN (SELECT id FROM _cids)"""),
    ("inbound_inquiries", f"""DELETE FROM inbound_inquiries
        WHERE {ph("phone")} OR patient_id IN (SELECT id FROM _pids)
           OR caller_id IN (SELECT id FROM _cids)
           OR call_id IN (SELECT call_id FROM _callids)"""),
    ("call_logs", f"""DELETE FROM call_logs
        WHERE {ph("caller_phone")} OR patient_id IN (SELECT id FROM _pids)
           OR caller_id IN (SELECT id FROM _cids)
           OR call_id IN (SELECT call_id FROM _callids)"""),
    ("appointments", "DELETE FROM appointments WHERE id IN (SELECT id FROM _aids)"),
    ("instruction_questions", """DELETE FROM instruction_questions
        WHERE patient_id IN (SELECT id FROM _pids)
           OR instruction_id IN
              (SELECT id FROM patient_instructions WHERE patient_id IN (SELECT id FROM _pids))"""),
    ("patient_instructions", "DELETE FROM patient_instructions WHERE patient_id IN (SELECT id FROM _pids)"),
    ("surgery_plans", "DELETE FROM surgery_plans WHERE patient_id IN (SELECT id FROM _pids)"),
    ("care_episodes", "DELETE FROM care_episodes WHERE patient_id IN (SELECT id FROM _pids)"),
    ("callers", "DELETE FROM callers WHERE id IN (SELECT id FROM _cids)"),
    ("patients", "DELETE FROM patients WHERE id IN (SELECT id FROM _pids)"),
]

with engine.begin() as conn:
    for sql in SETUP:
        conn.execute(text(sql))

    patients = conn.execute(text("SELECT count(*) FROM _pids")).scalar_one()
    callers = conn.execute(text("SELECT count(*) FROM _cids")).scalar_one()
    print(f"Matched {patients} patient(s) and {callers} caller(s) for {NUMBER} / Subham Pratap")
    print("-" * 40)

    total = 0
    for name, sql in DELETES:
        result = conn.execute(text(sql))
        total += result.rowcount or 0
        print(f"{name:26} {result.rowcount or 0:>6}")

    print("-" * 40)
    print(f"{'TOTAL DELETED':26} {total:>6}")

    left = conn.execute(text(f"""
        SELECT
          (SELECT count(*) FROM patients WHERE id IN (SELECT id FROM _pids))
        + (SELECT count(*) FROM callers WHERE id IN (SELECT id FROM _cids))
        + (SELECT count(*) FROM appointments WHERE id IN (SELECT id FROM _aids))
        + (SELECT count(*) FROM call_logs WHERE {ph("caller_phone")})
        + (SELECT count(*) FROM call_messages WHERE {ph("phone")})
        + (SELECT count(*) FROM callbacks WHERE {ph("phone")})
        + (SELECT count(*) FROM inbound_inquiries WHERE {ph("phone")})
        + (SELECT count(*) FROM call_summaries WHERE call_id IN (SELECT call_id FROM _callids))
    """)).scalar_one()
    print(f"Remaining matched rows: {left}")
    if left:
        raise SystemExit("Delete incomplete; transaction rolled back.")
