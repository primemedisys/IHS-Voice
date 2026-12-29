import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from app.scripts.check_plivo_call_end import check_call_end


class PlivoCallEndTests(unittest.TestCase):
    def test_only_provider_end_time_counts_as_confirmed(self):
        client = SimpleNamespace(calls=SimpleNamespace(get=Mock(return_value=SimpleNamespace(end_time="2026-01-01"))))
        self.assertIs(check_call_end(client, "test"), True)
        client.calls.get.return_value = SimpleNamespace(end_time=None)
        self.assertIsNone(check_call_end(client, "test"))
        client.calls.get.side_effect = RuntimeError("unavailable")
        self.assertIsNone(check_call_end(client, "test"))


if __name__ == "__main__":
    unittest.main()
