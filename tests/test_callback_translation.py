import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.services.shared import callback_translation as service


class CallbackTranslationTests(unittest.TestCase):
    def setUp(self):
        service._translate.cache_clear()

    def test_translation_is_cached_and_original_is_preserved(self):
        llm = SimpleNamespace(invoke=unittest.mock.Mock(
            return_value=SimpleNamespace(content='["Pain after the injury"]')
        ))
        with patch.object(service, "get_llm", return_value=llm):
            self.assertEqual(service.translate_issue("ମୋର ଯନ୍ତ୍ରଣା"), "Pain after the injury")
            self.assertEqual(service.translate_issue("ମୋର ଯନ୍ତ୍ରଣା"), "Pain after the injury")
        self.assertEqual(llm.invoke.call_count, 1)

    def test_bad_response_is_not_cached(self):
        llm = SimpleNamespace(invoke=unittest.mock.Mock(
            side_effect=[SimpleNamespace(content="bad"), SimpleNamespace(content='["Pain"]')]
        ))
        with patch.object(service, "get_llm", return_value=llm):
            self.assertIsNone(service.translate_issue("ଯନ୍ତ୍ରଣା"))
            self.assertEqual(service.translate_issue("ଯନ୍ତ୍ରଣା"), "Pain")

    def test_mixed_romanized_concern_is_sent_without_modifying_original(self):
        text = "Mora leg re pain hauchi, not left"
        llm = SimpleNamespace(invoke=unittest.mock.Mock(
            return_value=SimpleNamespace(content='["My leg hurts, not the left."]')
        ))
        with patch.object(service, "get_llm", return_value=llm):
            self.assertEqual(service.translate_issue(text), "My leg hurts, not the left.")
        messages = llm.invoke.call_args.args[0]
        self.assertIn("Romanized", messages[0].content)
        self.assertIn(text, messages[1].content)


if __name__ == "__main__":
    unittest.main()
