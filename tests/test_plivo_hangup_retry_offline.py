"""Bounded Plivo hangup retry without network calls."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from requests.exceptions import Timeout
from app.telephony.plivo.plivo_adapter import PlivoAdapter


class HangupRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_timeout_once(self):
        delete = Mock(side_effect=[Timeout("timeout"), None])
        adapter = PlivoAdapter()
        adapter._client = SimpleNamespace(calls=SimpleNamespace(delete=delete))
        await adapter.hangup_call("test-call")
        self.assertEqual(delete.call_count, 2)

    async def test_repeated_timeout_propagates(self):
        delete = Mock(side_effect=Timeout("timeout"))
        adapter = PlivoAdapter()
        adapter._client = SimpleNamespace(calls=SimpleNamespace(delete=delete))
        with self.assertRaises(Timeout):
            await adapter.hangup_call("test-call")
        self.assertEqual(delete.call_count, 2)

    async def test_other_errors_are_not_retried(self):
        delete = Mock(side_effect=ValueError("bad request"))
        adapter = PlivoAdapter()
        adapter._client = SimpleNamespace(calls=SimpleNamespace(delete=delete))
        with self.assertRaises(ValueError):
            await adapter.hangup_call("test-call")
        self.assertEqual(delete.call_count, 1)


if __name__ == "__main__":
    unittest.main()
