"""Read one Plivo call-detail record to verify its end time; never changes a call.

Usage: python -m app.scripts.check_plivo_call_end CALL_UUID
"""
import argparse
import sys
from uuid import UUID

import plivo

from app.config import settings


def check_call_end(client, call_id: str) -> bool | None:
    """True only if a completed-call record contains an end time."""
    try:
        record = client.calls.get(call_uuid=call_id)
        end_time = record.get("end_time") if isinstance(record, dict) else getattr(record, "end_time", None)
        return True if end_time else None
    except Exception:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Check if Plivo reports a call has ended.")
    parser.add_argument("call_uuid", help="UUID of the individual call")
    args = parser.parse_args()
    try:
        call_id = str(UUID(args.call_uuid))
    except ValueError:
        print("Invalid call UUID; no provider request made.")
        return 2
    if not (settings.PLIVO_AUTH_ID and settings.PLIVO_AUTH_TOKEN):
        print("Plivo credentials are not configured.")
        return 2
    result = check_call_end(plivo.RestClient(settings.PLIVO_AUTH_ID, settings.PLIVO_AUTH_TOKEN), call_id)
    if result is True:
        print("Plivo confirms an end time for this call.")
        return 0
    print("Call end is not confirmed yet; the record may be delayed or unavailable.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
