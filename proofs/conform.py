"""Compare the Lean models with the real Python code on random inputs.

Run from the repository root: ``uv run python proofs/conform.py``.
Needs ``lake build`` in ``proofs/`` first. No network, audio or desktop.
"""

import logging
import queue
import random
import subprocess
import threading
from pathlib import Path
from unittest.mock import Mock, patch

from sonify.core import orchestration, processes
from sonify.core.errors import SonifyError
from sonify.core.result import Err, Ok
from sonify.core.translator import _Chunk, _split_chunks, _with_separator

BINARY = Path(__file__).parent / ".lake/build/bin/conform"
CHUNK_CASES = 50_000
EVENT_CASES = 3_000
REQUEST = {"target": "vi", "source": "en", "tts_engine": "fast-tts"}
TOKENS = [
    *("a", "bb", "word", "é", "漢字", ".", "?", "!", "。", "Mr.", "e.g.", "TP."),
    *("！", "？", "｡", "，", "、", "；", "「", "」", "”", "）", ")", '"', "'", "5"),
    *(" ", " ", " ", "\n", "\n\n", "\r\n \t\r\n", "\t", " ", "　"),
]


def lean(lines: list[str]) -> list[str]:
    result = subprocess.run(
        [BINARY],
        input="".join(f"{line}\n" for line in lines),
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.splitlines()


def codes(value: str) -> str:
    return " ".join(str(ord(char)) for char in value)


def to_ascii(value: str) -> str:
    """The stand-in translator used by ``Conform.lean``."""
    return value.translate(str.maketrans("。！？｡，、；､", "....,,,,"))


def rejoin(chunks: list[_Chunk]) -> str:
    return "".join(
        _with_separator(to_ascii(chunk.text), chunk, last=index == len(chunks) - 1)
        for index, chunk in enumerate(chunks)
    )


def python_chunks(value: str, limit: int) -> str:
    result = _split_chunks(value, limit)
    if isinstance(result, Err):
        return "ERR"
    chunks = result.value
    return (
        "OK"
        + "".join(f";{codes(c.text)}|{codes(c.separator)}" for c in chunks)
        + f"={codes(rejoin(chunks))}"
    )


def check_chunks(random_: random.Random) -> None:
    cases = [
        (
            "".join(random_.choices(TOKENS, k=random_.randint(0, 40))),
            random_.randint(1, 60),
        )
        for _ in range(CHUNK_CASES)
    ]
    answers = lean([f"C {limit} {codes(value)}" for value, limit in cases])
    for (value, limit), answer in zip(cases, answers, strict=True):
        expected = python_chunks(value, limit)
        assert answer == expected, (value, limit, expected, answer)


class Gate:
    """Hold one worker at each blocking call so events can be ordered."""

    def __init__(self) -> None:
        self.arrived: queue.Queue[str] = queue.Queue()
        self.release: queue.Queue[bool] = queue.Queue()

    def wait(self, phase: str) -> None:
        self.arrived.put(phase)
        if self.release.get(timeout=10):
            raise SonifyError("injected failure")


class Harness:
    def __init__(self) -> None:
        self.gates: dict[str, Gate] = {}
        # Model job number -> (thread, gate, phase it is blocked in).
        self.jobs: dict[int, tuple[threading.Thread, Gate, str]] = {}
        self.names: dict[str, int] = {}
        self.spawned = 0
        self.machine = orchestration.Orchestrator(
            self.extract,
            self.synthesize,
            self.start_playback,
        )

    def start_playback(self, *_args: object) -> Mock:
        player = Mock()
        player.poll.return_value = None
        return player

    def gate(self) -> Gate:
        return self.gates.setdefault(threading.current_thread().name, Gate())

    def extract(self, _backend: str) -> str:
        self.gate().wait("extract")
        return "Hello"

    def translate(self, *_args: object, **_kwargs: object) -> Ok[str]:
        self.gate().wait("translate")
        return Ok("Xin chào")

    def synthesize(self, *_args: object, **_kwargs: object) -> Path:
        self.gate().wait("synth")
        return Path("audio.mp3")

    def play(self, *_args: object, **_kwargs: object) -> None:
        self.gate().wait("play")

    def await_gate(self, number: int, thread: threading.Thread) -> None:
        """Wait until the worker blocks again or exits."""
        for _ in range(1000):
            gate = self.gates.get(thread.name)
            if gate is not None:
                try:
                    phase = gate.arrived.get(timeout=0.005)
                except queue.Empty:
                    pass
                else:
                    self.jobs[number] = (thread, gate, phase)
                    return
            thread.join(0.001)
            if not thread.is_alive():
                self.jobs.pop(number, None)
                return
        raise AssertionError("worker neither blocked nor exited")

    def current_number(self) -> int | None:
        job = self.machine.current
        return None if job is None else self.names[f"job-{job.identifier}"]

    def toggle(self) -> None:
        before = set(self.machine.workers)
        try:
            self.machine.toggle(REQUEST)
        except SonifyError:
            return
        for thread in self.machine.workers - before:
            self.names[thread.name] = self.spawned
            self.await_gate(self.spawned, thread)
            self.spawned += 1

    def apply(self, event: str) -> None:
        name, _, argument = event.partition(":")
        if name == "toggle":
            self.toggle()
        elif name == "fail":
            with patch.object(threading.Thread, "start", side_effect=RuntimeError):
                try:
                    self.toggle()
                except (RuntimeError, SonifyError):
                    pass
        elif name == "stop":
            self.machine.stop()
        elif name == "shutdown":
            # Workers are blocked on purpose, so do not wait for them here.
            with patch.object(threading.Thread, "join"):
                self.machine.shutdown()
        else:
            number = int(argument)
            if number not in self.jobs:
                return
            thread, gate, phase = self.jobs[number]
            if name == "advance":
                if number != self.current_number() or phase == "play":
                    return
                gate.release.put(False)
            else:
                # Half of the exits take the error path, half the normal one.
                cancelled = number != self.current_number()
                gate.release.put(not (cancelled or phase == "play") or number % 2 == 0)
                if name == "finish":
                    thread.join(5)
                    assert not thread.is_alive(), "worker did not exit"
            self.await_gate(number, thread)

    def show(self) -> str:
        machine = self.machine
        cancelled = {self.names[f"job-{job.identifier}"] for job in machine.cancelling}
        workers = ";".join(
            f"{number},{phase},{int(number in cancelled)}"
            for number, (_, _, phase) in sorted(self.jobs.items())
        )
        assert len(machine.workers) == len(self.jobs)
        current = self.current_number()
        shown = "-" if current is None else current
        return f"{machine.state.name.lower()} {shown} [{workers}]"

    def close(self) -> None:
        for thread, gate, _ in self.jobs.values():
            self.machine.stop()
            gate.release.put(False)
            thread.join(5)


def run_events(random_: random.Random) -> tuple[list[str], str]:
    harness = Harness()
    events: list[str] = []
    states: list[str] = []
    shutdown_weight = random_.choice([0, 1])
    with (
        patch.object(orchestration.translator, "translate", harness.translate),
        patch.object(processes, "wait_playback", harness.play),
    ):
        try:
            for _ in range(random_.randint(1, 30)):
                name = random_.choices(
                    ["toggle", "fail", "stop", "shutdown", "advance", "finish"],
                    [30, 5, 8, shutdown_weight, 40, 20],
                )[0]
                if name in {"advance", "finish"}:
                    current = harness.current_number()
                    choices = [*harness.jobs, harness.spawned]
                    if current is not None and random_.random() < 0.6:
                        choices = [current]
                    name = f"{name}:{random_.choice(choices)}"
                events.append(name)
                harness.apply(name)
                states.append(harness.show())
        finally:
            harness.close()
    return events, " / ".join(states)


def check_events(random_: random.Random) -> None:
    cases = [run_events(random_) for _ in range(EVENT_CASES)]
    answers = lean([f"O {' '.join(events)}" for events, _ in cases])
    for (events, expected), answer in zip(cases, answers, strict=True):
        assert answer == expected, (events, expected, answer)


def main() -> None:
    logging.getLogger("sonify").disabled = True
    check_chunks(random.Random(0))
    print(f"chunking: {CHUNK_CASES} cases match")
    check_events(random.Random(0))
    print(f"orchestration: {EVENT_CASES} event sequences match")


if __name__ == "__main__":
    main()
