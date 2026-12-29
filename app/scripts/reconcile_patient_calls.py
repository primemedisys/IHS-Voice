"""Reconcile unfinished patient calls against Plivo's completed-call records.

Run without --apply to preview. Only a provider-reported end time is saved;
missing records, active calls, and provider errors are left unchanged.
"""
import argparse
from datetime import datetime, timezone

from sqlalchemy import or_, select, update

from app.database import get_session
from app.models.call_logs import CallLog
from app.models.caller import Caller
from app.models.patient import Patient
from app.telephony.plivo.plivo_adapter import PlivoAdapter


def reconcile_patient_calls(patient_id: int, client, apply: bool = False) -> dict:
    with get_session() as db:
        patient = db.get(Patient, patient_id)
        if not patient:
            raise ValueError("Patient not found")
        caller_ids = list(db.scalars(select(Caller.id).where(or_(Caller.patient_id == patient_id, Caller.phone == patient.phone_number))))
        rows = list(db.execute(select(CallLog.call_id, CallLog.started_at).where(
            CallLog.ended_at.is_(None),
            or_(CallLog.patient_id == patient_id, CallLog.caller_id.in_(caller_ids),
                (CallLog.patient_id.is_(None) & (CallLog.caller_phone == patient.phone_number))),
        )))

    verified, unresolved = [], []
    for call_id, started_at in rows:
        try:
            record = client.calls.get(call_id)
            raw_end = getattr(record, "end_time", None)
            if getattr(record, "call_uuid", None) != call_id or not raw_end:
                raise ValueError("No confirmed end time")
            ended_at = datetime.fromisoformat(str(raw_end).replace("Z", "+00:00"))
            if ended_at.tzinfo is None:
                raise ValueError("Provider end time has no timezone")
            start = started_at if started_at.tzinfo else started_at.replace(tzinfo=timezone.utc)
            if ended_at < start:
                raise ValueError("Provider end time precedes call start")
            verified.append((call_id, ended_at))
        except Exception:
            unresolved.append(call_id)

    updated = 0
    if apply and verified:
        with get_session() as db:
            for call_id, ended_at in verified:
                result = db.execute(update(CallLog).where(CallLog.call_id == call_id, CallLog.ended_at.is_(None))
                                    .values(ended_at=ended_at))
                updated += result.rowcount
    return {"verified": len(verified), "unresolved": len(unresolved), "updated": updated}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--patient-id", required=True, type=int)
    parser.add_argument("--apply", action="store_true", help="Save provider-confirmed end times")
    args = parser.parse_args()
    result = reconcile_patient_calls(args.patient_id, PlivoAdapter()._rest(), args.apply)
    print(f"Provider-confirmed ended: {result['verified']}; unresolved: {result['unresolved']}; updated: {result['updated']}")
    if not args.apply:
        print("Preview only; use --apply to save confirmed end times.")


if __name__ == "__main__":
    main()
