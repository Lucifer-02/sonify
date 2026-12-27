"""Command line interface for the desktop application."""

import argparse
import os
import sys
import tempfile
from pathlib import Path

from .core import tts
from .core.errors import SonifyError, redact_urls, user_message
from .core.instrumentation import LOGGER, log_failure, stage
from .core.result import Err
from .diagnostics import configure_logging, doctor, log_path
from .platform import audio, ipc, selection, usage, voices
from .platform.hotkey import install_hotkey


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser without running application actions."""
    parser = argparse.ArgumentParser(
        description="Dịch và đọc văn bản đang bôi đen trên X11 hoặc Wayland."
    )
    parser.add_argument("--version", action="store_true", help="In phiên bản và thoát")
    actions = parser.add_mutually_exclusive_group()
    parser.add_argument(
        "--debug", action="store_true", help="Ghi log chi tiết để chẩn đoán lỗi"
    )
    parser.add_argument(
        "--record-selections",
        action="store_true",
        help="Lưu nội dung vùng chọn vào JSONL riêng để phân tích sử dụng",
    )
    actions.add_argument(
        "--doctor",
        action="store_true",
        help="Kiểm tra môi trường và daemon, không gọi mạng",
    )
    actions.add_argument(
        "--log-path", action="store_true", help="In đường dẫn file log"
    )
    parser.add_argument("--to", default="vi", help="Mã ngôn ngữ đích, mặc định: vi")
    parser.add_argument(
        "--from",
        dest="source",
        default="auto",
        help="Mã ngôn ngữ nguồn, mặc định: auto",
    )
    parser.add_argument(
        "--voice",
        help="Tên giọng đã tải hoặc đường dẫn mô hình, với engine hỗ trợ chọn giọng",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=tts.DEFAULT_SPEED,
        help="Tốc độ phát 0.5–2.0; mặc định: 2.0",
    )
    parser.add_argument(
        "--tts-engine",
        choices=tts.ENGINES,
        default=tts.DEFAULT_ENGINE,
        help=(
            f"Engine TTS: auto (mặc định; {tts.ONLINE_ENGINE}, "
            f"lỗi thì {tts.OFFLINE_ENGINE}), fast-tts (online), gtts (online), "
            "offline-tts (offline), piper (offline)"
        ),
    )
    actions.add_argument(
        "--download-voice",
        nargs="?",
        const="",
        metavar="NAME",
        help=(
            "Tải giọng cho ngôn ngữ --to để dùng offline "
            f"(engine mặc định: {tts.OFFLINE_ENGINE})"
        ),
    )
    parser.add_argument("--text", help="Dùng văn bản này thay cho đoạn đang bôi đen")
    parser.add_argument(
        "--selection-backend",
        choices=selection.BACKENDS,
        default="auto",
        help="Cách đọc vùng chọn: auto, wl-paste, xclip hoặc xsel",
    )
    actions.add_argument("--speak-text", help="Đọc văn bản trực tiếp, bỏ qua bước dịch")
    parser.add_argument(
        "--no-play", action="store_true", help="Chỉ in bản dịch, không phát âm"
    )
    actions.add_argument(
        "--install-hotkey", action="store_true", help="Cài phím tắt GNOME"
    )
    actions.add_argument(
        "--toggle", action="store_true", help="Bật hoặc ngắt Sonify chạy nền"
    )
    actions.add_argument(
        "--stop-daemon", action="store_true", help="Dừng Sonify chạy nền"
    )
    actions.add_argument(
        "--status", action="store_true", help="Xem trạng thái Sonify chạy nền"
    )
    parser.add_argument("--binding", default="F3", help="Phím tắt GNOME")
    return parser


def _validate(args: argparse.Namespace) -> tts.TtsOptions:
    """Reject invalid option combinations and return the speech options."""
    if not 0.5 <= args.speed <= 2.0:
        raise SonifyError("Tốc độ phát phải từ 0.5 đến 2.0.")
    options = tts.TtsOptions(args.tts_engine, args.voice)
    if args.no_play and (
        args.speak_text is not None or args.toggle or args.install_hotkey
    ):
        raise SonifyError(
            "--no-play không dùng với --speak-text, --toggle hoặc --install-hotkey."
        )
    return options


def _daemon_request(
    args: argparse.Namespace,
    options: tts.TtsOptions,
    *,
    debug: bool,
    record_selections: bool,
) -> dict[str, str | None]:
    """Build the IPC request for --stop-daemon, --status or --toggle."""
    if args.stop_daemon:
        return {"action": "stop"}
    if args.status:
        return {"action": "status"}
    return {
        "action": "toggle",
        "target": args.to,
        "source": args.source,
        **options.to_request(),
        "speed": str(args.speed),
        "text": args.text,
        "selection_backend": args.selection_backend,
        "debug": "1" if debug else "0",
        "record_selections": "1" if record_selections else "0",
    }


def _run(args: argparse.Namespace) -> None:
    """Configure the application and dispatch the requested action."""
    debug = args.debug or os.environ.get("SONIFY_DEBUG") == "1"
    record_selections = (
        args.record_selections or os.environ.get("SONIFY_RECORD_SELECTIONS") == "1"
    )
    configured_log = configure_logging(debug)
    if args.log_path:
        print(log_path())
        return
    if args.doctor:
        print(doctor())
        return
    LOGGER.info("cli started engine=%s debug=%s", args.tts_engine, debug)
    if debug:
        print(
            f"Sonify log: {configured_log or 'stderr (không ghi được file log)'}",
            file=sys.stderr,
        )
    options = _validate(args)
    if args.install_hotkey:
        install_hotkey(
            args.binding,
            args.to,
            args.source,
            options,
            args.speed,
            args.selection_backend,
            debug=debug,
            record_selections=record_selections,
        )
        return
    if args.download_voice is not None:
        voices.download_voice(args.tts_engine, args.to, args.download_voice)
        return
    if args.stop_daemon or args.status or args.toggle:
        request = _daemon_request(
            args, options, debug=debug, record_selections=record_selections
        )
        print(ipc.send(request))
        return
    usage.configure(record_selections)
    _run_foreground(args, options)


def _run_foreground(args: argparse.Namespace, options: tts.TtsOptions) -> None:
    """Translate input and play speech for a single foreground invocation."""
    # Imported here so hotkey toggles, which only talk to the daemon, skip
    # loading requests and the translation providers.
    from .core import translator

    translated = args.speak_text
    if translated is None:
        if args.text is not None:
            original = args.text
        else:
            with stage("selection"):
                original = selection.selected_text(args.selection_backend)
        if not original.strip():
            raise SonifyError("Văn bản đầu vào trống.")
        result = translator.translate(original, args.to, args.source)
        if isinstance(result, Err):
            LOGGER.error("cli translation failed code=%s", result.error.code)
            print(user_message(result.error), file=sys.stderr)
            raise SystemExit(1)
        translated = result.value
        print(translated, flush=True)
    if not args.no_play:
        with tempfile.TemporaryDirectory(prefix="sonify-") as temp_dir:
            audio.speak(translated, args.to, Path(temp_dir), options, args.speed)


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.version:
        # Package metadata is read only here, off the hotkey startup path.
        from importlib.metadata import version

        print(f"sonify {version('sonify')}")
        parser.exit()
    try:
        _run(args)
    except KeyboardInterrupt:
        LOGGER.info("cli interrupted")
        raise SystemExit(130) from None
    except Exception as exc:
        log_failure("cli", exc)
        message = (
            user_message(exc)
            if isinstance(exc, SonifyError)
            else f"Lỗi: {redact_urls(str(exc))}"
        )
        print(message, file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        usage.shutdown()
