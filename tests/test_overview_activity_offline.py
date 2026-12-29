"""Overview recent-activity directions without a database or provider."""
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.routes.v1 import staff


class OverviewActivityTests(unittest.TestCase):
    def test_each_direction_keeps_its_recent_calls_without_changing_totals(self):
        now = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
        inquiry = SimpleNamespace(
            name="Test caller", phone="test", condition="Test inquiry", summary=None,
            outcome="completed", call_started_at=now - timedelta(hours=1),
        )
        attempts = [
            SimpleNamespace(appointment_id=i, placed_at=now - timedelta(minutes=i),
                            outcome="completed", answered=True)
            for i in range(1, 26)
        ]
        appointments = [
            SimpleNamespace(id=i, patient_name=f"Test {i}", phone="test")
            for i in range(1, 26)
        ]
        db = MagicMock()
        db.scalars.side_effect = [iter([inquiry]), iter(attempts), iter([]), iter([]), iter(appointments)]

        @contextmanager
        def session():
            yield db

        with patch.object(staff, "get_session", session), \
             patch.object(staff, "_analytics_period", return_value=(now - timedelta(days=1), now)):
            result = staff._overview_analytics("day")

        self.assertEqual(result["summary"]["inbound_calls"], 1)
        self.assertEqual(result["summary"]["outbound_calls"], 25)
        self.assertEqual(len(result["recent_activity"]), 20)
        self.assertTrue(all(item["type"] == "outbound" for item in result["recent_activity"]))
        self.assertEqual(len(result["recent_activity_by_type"]["inbound"]), 1)
        self.assertEqual(len(result["recent_activity_by_type"]["outbound"]), 20)
        self.assertTrue(all(item["type"] == "outbound"
                            for item in result["recent_activity_by_type"]["outbound"]))


if __name__ == "__main__":
    unittest.main()
