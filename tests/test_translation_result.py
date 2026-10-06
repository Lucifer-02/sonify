"""Translation failures remain values and never reach speech synthesis."""

import unittest
from unittest.mock import Mock, patch

import requests

from sonify.cli import main
from sonify.core import translator
from sonify.core.orchestration import Job, Orchestrator, State
from sonify.core.result import Err, Ok


class TranslationResultTests(unittest.TestCase):
    def setUp(self):
        translator.clear_translation_cache()

    def test_empty_input_returns_error_without_calling_providers(self):
        with patch("sonify.core.translator.translate_mymemory") as provider:
            result = translator.translate(" \n ", "vi")
        self.assertIsInstance(result, Err)
        assert isinstance(result, Err)
        self.assertEqual(result.error.code, "invalid_input")
        provider.assert_not_called()

    @patch("requests.get", side_effect=requests.Timeout("timed out"))
    def test_network_failures_are_error_values(self, _get):
        for provider in (translator.translate_mymemory, translator.translate_google):
            with self.subTest(provider=provider.__name__):
                result = provider("Hello", "en", "vi")
                self.assertIsInstance(result, Err)
                assert isinstance(result, Err)
                self.assertEqual(result.error.code, "request")

    @patch("requests.get")
    def test_http_failure_is_an_error_value(self, get):
        get.return_value.raise_for_status.side_effect = requests.HTTPError("403")
        self.assertIsInstance(translator.translate_google("Hello", "en", "vi"), Err)

    @patch("requests.get")
    def test_invalid_json_and_malformed_response_are_error_values(self, get):
        get.return_value.json.side_effect = ValueError("invalid JSON")
        self.assertIsInstance(translator.translate_mymemory("Hello", "en", "vi"), Err)
        get.return_value.json.side_effect = None
        for data in ([], {"responseStatus": 200, "responseData": None}):
            get.return_value.json.return_value = data
            self.assertIsInstance(
                translator.translate_mymemory("Hello", "en", "vi"), Err
            )

    @patch("requests.get")
    def test_missing_google_translation_is_an_error_value(self, get):
        get.return_value.text = "<html>No translation</html>"
        self.assertIsInstance(translator.translate_google("Hello", "en", "vi"), Err)

    def test_unsupported_language_returns_error(self):
        result = translator.mymemory_code("not-a-language")
        self.assertIsInstance(result, Err)
        assert isinstance(result, Err)
        self.assertEqual(result.error.code, "unsupported_language")

    def test_both_provider_failures_preserve_error_details(self):
        with (
            patch(
                "sonify.core.translator.translate_mymemory",
                return_value=Err(
                    translator.TranslationError("request", "quota exceeded")
                ),
            ),
            patch(
                "sonify.core.translator.translate_google",
                return_value=Err(translator.TranslationError("request", "timed out")),
            ),
        ):
            result = translator.translate("Hello", "vi", "en")
        self.assertIsInstance(result, Err)
        assert isinstance(result, Err)
        self.assertEqual(result.error.code, "providers")
        self.assertIn("quota exceeded", result.error.message)
        self.assertIn("timed out", result.error.message)

    def test_fallback_preserves_successful_primary_chunks(self):
        value = "First sentence. Second sentence."
        with (
            patch.object(translator, "GOOGLE_CHUNK_BYTES", 16),
            patch(
                "sonify.core.translator.translate_google",
                side_effect=[
                    Ok("Đầu tiên."),
                    Err(translator.TranslationError("request", "failed")),
                ],
            ) as google,
            patch(
                "sonify.core.translator.translate_mymemory", return_value=Ok("Thứ hai.")
            ) as memory,
        ):
            self.assertEqual(
                translator.translate(value, "vi", "en"), Ok("Đầu tiên. Thứ hai.")
            )
        self.assertEqual(google.call_count, 2)
        self.assertEqual(memory.call_args.args, ("Second sentence.", "en", "vi"))

    def test_cli_reports_error_and_skips_speech(self):
        failure = Err(translator.TranslationError("providers", "translation failed"))
        with (
            patch("sys.argv", ["sonify", "--text", "Hello"]),
            patch("sonify.core.translator.translate", return_value=failure),
            patch("sonify.cli.audio.speak") as speak,
            patch("sys.stderr") as stderr,
        ):
            with self.assertRaises(SystemExit) as exit_result:
                main()
        self.assertEqual(exit_result.exception.code, 1)
        self.assertIn(
            "translation failed",
            "".join(call.args[0] for call in stderr.write.call_args_list),
        )
        speak.assert_not_called()

    def test_background_reports_error_and_returns_to_idle(self):
        synthesize, playback = Mock(), Mock()
        machine = Orchestrator(Mock(return_value="Hello"), synthesize, playback)
        machine.current = Job()
        machine.state = State.EXTRACTING
        with patch(
            "sonify.core.translator.translate",
            return_value=Err(
                translator.TranslationError("providers", "translation failed")
            ),
        ):
            machine._run(machine.current, {"target": "vi", "source": "en"})
        synthesize.assert_not_called()
        playback.assert_not_called()
        self.assertEqual(machine.state, State.IDLE)
        self.assertIsNone(machine.current)


if __name__ == "__main__":
    unittest.main()
