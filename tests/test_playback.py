"""Playback that starts before the audio file is complete."""

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from sonify.core.errors import SonifyError
from sonify.core.processes import play_speech, stop_process
from sonify.platform import audio

# Records what the player receives, like a player reading standard input.
PLAYER = """#!/bin/sh
for last; do :; done
if [ "$last" = - ]; then exec cat > "$PLAYED"; fi
exec cat "$last" > "$PLAYED"
"""


class GrowingFileTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.directory = Path(temp_dir.name)
        self.audio = self.directory / "sound.wav"
        self.played = self.directory / "played"
        self.played.touch()
        player = self.directory / "mpv"
        player.write_text(PLAYER)
        player.chmod(0o755)
        environment = {
            "PATH": f"{self.directory}:{os.environ['PATH']}",
            "PLAYED": str(self.played),
        }
        patcher = patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def feeders(self):
        return [t for t in threading.enumerate() if t.name == "feed-player"]

    def await_feeders(self):
        for thread in self.feeders():
            thread.join(2)
        self.assertEqual(self.feeders(), [])

    def test_player_receives_audio_written_after_it_started(self):
        def synthesize(on_start):
            with self.audio.open("wb") as output:
                output.write(b"first ")
                output.flush()
                on_start(self.audio)
                deadline = time.monotonic() + 5
                while self.played.read_bytes() != b"first ":
                    self.assertLess(time.monotonic(), deadline, "nothing played early")
                    time.sleep(0.01)
                output.write(b"x" * 300_000)
            return self.audio

        play_speech(synthesize, lambda path, done: audio.start_playback(path, 1, done))
        self.assertEqual(self.played.read_bytes(), b"first " + b"x" * 300_000)
        self.await_feeders()

    def test_complete_file_is_played_directly(self):
        self.audio.write_bytes(b"all")
        play_speech(
            lambda _on_start: self.audio,
            lambda path, done: audio.start_playback(path, 1, done),
        )
        self.assertEqual(self.played.read_bytes(), b"all")
        self.assertEqual(self.feeders(), [])

    def test_failed_synthesis_stops_early_playback(self):
        players = []

        def synthesize(on_start):
            self.audio.write_bytes(b"first")
            on_start(self.audio)
            raise SonifyError("engine failed")

        def start(path, done):
            players.append(audio.start_playback(path, 1, done))
            return players[-1]

        with self.assertRaisesRegex(SonifyError, "engine failed"):
            play_speech(synthesize, start)
        self.assertEqual(len(players), 1)
        self.assertIsNotNone(players[0].returncode)
        self.await_feeders()

    def test_feeder_ends_when_the_player_stops_reading(self):
        self.audio.write_bytes(b"x" * 1_000_000)
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdin=subprocess.PIPE,
        )
        self.addCleanup(stop_process, child)
        with patch("sonify.platform.audio.subprocess.Popen", return_value=child):
            # Never completed: only the player's exit can end the feeder.
            audio.start_playback(self.audio, 1, threading.Event())
        self.assertEqual(len(self.feeders()), 1)
        stop_process(child)
        self.await_feeders()


if __name__ == "__main__":
    unittest.main()
