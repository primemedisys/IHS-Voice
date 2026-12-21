"""No-network checks for calling hours and Plivo fallback instructions."""
from datetime import datetime
from unittest.mock import patch
from xml.etree import ElementTree

from app.services.outbound import scheduler
from app.telephony.plivo.plivo_adapter import PlivoAdapter


def test_all_day_includes_midnight_and_late_evening():
    class Clock:
        hour = 0

        @classmethod
        def now(cls, _tz):
            return datetime(2026, 12, 15, cls.hour)

    with patch.object(scheduler, "datetime", Clock), \
         patch.object(scheduler.settings, "OUTBOUND_START_HOUR", 0), \
         patch.object(scheduler.settings, "OUTBOUND_END_HOUR", 24):
        for hour in (0, 10, 19, 23):
            Clock.hour = hour
            assert scheduler._in_calling_hours()


def test_plivo_xml_retains_transfer_wait_then_hangup():
    xml = PlivoAdapter().stream_xml("wss://example.test/stream", "https://example.test/status", "123")
    root = ElementTree.fromstring(xml)
    assert [node.tag for node in root] == ["Stream", "Wait", "Hangup"]
    assert root[1].get("length") == "30"
