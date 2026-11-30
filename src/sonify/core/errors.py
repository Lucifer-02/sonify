"""User-facing error types shared by the core and desktop integration."""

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
