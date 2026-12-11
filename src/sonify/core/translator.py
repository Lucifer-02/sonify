"""Free online translation with explicit success and error values."""

import contextlib
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass

import requests

from .errors import TranslationError
from .instrumentation import LOGGER, stage
from .result import Err, Ok, Result

__all__ = [
    "SessionPool",
    "TranslationError",
    "clear_translation_cache",
    "split_text",
    "translate",
]

REGIONAL_CODES = {"en": "en-US", "vi": "vi-VN", "zh-cn": "zh-CN", "zh-tw": "zh-TW"}


GOOGLE_NEW_URL = "https://translate-pa.googleapis.com/v1/translate"
# Compatibility key from the previous utility; callers can override it.
GOOGLE_NEW_API_KEY = "AIzaSyDLEeFI5OtFBwYBIoK_jj5m32rZK5CkCXA"
GOOGLE_CHUNK_BYTES = 4500
MYMEMORY_CHUNK_BYTES = 450
CACHE_TTL = 600.0
CACHE_MAX_ENTRIES = 128
CACHE_MAX_ENTRY_BYTES = 65536
# Idle sessions older than this are closed instead of reused. Measured against
# the Google JSON endpoint (2026-11): reuse worked after 30-120 s idle, failed
# after 240 s (the dropped connection went undetected), and recovered at 400 s.
SESSION_IDLE_TIMEOUT = 60.0
_cache: OrderedDict[tuple[str, str, str], tuple[float, str]] = OrderedDict()
_cache_lock = threading.Lock()
_ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "prof", "ts", "ths", "tp", "q", "e.g", "i.e"}
_PARAGRAPH_BREAK = re.compile(r"\r?\n[ \t]*\r?\n")
# Chinese and Japanese are written without spaces, so these marks also end words.
_CJK_SENTENCE_MARKS = "。！？｡"
_CJK_MARKS = _CJK_SENTENCE_MARKS + "，、；､"
_CLOSERS = "」』”’）】》〉｣)]"
# A cut before these would strand punctuation at the start of the next chunk.
_NO_CUT_BEFORE = _CJK_MARKS + _CLOSERS + "\"'"


@dataclass(frozen=True)
class _Chunk:
    text: str
    separator: str


def _request_detail(exc: requests.RequestException) -> str:
    """Describe a request failure without the URL, query text or API key."""
    status = exc.response.status_code if exc.response is not None else None
    return f"HTTP {status}" if status is not None else type(exc).__name__


class SessionPool:
    """Reuse HTTPS connections across translations in a long-lived process.

    Each session is lent to one thread at a time, so a cancelled job that is
    still finishing a request never shares a session with the next job.
    """

    def __init__(
        self,
        *,
        max_idle: int,
        idle_timeout: float = SESSION_IDLE_TIMEOUT,
    ) -> None:
        self.max_idle = max_idle
        self.idle_timeout = idle_timeout
        self._lock = threading.Lock()
        self._idle: list[tuple[float, requests.Session]] = []
        self._closed = False

    @contextlib.contextmanager
    def session(self) -> Iterator[requests.Session]:
        session = self._acquire()
        try:
            yield session
        except BaseException:
            session.close()
            raise
        self._release(session)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            idle, self._idle = self._idle, []
        for _, session in idle:
            session.close()

    def _acquire(self) -> requests.Session:
        with self._lock:
            now = time.monotonic()
            fresh = [(t, s) for t, s in self._idle if now - t < self.idle_timeout]
            expired = [s for t, s in self._idle if now - t >= self.idle_timeout]
            reused = fresh.pop()[1] if fresh else None
            self._idle = fresh
        for session in expired:
            session.close()
        LOGGER.debug("translation session=%s", "reused" if reused else "new")
        return reused or requests.Session()

    def _release(self, session: requests.Session) -> None:
        with self._lock:
            if not self._closed and len(self._idle) < self.max_idle:
                self._idle.append((time.monotonic(), session))
                return
        session.close()


def clear_translation_cache() -> None:
    """Discard translations held in this process's memory."""
    with _cache_lock:
        _cache.clear()


def _cache_get(key: tuple[str, str, str]) -> str | None:
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return None
        timestamp, value = entry
        if time.monotonic() - timestamp >= CACHE_TTL:
            del _cache[key]
            return None
        _cache.move_to_end(key)
        return value


def _cache_put(key: tuple[str, str, str], value: str) -> None:
    if len(key[0].encode("utf-8")) + len(value.encode("utf-8")) > CACHE_MAX_ENTRY_BYTES:
        return
    with _cache_lock:
        _cache[key] = (time.monotonic(), value)
        _cache.move_to_end(key)
        while len(_cache) > CACHE_MAX_ENTRIES:
            _cache.popitem(last=False)


