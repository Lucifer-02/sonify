"""Translate selected desktop text and read it aloud."""


def main() -> None:
    from .cli import main as cli_main

    cli_main()


__all__ = ["main"]
