import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import server


class TranslationTests(unittest.TestCase):
    def test_japanese_input_bypasses_translation(self):
        with patch.object(server.STATE.translator, "translate") as translate:
            for text in ("こんにちは。", "東京"):
                result = server.translate(server.TranslateRequest(text=text))
                self.assertEqual(result, {"text": text, "translated": False})
            translate.assert_not_called()

    def test_vietnamese_input_uses_translator_even_with_a_japanese_place_name(self):
        text = "Tôi muốn đến 東京."
        with patch.object(server.STATE.translator, "translate", return_value="東京に行きたいです。") as translate:
            result = server.translate(server.TranslateRequest(text=text))
            self.assertEqual(result, {"text": "東京に行きたいです。", "translated": True})
            translate.assert_called_once_with(text)

    def test_punctuation_only_does_not_load_translation_model(self):
        with patch.object(server.STATE.translator, "translate") as translate:
            with self.assertRaises(HTTPException) as error:
                server.translate(server.TranslateRequest(text="？！？"))
            self.assertEqual(error.exception.status_code, 400)
            translate.assert_not_called()
