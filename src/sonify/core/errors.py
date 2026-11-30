"""User-facing error types shared by the core and desktop integration."""

import re
from dataclasses import dataclass
from typing import Literal


class SonifyError(Exception):
    """A user-facing Sonify error."""


@dataclass(frozen=True)
class TranslationError:
    """A translation failure returned as a value inside ``Err``."""

    code: Literal[
        "invalid_input",
        "unsupported_language",
        "request",
        "response",
        "providers",
        "cancelled",
    ]
    message: str

    def __str__(self) -> str:
        return self.message


def redact_urls(value: str) -> str:
    """Hide URLs, which may carry selected text or keys, in diagnostics."""
    return re.sub(r"https?://\S+", "[URL]", value)


def user_message(error: BaseException | TranslationError) -> str:
    """Text safe to show in the CLI, --status or bug reports.

    Sonify's own messages are kept (minus URLs); other exceptions may embed
    request URLs, selected text or keys, so only their type is shown.
    """
    if isinstance(error, (SonifyError, TranslationError)):
        return redact_urls(str(error))
    return type(error).__name__
