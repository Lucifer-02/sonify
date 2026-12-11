"""Verify request reduction and preservation of translation context."""

import unittest
from unittest.mock import Mock, patch

from sonify.core import translator
from sonify.core.result import Err, Ok


class TranslationPerformanceTests(unittest.TestCase):
    def setUp(self):
        translator.clear_translation_cache()

    def test_splitting_prefers_sentence_boundary(self):
        self.assertEqual(
            translator.split_text("First sentence. Second sentence is longer.", 30),
            Ok(["First sentence.", "Second sentence is longer."]),
        )

    def test_splitting_keeps_abbreviation_with_sentence(self):
        self.assertEqual(
            translator.split_text("Dr. Smith is here. Next sentence.", 19),
            Ok(["Dr. Smith is here.", "Next sentence."]),
        )

    def test_chunks_preserve_original_whitespace_and_byte_limit(self):
        value = "Chào bạn.\n\nHello world.\nNext line."
        result = translator._split_chunks(value, 16)
        self.assertIsInstance(result, Ok)
        assert isinstance(result, Ok)
        self.assertEqual("".join(c.text + c.separator for c in result.value), value)
        self.assertTrue(all(len(c.text.encode("utf-8")) <= 16 for c in result.value))

    def test_word_at_exact_byte_limit_splits_without_losing_separators(self):
        for word, limit in (
            ("hello", 5),
            ("chào", 5),
            ("a" * 450, 450),
            ("a" * 4500, 4500),
        ):
            for separator in (" ", "\n\n", "\u2003"):
                with self.subTest(limit=limit, separator=separator, word=word[:5]):
                    value = word + separator + "world"
                    chunks = translator._split_chunks(value, limit)
                    self.assertIsInstance(chunks, Ok)
                    assert isinstance(chunks, Ok)
                    self.assertEqual([c.text for c in chunks.value], [word, "world"])
                    self.assertEqual(
                        "".join(c.text + c.separator for c in chunks.value), value
                    )

    def test_early_paragraph_break_does_not_create_tiny_chunk(self):
        value = "Short intro.\n\n" + "word " * 20
        chunks = translator.split_text(value.strip(), 60)
        assert isinstance(chunks, Ok)
        self.assertGreater(len(chunks.value[0].encode("utf-8")), 30)
        self.assertTrue(chunks.value[0].startswith("Short intro.\n\nword"))

    def test_unspaced_cjk_text_splits_after_sentence_marks(self):
        for sentence in (
            "今天天气很好。",
            "今日はいい天気です。",
            "真的吗？",
            "太好了！",
        ):
            with self.subTest(sentence=sentence):
                value = sentence * 300
                chunks = translator._split_chunks(value, 450)
                assert isinstance(chunks, Ok)
                self.assertGreater(len(chunks.value), 1)
                self.assertEqual("".join(c.text for c in chunks.value), value)
                for chunk in chunks.value:
                    self.assertLessEqual(len(chunk.text.encode("utf-8")), 450)
                    self.assertTrue(chunk.text.endswith(sentence[-1]))
                    self.assertEqual(chunk.separator, "")

    def test_cjk_split_keeps_closing_quote_with_its_sentence(self):
        self.assertEqual(
            translator.split_text("他说：「你好。」然后走了。", 27),
            Ok(["他说：「你好。」", "然后走了。"]),
        )

    def test_cjk_split_does_not_separate_repeated_marks(self):
        self.assertEqual(
            translator.split_text("什么？！！我不知道。", 18),
            Ok(["什么？！！", "我不知道。"]),
        )

    def test_cjk_split_prefers_sentence_over_later_comma(self):
        self.assertEqual(
            translator.split_text("第一句话。第二，第三句话。", 27),
            Ok(["第一句话。", "第二，第三句话。"]),
        )

    def test_cjk_split_falls_back_to_comma(self):
        self.assertEqual(
            translator.split_text("春天来了，花儿开了。", 18),
            Ok(["春天来了，", "花儿开了。"]),
        )

    def test_cjk_text_without_punctuation_is_still_rejected(self):
        self.assertIsInstance(translator.split_text("天" * 20, 30), Err)

    def test_translated_cjk_chunks_are_separated_for_spaced_languages(self):
        for translations, expected in (
            (["Một.", "Hai."], "Một. Hai."),
            (["“Một.”", "Hai."], "“Một.” Hai."),
            (["「一。」", "二。"], "「一。」二。"),
        ):
            translator.clear_translation_cache()
            with (
                self.subTest(expected=expected),
                patch.object(translator, "GOOGLE_CHUNK_BYTES", 6),
                patch(
                    "sonify.core.translator.translate_google",
                    side_effect=[Ok(part) for part in translations],
                ),
            ):
                self.assertEqual(
                    translator.translate("一。二。", "vi", "zh-cn"), Ok(expected)
                )

    def test_mymemory_fallback_separates_cjk_chunks(self):
        error = Err(translator.TranslationError("request", "down"))
        with (
            patch.object(translator, "MYMEMORY_CHUNK_BYTES", 6),
            patch("sonify.core.translator.translate_google", return_value=error),
            patch(
                "sonify.core.translator.translate_mymemory",
                side_effect=[Ok("Một."), Ok("Hai.")],
            ),
        ):
            self.assertEqual(
                translator.translate("一。二。", "vi", "zh-cn"), Ok("Một. Hai.")
            )

    def test_larger_requests_reduce_call_count(self):
        value = "This is a sentence with context. " * 100
        before = translator.split_text(value, 450)
        after = translator.split_text(value, 4500)
        assert isinstance(before, Ok) and isinstance(after, Ok)
        self.assertGreater(len(before.value), 1)
        self.assertEqual(len(after.value), 1)

    def test_google_receives_auto_without_local_detection(self):
        with (
            patch("sonify.core.translator._detect_source") as detect,
            patch(
                "sonify.core.translator.translate_google", return_value=Ok("Xin chào")
            ) as google,
        ):
            translator.translate("Hi", "vi")
        self.assertEqual(google.call_args.args, ("Hi", "auto", "vi"))
        detect.assert_not_called()

    def test_translation_keeps_paragraph_separator(self):
        with (
            patch.object(translator, "GOOGLE_CHUNK_BYTES", 6),
            patch(
                "sonify.core.translator.translate_google",
                side_effect=[Ok("Một."), Ok("Hai.")],
            ),
        ):
            self.assertEqual(
                translator.translate("One.\n\nTwo.", "vi", "en"), Ok("Một.\n\nHai.")
            )

    def test_session_is_shared_across_chunks_and_closed(self):
        with (
            patch("requests.Session") as factory,
            patch.object(translator, "GOOGLE_CHUNK_BYTES", 6),
            patch(
                "sonify.core.translator.translate_google", return_value=Ok("dịch")
            ) as google,
        ):
            translator.translate("One. Two.", "vi", "en")
        session = factory.return_value.__enter__.return_value
        self.assertEqual(google.call_count, 2)
        self.assertTrue(
            all(call.kwargs["session"] is session for call in google.call_args_list)
        )
        factory.return_value.__exit__.assert_called_once()

    def test_provider_uses_supplied_session(self):
        session = Mock()
        session.get.return_value.text = (
            '<div class="t0">Xin <span>chào</span> bạn</div>'
        )
        self.assertEqual(
            translator.translate_google("Hello", "en", "vi", session=session),
            Ok("Xin chào bạn"),
        )
        self.assertEqual(session.get.call_count, 2)
        self.assertTrue(
            all(
                call.kwargs["timeout"] == (5, 15) for call in session.get.call_args_list
            )
        )

    def test_repeat_translation_uses_cache(self):
        with patch(
            "sonify.core.translator.translate_google", return_value=Ok("Xin chào")
        ) as google:
            first = translator.translate("Hello", "vi", "en")
            self.assertEqual(translator.translate("Hello", "vi", "en"), first)
        google.assert_called_once()

    def test_cache_keys_include_languages(self):
        with patch(
            "sonify.core.translator.translate_google", return_value=Ok("translated")
        ) as google:
            for target, source in (("vi", "en"), ("fr", "en"), ("vi", "auto")):
                translator.translate("Hello", target, source)
        self.assertEqual(google.call_count, 3)

    def test_cache_expires(self):
        with (
            patch("sonify.core.translator.time.monotonic", side_effect=[0, 601, 601]),
            patch(
                "sonify.core.translator.translate_google", return_value=Ok("Xin chào")
            ) as google,
        ):
            translator.translate("Hello", "vi", "en")
            translator.translate("Hello", "vi", "en")
        self.assertEqual(google.call_count, 2)

    def test_cache_evicts_oldest_entry(self):
        with (
            patch.object(translator, "CACHE_MAX_ENTRIES", 2),
            patch(
                "sonify.core.translator.translate_google", return_value=Ok("dịch")
            ) as google,
        ):
            for value in ("one", "two", "three", "one"):
                translator.translate(value, "vi", "en")
        self.assertEqual(google.call_count, 4)

    def test_failures_are_not_cached(self):
        failure = Err(translator.TranslationError("request", "failed"))
        with (
            patch(
                "sonify.core.translator.translate_google", return_value=failure
            ) as google,
            patch("sonify.core.translator.translate_mymemory", return_value=failure),
        ):
            translator.translate("Hello", "vi", "en")
            translator.translate("Hello", "vi", "en")
        self.assertEqual(google.call_count, 2)

    def test_large_entries_are_not_cached(self):
        with (
            patch.object(translator, "CACHE_MAX_ENTRY_BYTES", 1),
            patch(
                "sonify.core.translator.translate_google", return_value=Ok("Xin chào")
            ) as google,
        ):
            translator.translate("Hello", "vi", "en")
            translator.translate("Hello", "vi", "en")
        self.assertEqual(google.call_count, 2)

    def test_fallback_detects_language_once_for_multiple_chunks(self):
        with (
            patch.object(translator, "GOOGLE_CHUNK_BYTES", 6),
            patch("sonify.core.translator._detect_source", return_value="en") as detect,
            patch(
                "sonify.core.translator.translate_google",
                return_value=Err(translator.TranslationError("request", "failed")),
            ),
            patch(
                "sonify.core.translator.translate_mymemory", return_value=Ok("dịch")
            ) as memory,
        ):
            result = translator.translate("One. Two.", "vi")
        self.assertIsInstance(result, Ok)
        detect.assert_called_once_with("One. Two.")
        self.assertTrue(all(call.args[1] == "en" for call in memory.call_args_list))

    def test_same_language_returns_input_without_requests(self):
        with patch("requests.Session") as session:
            self.assertEqual(
                translator.translate("Xin chào\n\nBạn", "vi", "vi"),
                Ok("Xin chào\n\nBạn"),
            )
        session.assert_not_called()


