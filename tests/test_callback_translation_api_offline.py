"""Translation endpoint preserves the original and requires staff authentication."""
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes.v1 import appointments, staff


class CallbackTranslationApiTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(staff.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.db = MagicMock()
        self.db.get.return_value = SimpleNamespace(issue="Original concern")

        @contextmanager
        def session():
            yield self.db

        self.session = session

    def test_requires_key_and_returns_original_with_english(self):
        with patch.object(appointments.settings, "ADMIN_API_KEY", "test-key"), \
             patch.object(staff, "get_session", self.session), \
             patch.object(staff.callback_translation, "translate_issue", return_value="English concern") as translate:
            denied = self.client.get("/staff/callbacks/1/issue-translation")
            self.assertEqual(denied.status_code, 401)
            self.db.get.assert_not_called()
            response = self.client.get("/staff/callbacks/1/issue-translation", headers={"X-API-Key": "test-key"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"original": "Original concern", "english": "English concern"})
        translate.assert_called_once_with("Original concern")
        self.db.add.assert_not_called()
        self.db.commit.assert_not_called()

    def test_unavailable_translation_does_not_change_record(self):
        with patch.object(appointments.settings, "ADMIN_API_KEY", "test-key"), \
             patch.object(staff, "get_session", self.session), \
             patch.object(staff.callback_translation, "translate_issue", return_value=None):
            response = self.client.get("/staff/callbacks/1/issue-translation", headers={"X-API-Key": "test-key"})
        self.assertEqual(response.status_code, 503)
        self.db.add.assert_not_called()
        self.db.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
