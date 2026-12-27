"""Compare fast-tts concurrency and the legacy engine on identical speech text."""

import argparse
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from statistics import median
from typing import TypedDict

from sonify.core import tts
from sonify.diagnostics import configure_logging


class Measurement(TypedDict):
    sample: str
    variant: str
    round: int
    seconds: float
    audio_bytes: int
    error: str | None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fast-tts-bin", default="../fast_tts/target/release/fast-tts")
    parser.add_argument(
        "--legacy-bin", default="/data/IMPORTANT/My-utilities/myLib/new_lang_tool"
    )
    parser.add_argument("--jobs", type=int, nargs="+", default=[4, 8, 16])
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("docs/benchmarks/benchmark-results-concurrency.json"),
    )
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    jobs = list(dict.fromkeys(tts.fast_tts_jobs(job) for job in args.jobs))
    os.environ["SONIFY_FAST_TTS_BIN"] = args.fast_tts_bin
    configure_logging(args.debug)
    sentence = "Ứng dụng dịch đoạn văn bản sang tiếng Việt trước khi đọc."
    samples = {
        "short": "Xin chào thế giới. Đây là một thử nghiệm.",
        "paragraphs": "\n\n".join([sentence] * 20),
        "article": " ".join([sentence] * 80),
    }
    variants = ["legacy", *[f"fast-tts-{job}" for job in jobs]]
    measurements: list[Measurement] = []
    with tempfile.TemporaryDirectory(prefix="sonify-jobs-") as temp_dir:
        for sample, text in samples.items():
            for number in range(1, args.rounds + 1):
                offset = (number - 1) % len(variants)
                for variant in variants[offset:] + variants[:offset]:
                    start = time.perf_counter()
                    error = None
                    size = 0
                    try:
                        if variant == "legacy":
                            output = subprocess.run(
                                [
                                    args.legacy_bin,
                                    "tts",
                                    "en",
                                    "vi",
                                    text.replace("\n", " "),
                                ],
                                capture_output=True,
                                check=True,
                                timeout=180,
                            ).stdout
                            if not output:
                                raise RuntimeError("Empty legacy audio")
                            size = len(output)
                        else:
                            _, count = variant.rsplit("-", 1)
                            os.environ["SONIFY_FAST_TTS_JOBS"] = count
                            path = tts.synthesize(
                                text, "vi", Path(temp_dir), tts.TtsOptions("fast-tts")
                            )
                            size = path.stat().st_size
                    except Exception as exc:
                        error = type(exc).__name__
                    row: Measurement = {
                        "sample": sample,
                        "variant": variant,
                        "round": number,
                        "seconds": round(time.perf_counter() - start, 6),
                        "audio_bytes": size,
                        "error": error,
                    }
                    measurements.append(row)
                    print(json.dumps(row), flush=True)
    summaries = []
    for sample in samples:
        for variant in variants:
            rows = [
                r
                for r in measurements
                if r["sample"] == sample and r["variant"] == variant
            ]
            values = [r["seconds"] for r in rows if r["error"] is None]
            summary = {
                "sample": sample,
                "variant": variant,
                "successful_rounds": len(values),
                "failed_rounds": len(rows) - len(values),
                "median_seconds": median(values) if values else None,
                "min_seconds": min(values) if values else None,
                "max_seconds": max(values) if values else None,
            }
            summaries.append(summary)
            print(json.dumps(summary), flush=True)
    report = {
        "rounds": args.rounds,
        "jobs": jobs,
        "logging": "debug" if args.debug else "disabled",
        "method": "Rotating engine order, same Vietnamese text; no separate warmup",
        "excluded": ["translation", "selection", "CLI startup", "IPC", "playback"],
        "samples": {
            key: {"text": text, "characters": len(text)}
            for key, text in samples.items()
        },
        "summary": summaries,
        "measurements": measurements,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
