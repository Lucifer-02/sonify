import subprocess
import sys
import unittest


class CoreIndependenceTests(unittest.TestCase):
    def test_core_runs_without_desktop_modules_or_fcntl(self):
        script = r"""
import builtins
import importlib.util
import tempfile
from pathlib import Path
from unittest.mock import patch

original_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    globals_arg = args[0] if args else kwargs.get("globals")
    level = args[3] if len(args) > 3 else kwargs.get("level", 0)
    resolved = name
    if level and globals_arg:
        resolved = importlib.util.resolve_name(
            "." * level + name, globals_arg["__package__"]
        )
    if (resolved in {"fcntl", "sonify.diagnostics", "sonify.platform"}
            or resolved.startswith("sonify.platform.")):
        raise AssertionError(f"desktop dependency imported: {resolved}")
    fromlist = args[2] if len(args) > 2 else kwargs.get("fromlist", ())
    if resolved == "sonify" and fromlist and any(
        item in {"platform", "diagnostics"} for item in fromlist
    ):
        raise AssertionError("desktop dependency imported from sonify")
    return original_import(name, *args, **kwargs)
builtins.__import__ = guarded_import

from sonify.core import orchestration, translator, tts
from sonify.core.result import Ok

assert translator.translate("Hello", "en", "en") == Ok("Hello")
with tempfile.TemporaryDirectory() as directory:
    def synthesize(text, language, audio, options, cancelled, on_start):
        audio.write_text(text)
    backend = tts.Backend(synthesize, ".mp3")
    with patch.dict(tts.BACKENDS, {"gtts": backend}):
        output = tts.synthesize(
            "Hello", "en", Path(directory), tts.TtsOptions("gtts")
        )
        assert output.suffix == ".mp3"
        assert output.read_text() == "Hello"
assert orchestration.State.IDLE.name == "IDLE"
"""
        result = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class HotkeyStartupTests(unittest.TestCase):
    def test_toggle_client_does_not_load_translation_stack(self):
        # Every hotkey press starts a CLI process; heavy imports add latency.
        script = (
            "import sys, sonify.cli, sonify.platform.ipc, sonify.diagnostics\n"
            "heavy = {'requests', 'urllib3', 'importlib.metadata', "
            "'sonify.core.translator', 'sonify.core.orchestration'}\n"
            "print(sorted(heavy & set(sys.modules)))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(result.stdout.strip(), "[]")