class SessionPoolTests(unittest.TestCase):
    def setUp(self):
        translator.clear_translation_cache()
        self.created: list[Mock] = []

        def factory() -> Mock:
            self.created.append(Mock())
            return self.created[-1]

        patcher = patch("requests.Session", side_effect=factory)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_consecutive_translations_reuse_one_session(self):
        pool = translator.SessionPool(max_idle=4)
        with patch(
            "sonify.core.translator.translate_google", return_value=Ok("dịch")
        ) as google:
            translator.translate("One.", "vi", "en", session_pool=pool)
            translator.translate("Two.", "vi", "en", session_pool=pool)
        self.assertEqual(len(self.created), 1)
        sessions = {call.kwargs["session"] for call in google.call_args_list}
        self.assertEqual(sessions, set(self.created))
        self.created[0].close.assert_not_called()

    def test_concurrent_users_never_share_a_session(self):
        pool = translator.SessionPool(max_idle=4)
        with pool.session() as first, pool.session() as second:
            self.assertIsNot(first, second)
        with pool.session() as reused:
            self.assertIn(reused, {first, second})
        self.assertEqual(len(self.created), 2)

    def test_all_expired_sessions_are_closed(self):
        pool = translator.SessionPool(max_idle=4, idle_timeout=10.0)
        now = 0.0
        with patch("sonify.core.translator.time.monotonic", side_effect=lambda: now):
            with pool.session(), pool.session():
                pass
            now = 11.0
            with pool.session():
                pass
        first, second, new = self.created
        first.close.assert_called_once()
        second.close.assert_called_once()
        new.close.assert_not_called()

    def test_session_is_discarded_after_unexpected_error(self):
        pool = translator.SessionPool(max_idle=4)
        with self.assertRaises(RuntimeError), pool.session():
            raise RuntimeError("unexpected")
        with pool.session():
            pass
        broken, fresh = self.created
        broken.close.assert_called_once()
        fresh.close.assert_not_called()

    def test_close_releases_idle_and_in_flight_sessions(self):
        pool = translator.SessionPool(max_idle=4)
        in_flight = pool.session()
        in_flight.__enter__()
        with pool.session():
            pass
        busy, idle = self.created
        pool.close()
        idle.close.assert_called_once()
        busy.close.assert_not_called()
        in_flight.__exit__(None, None, None)
        busy.close.assert_called_once()

    def test_idle_sessions_are_bounded(self):
        pool = translator.SessionPool(max_idle=1)
        with pool.session(), pool.session():
            pass
        self.assertEqual(sum(session.close.called for session in self.created), 1)


if __name__ == "__main__":
    unittest.main()
