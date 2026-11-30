"""Command line interface for the desktop application."""

import argparse
import os
import sys
import tempfile
from pathlib import Path

from .core import tts
from .core.errors import SonifyError
from .core.instrumentation import LOGGER, log_failure, stage
from .core.result import Err
from .diagnostics import configure_logging, doctor, log_path
from .platform import audio, selection, usage, voices
from .platform.hotkey import install_hotkey
from .platform.paths import voice_dir


class _VersionAction(argparse.Action):
    """Read package metadata only when --version is requested."""

    def __init__(self, option_strings: list[str], dest: str, **kwargs) -> None:
        super().__init__(option_strings, dest, nargs=0, help="In phiên bản và thoát")

    def __call__(self, parser, namespace, values, option_string=None) -> None:
        from importlib.metadata import version

        print(f"sonify {version('sonify')}")
        parser.exit()


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser without running application actions."""
    parser = argparse.ArgumentParser(
        description="Dịch và đọc văn bản đang bôi đen trên X11 hoặc Wayland."
    )
    parser.add_argument("--version", action=_VersionAction)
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
    parser.add_argument("--voice", help="Tên giọng Piper hoặc đường dẫn .onnx")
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
            "Engine TTS: fast-tts (online, mặc định), gtts (online), "
            "piper (offline), auto (gtts rồi piper khi lỗi)"
        ),
    )
    actions.add_argument(
        "--download-voice",
        nargs="?",
        const=tts.PIPER_VOICES["vi"],
        metavar="NAME",
        help="Tải giọng Piper để dùng offline (mặc định: tiếng Việt)",
    )
    parser.add_argument("--fast-tts-bin", help="Đường dẫn đến binary fast-tts")
    parser.add_argument(
        "--fast-tts-jobs",
        type=int,
        default=tts.DEFAULT_FAST_TTS_JOBS,
        help=(
            "Số request fast-tts song song, 1–32; "
            f"mặc định: {tts.DEFAULT_FAST_TTS_JOBS}"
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


def _validate(args: argparse.Namespace) -> None:
    """Reject invalid option combinations and normalize paths and limits."""
    if args.fast_tts_bin:
        binary_path = Path(args.fast_tts_bin).expanduser()
        if binary_path.is_file():
            args.fast_tts_bin = str(binary_path.resolve())
    if not 0.5 <= args.speed <= 2.0:
        raise SonifyError("Tốc độ phát phải từ 0.5 đến 2.0.")
    args.fast_tts_jobs = tts.fast_tts_jobs(args.fast_tts_jobs)
    if args.voice and args.tts_engine != "piper":
        raise SonifyError("--voice chỉ dùng với engine piper.")
    if args.no_play and (
        args.speak_text is not None or args.toggle or args.install_hotkey
    ):
        raise SonifyError(
            "--no-play không dùng với --speak-text, --toggle hoặc --install-hotkey."
        )


def _daemon_request(
    args: argparse.Namespace, *, debug: bool, record_selections: bool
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
        "voice": args.voice,
        "tts_engine": args.tts_engine,
        "speed": str(args.speed),
        "text": args.text,
        "selection_backend": args.selection_backend,
        "fast_tts_bin": args.fast_tts_bin,
        "fast_tts_jobs": str(args.fast_tts_jobs),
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
        print(doctor(args.fast_tts_bin))
        return
    LOGGER.info("cli started engine=%s debug=%s", args.tts_engine, debug)
    if debug:
        print(
            f"Sonify log: {configured_log or 'stderr (không ghi được file log)'}",
            file=sys.stderr,
        )
    _validate(args)
    if args.install_hotkey:
        install_hotkey(
            args.binding,
            args.to,
            args.source,
            args.tts_engine,
            args.voice,
            args.speed,
            args.selection_backend,
            args.fast_tts_bin,
            debug=debug,
            record_selections=record_selections,
            fast_tts_jobs=args.fast_tts_jobs,
        )
        return
    if args.download_voice is not None:
        voices.download_voice(args.download_voice)
        print(f"Đã tải giọng {args.download_voice} vào {voice_dir()}")
        return
    if args.stop_daemon or args.status or args.toggle:
        from .platform.background import send

        request = _daemon_request(
            args, debug=debug, record_selections=record_selections
        )
        print(send(request))
        return
    usage.configure(record_selections)
    _run_foreground(args)


def _run_foreground(args: argparse.Namespace) -> None:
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
            message = str(result.error)
            LOGGER.error("cli translation failed code=%s", result.error.code)
            print(message, file=sys.stderr)
            raise SystemExit(1)
        translated = result.value
        print(translated, flush=True)
    if not args.no_play:
        with tempfile.TemporaryDirectory(prefix="sonify-") as temp_dir:
            audio.speak(
                translated,
                args.to,
                Path(temp_dir),
                args.tts_engine,
                args.voice,
                args.speed,
                args.fast_tts_bin,
                fast_tts_jobs=args.fast_tts_jobs,
            )


def main() -> None:
    args = build_parser().parse_args()
    try:
        _run(args)
    except KeyboardInterrupt:
        LOGGER.info("cli interrupted")
        raise SystemExit(130) from None
    except Exception as exc:
        log_failure("cli", exc)
        message = str(exc) if isinstance(exc, SonifyError) else f"Lỗi: {exc}"
        print(message, file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        usage.shutdown()
