"""Measure selection enqueue overhead offline, excluding extraction and network."""

import argparse
import json
import platform
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from statistics import median, quantiles

from sonify.platform.usage import SelectionRecorder


def measure(text: str, enabled: bool, rounds: int, events: int) -> dict[str, object]:
    durations: list[float] = []
    dropped = failed = written = 0
    with tempfile.TemporaryDirectory(prefix="sonify-recording-benchmark-") as temporary:
        for number in range(rounds):
            recorder = SelectionRecorder(Path(temporary) / str(number))
            recorder.set_enabled(enabled)
            try:
                for _ in range(events):
                    started = time.perf_counter_ns()
                    recorder.record(text, "xclip")
                    durations.append((time.perf_counter_ns() - started) / 1000)
            finally:
                if not recorder.close(timeout=5):
                    raise RuntimeError("Archive did not drain before timeout")
            stats = recorder.stats()
            dropped += stats.dropped
            failed += stats.failed
            written += stats.written
    return {
        "enabled": enabled,
        "characters": len(text),
        "events": len(durations),
        "median_us": round(median(durations), 3),
        "p95_us": round(quantiles(durations, n=100)[94], 3),
        "written": written,
        "dropped": dropped,
        "failed": failed,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--events", type=int, default=32)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.rounds < 1 or not 2 <= args.events <= 32:
        parser.error("rounds must be positive and events must be between 2 and 32")
    rows = []
    for text in ("Xin chào.", "Xin chào. " * 400, "Xin chào. " * 6400):
        for enabled in (False, True):
            row = measure(text, enabled, args.rounds, args.events)
            rows.append(row)
            print(json.dumps(row), flush=True)
    report = {
        "timestamp": datetime.now(UTC).isoformat(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "method": "Offline producer latency; writer drains between bursts",
        "excluded": [
            "selection extraction",
            "translation",
            "TTS",
            "startup",
            "shutdown",
        ],
        "measurements": rows,
    }
    if args.output is not None:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
