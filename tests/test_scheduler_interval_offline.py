"""Scheduler configuration checks without making calls."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings
from app.services.outbound import scheduler


class SchedulerIntervalTests(unittest.TestCase):
    def test_default_interval_is_two_minutes(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(Settings(_env_file=None).REMINDER_POLL_MINUTES, 2)

    def test_scheduler_uses_configured_interval_and_prevents_overlapping_runs(self):
        fake = MagicMock()
        with patch.object(scheduler, "_scheduler", None), \
             patch.object(scheduler, "AsyncIOScheduler", return_value=fake), \
             patch.object(scheduler.settings, "REMINDER_POLL_MINUTES", 2):
            scheduler.start()
            fake.add_job.assert_called_once_with(
                scheduler.run_due_reminders, "interval", minutes=2,
                id="reminders", max_instances=1, coalesce=True,
            )
            fake.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
