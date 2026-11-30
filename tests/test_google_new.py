"""Legacy Google JSON translation and fallback behavior."""

import os
import unittest
from unittest.mock import Mock, patch

import requests

from sonify.core import translator
from sonify.core.result import Err, Ok


class GoogleNewTests(unittest.TestCase):
    @patch("requests.get")
    def test_accepts_all_supported_response_shapes(self, get):
        for data in (
            {"translation": "Một. Hai."},
            {"translation": ["Một. ", "Hai."]},
            {"sentences": [{"trans": "Một. "}, {"trans": "Hai."}]},
            [[["Một. ", "One."], ["Hai.", "Two."]], None, "en"],
        ):
            with self.subTest(data=data):
                get.return_value.json.return_value = data
                self.assertEqual(
                    translator._google_trans_new("One. Two.", "en", "vi"),
                    Ok("Một. Hai."),
                )

    @patch("requests.get")
    def test_rejects_malformed_and_empty_responses(self, get):
        for data in (
            None,
            [],
            {},
            {"translation": " "},
            {"translation": ["valid", 1]},
            {"sentences": [{"trans": "valid"}, {}]},
            [[["valid"], [None]]],
        ):
            with self.subTest(data=data):
                get.return_value.json.return_value = data
                result = translator._google_trans_new("Hello", "en", "vi")
                self.assertIsInstance(result, Err)

    @patch("requests.get")
    def test_invalid_json_is_error_value(self, get):
        get.return_value.json.side_effect = ValueError("bad JSON")
        result = translator._google_trans_new("Hello", "en", "vi")
        self.assertIsInstance(result, Err)
        assert isinstance(result, Err)
        self.assertEqual(result.error.code, "response")

    @patch.dict(os.environ, {"SONIFY_GOOGLE_NEW_API_KEY": "test-key"})
    @patch("requests.get")
    def test_sends_parameters_and_timeout_without_logging(self, get):
        get.return_value.json.return_value = {"translation": "Xin chào"}
        with patch("builtins.print") as output:
            translator._google_trans_new("Hello", "auto", "vi")
        self.assertEqual(get.call_args.args[0], translator.GOOGLE_NEW_URL)
        params = get.call_args.kwargs["params"]
        self.assertEqual(params["key"], "test-key")
        self.assertEqual(params["query.source_language"], "auto")
        self.assertEqual(params["query.target_language"], "vi")
        self.assertEqual(params["query.text"], "Hello")
        self.assertEqual(get.call_args.kwargs["timeout"], (5, 15))
        output.assert_not_called()

    @patch("requests.get")
    def test_http_error_does_not_expose_key_or_text(self, get):
        response = requests.Response()
        response.status_code = 403
        get.return_value.raise_for_status.side_effect = requests.HTTPError(
            "https://example.test?key=secret-key&text=private-text", response=response
        )
        result = translator._google_trans_new("Hello", "en", "vi")
        self.assertIsInstance(result, Err)
        assert isinstance(result, Err)
        self.assertIn("403", result.error.message)
        self.assertNotIn("secret-key", result.error.message)
        self.assertNotIn("private-text", result.error.message)

    @patch("requests.get")
    def test_fallback_http_errors_do_not_expose_text(self, get):
        response = requests.Response()
        response.status_code = 429
        get.return_value.raise_for_status.side_effect = requests.HTTPError(
            "https://example.test?q=private-text", response=response
        )
        for result in (
            translator._translate_google_mobile("private-text", "en", "vi"),
            translator.translate_mymemory("private-text", "en", "vi"),
        ):
            self.assertIsInstance(result, Err)
            assert isinstance(result, Err)
            self.assertIn("429", result.error.message)
            self.assertNotIn("private-text", result.error.message)

    def test_reuses_supplied_session(self):
        session = Mock()
        session.get.return_value.json.return_value = {"translation": "Xin chào"}
        self.assertEqual(
            translator._google_trans_new("Hello", "en", "vi", session=session),
            Ok("Xin chào"),
        )
        session.get.assert_called_once()

    @patch("sonify.core.translator._translate_google_mobile")
    @patch("sonify.core.translator._google_trans_new", return_value=Ok("Xin chào"))
    def test_json_success_skips_mobile(self, new, mobile):
        self.assertEqual(
            translator.translate_google("Hello", "en", "vi"), Ok("Xin chào")
        )
        new.assert_called_once()
        mobile.assert_not_called()

    @patch(
        "sonify.core.translator._translate_google_mobile", return_value=Ok("Xin chào")
    )
    @patch(
        "sonify.core.translator._google_trans_new",
        return_value=Err(translator.TranslationError("request", "HTTP 403")),
    )
    def test_json_failure_uses_mobile(self, new, mobile):
        self.assertEqual(
            translator.translate_google("Hello", "en", "vi"), Ok("Xin chào")
        )
        mobile.assert_called_once()

    def test_both_google_errors_are_preserved(self):
        with (
            patch(
                "sonify.core.translator._google_trans_new",
                return_value=Err(translator.TranslationError("request", "HTTP 403")),
            ),
            patch(
                "sonify.core.translator._translate_google_mobile",
                return_value=Err(
                    translator.TranslationError("response", "missing HTML")
                ),
            ),
        ):
            result = translator.translate_google("Hello", "en", "vi")
        assert isinstance(result, Err)
        self.assertIn("HTTP 403", result.error.message)
        self.assertIn("missing HTML", result.error.message)

    @patch("requests.get")
    def test_empty_and_same_language_inputs_skip_network(self, get):
        self.assertIsInstance(translator._google_trans_new(" ", "en", "vi"), Err)
        self.assertEqual(
            translator._google_trans_new("Xin chào", "vi", "vi"), Ok("Xin chào")
        )
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