def _split_chunks(value: str, limit: int) -> Result[list[_Chunk], TranslationError]:
    if limit <= 0:
        return Err(TranslationError("invalid_input", "Giới hạn dịch phải lớn hơn 0."))
    value = value.strip()
    chunks: list[_Chunk] = []
    # Boundaries before half the budget would waste a request on a tiny chunk.
    minimum = limit // 2
    start = 0
    while start < len(value):
        end = start
        size = 0
        word_boundary = sentence_boundary = paragraph_boundary = None
        while end < len(value):
            # A separator may lie just outside the byte budget; the preceding
            # text still fits and can be sent without that separator.
            if value[end].isspace() and end > start and not value[end - 1].isspace():
                word_boundary = end
                if size >= minimum and value[end - 1] in ".!?。！？":
                    last_word = value[max(start, end - 20) : end].rsplit(None, 1)[-1]
                    if last_word.lower().rstrip(".") not in _ABBREVIATIONS:
                        sentence_boundary = end
                if size >= minimum and _PARAGRAPH_BREAK.match(value, end):
                    paragraph_boundary = end
            if end > start and (mark := _cjk_mark(value, start, end)):
                word_boundary = end
                if size >= minimum and mark in _CJK_SENTENCE_MARKS:
                    sentence_boundary = end
            size += len(value[end].encode("utf-8"))
            if size > limit:
                break
            end += 1
        if end == len(value):
            chunks.append(_Chunk(value[start:], ""))
            break
        boundary = paragraph_boundary or sentence_boundary or word_boundary
        if boundary is None:
            return Err(
                TranslationError(
                    "invalid_input", "Văn bản chứa một từ quá dài để dịch."
                )
            )
        next_start = boundary
        while next_start < len(value) and value[next_start].isspace():
            next_start += 1
        chunks.append(_Chunk(value[start:boundary], value[boundary:next_start]))
        start = next_start
    return Ok(chunks)


def _cjk_mark(value: str, start: int, end: int) -> str:
    """Return the CJK mark that permits an unspaced cut at ``end``, if any."""
    if value[end] in _NO_CUT_BEFORE or value[end].isspace():
        return ""
    last = end - 1
    while last > start and value[last] in _CLOSERS:
        last -= 1
    return value[last] if value[last] in _CJK_MARKS else ""


def _with_separator(translated: str, chunk: _Chunk, *, last: bool) -> str:
    """Rejoin a translated chunk, spacing sentences that were cut without one."""
    if last or chunk.separator:
        return translated + chunk.separator
    if translated[-1:].isspace() or translated.rstrip(_CLOSERS + "\"'").endswith(
        tuple(_CJK_MARKS)
    ):
        return translated
    return translated + " "


def split_text(
    value: str, limit: int = GOOGLE_CHUNK_BYTES
) -> Result[list[str], TranslationError]:
    """Split at paragraphs or sentences before words, respecting UTF-8 bytes."""
    chunks = _split_chunks(value, limit)
    if isinstance(chunks, Err):
        return chunks
    return Ok([chunk.text for chunk in chunks.value])


def mymemory_code(code: str) -> Result[str, TranslationError]:
    from deep_translator.constants import MY_MEMORY_LANGUAGES_TO_CODES

    values = set(MY_MEMORY_LANGUAGES_TO_CODES.values())
    if code in values:
        return Ok(code)
    regional = REGIONAL_CODES.get(code.lower())
    if regional in values:
        return Ok(regional)
    matches = sorted(
        value for value in values if value.lower().startswith(f"{code.lower()}-")
    )
    if matches:
        return Ok(matches[0])
    return Err(
        TranslationError(
            "unsupported_language", f"MyMemory không hỗ trợ mã ngôn ngữ: {code}"
        )
    )


