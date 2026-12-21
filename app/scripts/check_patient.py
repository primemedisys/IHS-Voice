from sqlalchemy import text
from app.database import engine

NUMBER = "7008857139"
NAME_A, NAME_B = "subham", "pratap"


def ph(col):
    return f"regexp_replace(COALESCE({col}, ''), '[^0-9]', '', 'g') LIKE '%{NUMBER}'"


BASE = f"""
WITH pids AS (
    SELECT id FROM patients
    WHERE {ph("phone_number")}
       OR (full_name ILIKE '%{NAME_A}%' AND full_name ILIKE '%{NAME_B}%')
), cids AS (
    SELECT id FROM callers
    WHERE {ph("phone")} OR patient_id IN (SELECT id FROM pids)
), aids AS (
    SELECT id FROM appointments
    WHERE {ph("phone")} OR patient_id IN (SELECT id FROM pids)
), callids AS (
    SELECT call_id FROM call_logs
    WHERE {ph("caller_phone")} OR patient_id IN (SELECT id FROM pids)
       OR caller_id IN (SELECT id FROM cids)
    UNION SELECT call_id FROM callbacks
    WHERE {ph("phone")} OR caller_id IN (SELECT id FROM cids)
    UNION SELECT call_id FROM inbound_inquiries
    WHERE {ph("phone")} OR patient_id IN (SELECT id FROM pids)
       OR caller_id IN (SELECT id FROM cids)
    UNION SELECT call_id FROM call_messages
    WHERE {ph("phone")} OR caller_id IN (SELECT id FROM cids)
    UNION SELECT call_uuid FROM appointments
    WHERE id IN (SELECT id FROM aids) AND call_uuid IS NOT NULL
)
"""

PEOPLE = f"""
{BASE}
SELECT 'patient' AS kind, id, full_name, phone_number FROM patients WHERE id IN (SELECT id FROM pids)
UNION ALL
SELECT 'caller', id, COALESCE(name, ''), phone FROM callers WHERE id IN (SELECT id FROM cids)
ORDER BY kind, id
"""

COUNTS = f"""
{BASE}
SELECT 'patients' AS table_name, count(*) FROM patients WHERE id IN (SELECT id FROM pids)
UNION ALL SELECT 'callers', count(*) FROM callers WHERE id IN (SELECT id FROM cids)
UNION ALL SELECT 'care_episodes', count(*) FROM care_episodes WHERE patient_id IN (SELECT id FROM pids)
UNION ALL SELECT 'surgery_plans', count(*) FROM surgery_plans WHERE patient_id IN (SELECT id FROM pids)
UNION ALL SELECT 'appointments', count(*) FROM appointments WHERE id IN (SELECT id FROM aids)
UNION ALL SELECT 'appointment_attempts', count(*) FROM appointment_attempts
    WHERE appointment_id IN (SELECT id FROM aids) OR provider_call_id IN (SELECT call_id FROM callids)
UNION ALL SELECT 'patient_instructions', count(*) FROM patient_instructions WHERE patient_id IN (SELECT id FROM pids)
UNION ALL SELECT 'instruction_questions', count(*) FROM instruction_questions
    WHERE patient_id IN (SELECT id FROM pids)
       OR instruction_id IN (SELECT id FROM patient_instructions WHERE patient_id IN (SELECT id FROM pids))
UNION ALL SELECT 'call_logs', count(*) FROM call_logs
    WHERE {ph("caller_phone")} OR patient_id IN (SELECT id FROM pids)
       OR caller_id IN (SELECT id FROM cids) OR call_id IN (SELECT call_id FROM callids)
UNION ALL SELECT 'call_messages', count(*) FROM call_messages
    WHERE {ph("phone")} OR caller_id IN (SELECT id FROM cids)
       OR call_id IN (SELECT call_id FROM callids)
UNION ALL SELECT 'call_summaries', count(*) FROM call_summaries WHERE call_id IN (SELECT call_id FROM callids)
UNION ALL SELECT 'callbacks', count(*) FROM callbacks WHERE {ph("phone")} OR caller_id IN (SELECT id FROM cids)
UNION ALL SELECT 'inbound_inquiries', count(*) FROM inbound_inquiries
    WHERE {ph("phone")} OR patient_id IN (SELECT id FROM pids)
       OR caller_id IN (SELECT id FROM cids) OR call_id IN (SELECT call_id FROM callids)
ORDER BY table_name
"""

with engine.connect() as conn:
    print(f"Data for {NUMBER} / Subham Pratap")
    print("=" * 44)
    people = list(conn.execute(text(PEOPLE)))
    if not people:
        print("Matched records: (none)")
    else:
        print("Matched records:")
        for kind, rid, name, phone in people:
            print(f"  {kind:8} id={rid:<6} {name:<20} {phone}")
    print("=" * 44)
    rows = list(conn.execute(text(COUNTS)))
    for name, count in rows:
        print(f"{name:26} {count:>6}")
    print("-" * 44)
    print(f"{'TOTAL':26} {sum(r[1] for r in rows):>6}")
