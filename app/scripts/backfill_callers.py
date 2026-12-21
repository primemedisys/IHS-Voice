from sqlalchemy import text

from app.database import get_session

STEPS = [
    ("create callers from inbound_inquiries", """
        INSERT INTO callers (phone, name, first_call_at, last_call_at, total_calls, status)
        SELECT phone,
               (array_agg(name ORDER BY call_started_at DESC) FILTER (WHERE name IS NOT NULL AND name <> ''))[1],
               MIN(call_started_at), MAX(call_started_at), COUNT(DISTINCT call_id), 'open'
        FROM inbound_inquiries
        WHERE phone IS NOT NULL AND phone NOT IN ('', 'unknown')
        GROUP BY phone
        ON CONFLICT (phone) DO NOTHING"""),
    ("create callers from call_logs (numbers that only had reminder calls)", """
        INSERT INTO callers (phone, first_call_at, last_call_at, total_calls, status)
        SELECT caller_phone, MIN(started_at), MAX(started_at), COUNT(DISTINCT call_id), 'open'
        FROM call_logs
        WHERE caller_phone IS NOT NULL AND caller_phone NOT IN ('', 'unknown')
        GROUP BY caller_phone
        ON CONFLICT (phone) DO NOTHING"""),
    ("link inbound_inquiries", "UPDATE inbound_inquiries i SET caller_id = c.id FROM callers c WHERE i.phone = c.phone AND i.caller_id IS NULL"),
    ("link call_logs",         "UPDATE call_logs l SET caller_id = c.id FROM callers c WHERE l.caller_phone = c.phone AND l.caller_id IS NULL"),
    ("link callbacks",         "UPDATE callbacks b SET caller_id = c.id FROM callers c WHERE b.phone = c.phone AND b.caller_id IS NULL"),
    ("link callers to known patients", """
        UPDATE callers c
        SET patient_id = p.id,
            name = COALESCE(c.name, p.full_name),
            status = CASE WHEN c.status = 'declined' THEN c.status ELSE 'approved' END
        FROM patients p
        WHERE c.phone = p.phone_number AND c.patient_id IS NULL"""),
]

CHECKS = [
    ("people (callers)", "SELECT count(*) FROM callers"),
    ("inbound_inquiries without a person", "SELECT count(*) FROM inbound_inquiries WHERE caller_id IS NULL AND phone NOT IN ('', 'unknown')"),
    ("call_logs without a person", "SELECT count(*) FROM call_logs WHERE caller_id IS NULL AND caller_phone NOT IN ('', 'unknown')"),
    ("callbacks without a person", "SELECT count(*) FROM callbacks WHERE caller_id IS NULL AND phone NOT IN ('', 'unknown')"),
]


def main() -> None:
    with get_session() as db:
        for label, sql in STEPS:
            print(f"{label}: {db.execute(text(sql)).rowcount} row(s)")
    with get_session() as db:
        print("--- check (the last three should be 0)")
        for label, sql in CHECKS:
            print(f"{label}: {db.execute(text(sql)).scalar()}")


if __name__ == "__main__":
    main()