def translate_mymemory(
    value: str, source: str, target: str, *, session: requests.Session | None = None
) -> Result[str, TranslationError]:
    if source == target:
        return Ok(value)
    source_code = mymemory_code(source)
    if isinstance(source_code, Err):
        return source_code
    target_code = mymemory_code(target)
    if isinstance(target_code, Err):
        return target_code
    try:
        response = (session.get if session is not None else requests.get)(
            "https://api.mymemory.translated.net/get",
            params={"q": value, "langpair": f"{source_code.value}|{target_code.value}"},
            timeout=(5, 15),
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        return Err(TranslationError("request", f"MyMemory: {_request_detail(exc)}"))
    try:
        data = response.json()
    except ValueError:
        return Err(TranslationError("response", "MyMemory trả về JSON không hợp lệ."))
    if not isinstance(data, dict):
        return Err(
            TranslationError("response", "MyMemory trả về dữ liệu không hợp lệ.")
        )
    if data.get("responseStatus") != 200:
        return Err(
            TranslationError(
                "response", f"MyMemory: {data.get('responseDetails', 'lỗi dịch')}"
            )
        )
    response_data = data.get("responseData")
    translated = (
        response_data.get("translatedText") if isinstance(response_data, dict) else None
    )
    if not isinstance(translated, str) or not translated.strip():
        return Err(TranslationError("response", "MyMemory không trả về bản dịch."))
    return Ok(translated)


def _google_trans_new(
    source_text: str,
    source_lang: str = "auto",
    target_lang: str = "en",
    *,
    session: requests.Session | None = None,
) -> Result[str, TranslationError]:
    """Call the legacy utility's JSON endpoint and preserve every segment."""
    if not source_text.strip():
        return Err(TranslationError("invalid_input", "Văn bản đầu vào trống."))
    if source_lang == target_lang:
        return Ok(source_text)
    try:
        response = (session.get if session is not None else requests.get)(
            GOOGLE_NEW_URL,
            params={
                "params.client": "gtx",
                "query.source_language": source_lang,
                "query.target_language": target_lang,
                "query.display_language": "en-US",
                "data_types": "TRANSLATION",
                "key": os.environ.get("SONIFY_GOOGLE_NEW_API_KEY", GOOGLE_NEW_API_KEY),
                "query.text": source_text,
            },
            headers={
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0",
            },
            timeout=(5, 15),
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        # RequestException strings may contain the URL, input text and API key.
        return Err(TranslationError("request", f"Google JSON: {_request_detail(exc)}"))
    try:
        data = response.json()
    except ValueError:
        return Err(
            TranslationError("response", "Google JSON trả về JSON không hợp lệ.")
        )
    segments: list[str] = []
    if isinstance(data, dict):
        translated = data.get("translation")
        if isinstance(translated, str):
            segments = [translated]
        elif isinstance(translated, list) and all(
            isinstance(p, str) for p in translated
        ):
            segments = translated
        elif isinstance(data.get("sentences"), list):
            for sentence in data["sentences"]:
                if not isinstance(sentence, dict) or not isinstance(
                    sentence.get("trans"), str
                ):
                    return Err(
                        TranslationError(
                            "response", "Google JSON trả về đoạn dịch không hợp lệ."
                        )
                    )
                segments.append(sentence["trans"])
    elif isinstance(data, list) and data and isinstance(data[0], list):
        for segment in data[0]:
            if (
                not isinstance(segment, list)
                or not segment
                or not isinstance(segment[0], str)
            ):
                return Err(
                    TranslationError(
                        "response", "Google JSON trả về đoạn dịch không hợp lệ."
                    )
                )
            segments.append(segment[0])
    result = "".join(segments)
    if not result.strip():
        return Err(
            TranslationError("response", "Google JSON không trả về bản dịch hợp lệ.")
        )
    return Ok(result)


def translate_google(
    value: str,
    source: str,
    target: str,
    *,
    session: requests.Session | None = None,
    cancelled: threading.Event | None = None,
) -> Result[str, TranslationError]:
    """Try Google's JSON endpoint before falling back to the mobile page."""
    if cancelled is not None and cancelled.is_set():
        return Err(TranslationError("cancelled", "Đã hủy dịch."))
    primary = _google_trans_new(value, source, target, session=session)
    if cancelled is not None and cancelled.is_set():
        return Err(TranslationError("cancelled", "Đã hủy dịch."))
    if isinstance(primary, Ok):
        return primary
    LOGGER.warning(
        "translation provider=google-json fallback=google-mobile code=%s",
        primary.error.code,
    )
    fallback = _translate_google_mobile(value, source, target, session=session)
    if cancelled is not None and cancelled.is_set():
        return Err(TranslationError("cancelled", "Đã hủy dịch."))
    if isinstance(fallback, Ok):
        return fallback
    return Err(
        TranslationError(
            fallback.error.code,
            f"{primary.error}; {fallback.error}",
        )
    )


def _translate_google_mobile(
    value: str, source: str, target: str, *, session: requests.Session | None = None
) -> Result[str, TranslationError]:
    from bs4 import BeautifulSoup

    if source == target:
        return Ok(value)
    try:
        response = (session.get if session is not None else requests.get)(
            "https://translate.google.com/m",
            params={"q": value, "sl": source, "tl": target},
            timeout=(5, 15),
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        return Err(TranslationError("request", f"Google: {_request_detail(exc)}"))
    soup = BeautifulSoup(response.text, "html.parser")
    element = soup.select_one("div.t0, div.result-container")
    if element is None:
        return Err(TranslationError("response", "Google không trả về bản dịch."))
    translated = element.get_text().strip()
    if not translated:
        return Err(TranslationError("response", "Google trả về bản dịch trống."))
    return Ok(translated)


def _detect_source(value: str) -> str:
    from langdetect import DetectorFactory, detect
    from langdetect.lang_detect_exception import LangDetectException

    DetectorFactory.seed = 0
    try:
        return detect(value)
    except LangDetectException:
        return "auto"


def _translate_parts(
    value: str,
    source: str,
    target: str,
    session: requests.Session,
    cancelled: threading.Event | None = None,
) -> Result[str, TranslationError]:
    chunks = _split_chunks(value, GOOGLE_CHUNK_BYTES)
    if isinstance(chunks, Err):
        return chunks
    LOGGER.debug(
        "translation chunks=%d source=%s target=%s", len(chunks.value), source, target
    )
    parts: list[str] = []
    fallback_source = source
    for index, chunk in enumerate(chunks.value):
        if cancelled is not None and cancelled.is_set():
            return Err(TranslationError("cancelled", "Đã hủy dịch."))
        result = translate_google(
            chunk.text, source, target, session=session, cancelled=cancelled
        )
        if cancelled is not None and cancelled.is_set():
            return Err(TranslationError("cancelled", "Đã hủy dịch."))
        if isinstance(result, Err):
            if result.error.code == "cancelled":
                return result
            LOGGER.warning("translation fallback=mymemory code=%s", result.error.code)
            google_error = result.error
            if fallback_source == "auto":
                fallback_source = _detect_source(value)
            fallback_chunks = _split_chunks(chunk.text, MYMEMORY_CHUNK_BYTES)
            if isinstance(fallback_chunks, Err):
                return fallback_chunks
            fallback_parts: list[str] = []
            for small_index, small_chunk in enumerate(fallback_chunks.value):
                if cancelled is not None and cancelled.is_set():
                    return Err(TranslationError("cancelled", "Đã hủy dịch."))
                fallback = translate_mymemory(
                    small_chunk.text, fallback_source, target, session=session
                )
                if cancelled is not None and cancelled.is_set():
                    return Err(TranslationError("cancelled", "Đã hủy dịch."))
                if isinstance(fallback, Err):
                    return Err(
                        TranslationError(
                            "providers",
                            "Cả hai dịch vụ dịch đều thất bại: "
                            f"Google: {google_error}; "
                            f"MyMemory: {fallback.error}",
                        )
                    )
                fallback_parts.append(
                    _with_separator(
                        fallback.value,
                        small_chunk,
                        last=small_index == len(fallback_chunks.value) - 1,
                    )
                )
            result = Ok("".join(fallback_parts))
        parts.append(
            _with_separator(result.value, chunk, last=index == len(chunks.value) - 1)
        )
    translated = "".join(parts)
    if not translated.strip():
        return Err(TranslationError("response", "Dịch vụ dịch không trả về nội dung."))
    return Ok(translated)


def _translate(
    value: str,
    target: str,
    source: str = "auto",
    cancelled: threading.Event | None = None,
    session_pool: SessionPool | None = None,
) -> Result[str, TranslationError]:
    """Use Google with server detection; fall back only for failed chunks."""
    if not value.strip():
        return Err(TranslationError("invalid_input", "Văn bản đầu vào trống."))
    if cancelled is not None and cancelled.is_set():
        return Err(TranslationError("cancelled", "Đã hủy dịch."))
    if source == target:
        return Ok(value)
    key = (value, source, target)
    cached = _cache_get(key)
    if cached is not None:
        LOGGER.debug("translation cache=hit")
        return Ok(cached)
    sessions = (
        session_pool.session() if session_pool is not None else requests.Session()
    )
    with sessions as session:
        result = _translate_parts(value, source, target, session, cancelled)
    if cancelled is not None and cancelled.is_set():
        return Err(TranslationError("cancelled", "Đã hủy dịch."))
    if isinstance(result, Ok):
        _cache_put(key, result.value)
    return result


def translate(
    value: str,
    target: str,
    source: str = "auto",
    *,
    cancelled: threading.Event | None = None,
    session_pool: SessionPool | None = None,
) -> Result[str, TranslationError]:
    """Translate with cancellation between requests and stage diagnostics.

    Without ``session_pool`` each call opens and closes its own HTTP session;
    long-lived callers pass a pool to keep connections warm between calls.
    """
    with stage("translation"):
        result = _translate(value, target, source, cancelled, session_pool)
    if isinstance(result, Err):
        LOGGER.warning("translation failed code=%s", result.error.code)
    return result
