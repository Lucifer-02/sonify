"""Compare translation and TTS latency with the previous desktop utility.

Run with the project's Python environment. This benchmark makes network requests,
never plays audio, and excludes selection extraction and CLI startup.
"""

import argparse
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from statistics import median

from sonify.core import translator, tts
from sonify.core.result import Err
from sonify.diagnostics import configure_logging


def load_legacy_translation(root: Path):
    spec = importlib.util.spec_from_file_location(
        "legacy_translate", root / "myLib" / "translate.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load legacy translation module")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--legacy-root", type=Path, default=Path("/data/IMPORTANT/My-utilities")
    )
    parser.add_argument("--fast-tts-bin", default="../fast_tts/target/release/fast-tts")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--fast-tts-jobs", type=int, default=tts.DEFAULT_FAST_TTS_JOBS)
    parser.add_argument(
        "--debug", action="store_true", help="Benchmark with detailed Sonify logging"
    )
    parser.add_argument(
        "--output", type=Path, default=Path("docs/benchmarks/benchmark-results.json")
    )
    parser.add_argument(
        "--include-preserved-fast-tts",
        "--include-unbatched-fast-tts",
        dest="include_preserved_fast_tts",
        action="store_true",
        help="Also measure fast-tts with --preserve-paragraphs",
    )
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be at least 1")
    configured_log = configure_logging(args.debug)
    jobs = tts.fast_tts_jobs(args.fast_tts_jobs)
    legacy = load_legacy_translation(args.legacy_root)
    binary = args.legacy_root / "myLib" / "new_lang_tool"
    fast_binary = str(Path(args.fast_tts_bin).resolve())
    os.environ["SONIFY_FAST_TTS_BIN"] = fast_binary
    os.environ["SONIFY_FAST_TTS_JOBS"] = str(jobs)
    sentence = (
        "Reading selected text should be quick and convenient. "
        "The application translates the text into Vietnamese before speaking it. "
        "We measure translation and speech synthesis separately."
    )
    samples = {
        "short": "Hello world. This is a test.",
        "long": " ".join([sentence] * 6),
        "paragraphs": "\n\n".join(
            ["The application translates the text before speaking it."] * 20
        ),
    }
    rows = []
    comparisons = []

    def record(sample, stage, engine, round_number, operation):
        start = time.perf_counter()
        try:
            output = operation()
            error = None
        except Exception as exc:
            output = None
            # Do not record exception messages containing request URLs or keys.
            error = type(exc).__name__
        elapsed = time.perf_counter() - start
        row = {
            "sample": sample,
            "stage": stage,
            "engine": engine,
            "round": round_number,
            "seconds": round(elapsed, 6),
            "output_length": len(output) if output is not None else 0,
            "error": error,
        }
        rows.append(row)
        print(json.dumps(row), flush=True)
        return output

    def translate_old(text):
        # The old script replaces CR/LF before calling its google_new provider.
        with contextlib.redirect_stdout(io.StringIO()):
            result = legacy.trans(
                "auto",
                "vi",
                text.replace("\r", " ").replace("\n", " "),
                translator="google_new",
            )
        if (
            not isinstance(result, str)
            or not result.strip()
            or result.startswith(
                ("HTTP Error:", "Error", "Timeout Error:", "Warning:", "An unexpected")
            )
        ):
            raise RuntimeError("Legacy translation failed")
        return result

    def translate_new(text):
        translator.clear_translation_cache()
        result = translator.translate(text, "vi", "auto")
        if isinstance(result, Err):
            raise RuntimeError("Sonify translation failed")
        return result.value

    with tempfile.TemporaryDirectory(prefix="sonify-benchmark-") as temp_dir:
        directory = Path(temp_dir)
        for sample, text in samples.items():
            speech_text = None
            for round_number in range(1, args.rounds + 1):
                order = ["legacy", "sonify"]
                if round_number % 2 == 0:
                    order.reverse()
                translated = {}
                for engine in order:
                    translated[engine] = record(
                        sample,
                        "translation",
                        engine,
                        round_number,
                        lambda engine=engine, text=text: (
                            translate_old(text)
                            if engine == "legacy"
                            else translate_new(text)
                        ),
                    )
                comparisons.append(
                    {
                        "sample": sample,
                        "round": round_number,
                        "translations_equal": (
                            translated["legacy"] == translated["sonify"]
                            if all(v is not None for v in translated.values())
                            else None
                        ),
                    }
                )
                if speech_text is None:
                    speech_text = translated["sonify"] or translated["legacy"]
            if speech_text is None:
                continue
            # Both engines speak exactly the same translated content. The legacy
            # path flattens CR/LF as in speak_translated_faster.py.
            for round_number in range(1, args.rounds + 1):
                order = ["legacy", "sonify"]
                if args.include_preserved_fast_tts:
                    order.append("fast-tts-preserve-paragraphs")
                if round_number % 2 == 0:
                    order.reverse()
                for engine in order:

                    def synthesize(engine=engine, speech_text=speech_text):
                        if engine == "legacy":
                            return subprocess.run(
                                [
                                    str(binary),
                                    "tts",
                                    "en",
                                    "vi",
                                    speech_text.replace("\r", " ").replace("\n", " "),
                                ],
                                capture_output=True,
                                check=True,
                                timeout=180,
                            ).stdout
                        if engine == "fast-tts-preserve-paragraphs":
                            source = directory / "unbatched.txt"
                            source.write_text(speech_text, encoding="utf-8")
                            return subprocess.run(
                                [
                                    fast_binary,
                                    "--lang",
                                    "vi",
                                    "--preserve-paragraphs",
                                    "--jobs",
                                    str(jobs),
                                    "--input",
                                    str(source),
                                ],
                                capture_output=True,
                                check=True,
                                timeout=180,
                            ).stdout
                        audio = tts.synthesize(
                            speech_text,
                            "vi",
                            directory,
                            tts.TtsOptions("fast-tts"),
                        )
                        return audio.read_bytes()

                    record(sample, "tts", engine, round_number, synthesize)

    summaries = []
    for sample in samples:
        for stage in ("translation", "tts"):
            engines = sorted(
                {
                    row["engine"]
                    for row in rows
                    if row["sample"] == sample and row["stage"] == stage
                }
            )
            for engine in engines:
                subset = [
                    r
                    for r in rows
                    if (r["sample"], r["stage"], r["engine"]) == (sample, stage, engine)
                ]
                values = [r["seconds"] for r in subset if r["error"] is None]
                summaries.append(
                    {
                        "sample": sample,
                        "stage": stage,
                        "engine": engine,
                        "successful_rounds": len(values),
                        "failed_rounds": len(subset) - len(values),
                        "median_seconds": round(median(values), 6) if values else None,
                        "min_seconds": min(values) if values else None,
                        "max_seconds": max(values) if values else None,
                    }
                )
    report = {
        "rounds": args.rounds,
        "sonify_logging": "debug" if args.debug else "disabled",
        "fast_tts_jobs": jobs,
        "sonify_log_file": str(configured_log) if configured_log else None,
        "translation_cache": "cleared before every Sonify translation",
        "order": "alternated each round; no separate warmup",
        "excluded": ["selection", "CLI startup", "playback"],
        "samples": {
            key: {"characters": len(value), "text": value}
            for key, value in samples.items()
        },
        "summary": summaries,
        "comparisons": comparisons,
        "measurements": rows,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("\nSummary:", flush=True)
    for summary in summaries:
        print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
