"""post_record_command: fired once per saved recording, never blocking,
never fatal. Runs real (tiny) subprocesses; no display or ffmpeg needed."""

import logging
import sys
import tempfile
import time
from pathlib import Path

from meeting_recorder.config import Config, load_defaults
from meeting_recorder.hooks import build_command, run_post_record_command

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_controller import _controller, _with_fake_tray  # noqa: E402

# Writes its argv (one per line) to the file named by its first argument.
_DUMP = ("import sys, pathlib; "
         "pathlib.Path(sys.argv[1]).write_text('\\n'.join(sys.argv[2:]))")


def _wait_for(path: Path, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and path.stat().st_size:
            return path.read_text()
        time.sleep(0.05)
    raise AssertionError(f"hook never wrote {path}")


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def text(self, level=logging.WARNING):
        return "\n".join(r.getMessage() for r in self.records
                         if r.levelno >= level)


def _capture_log():
    log = logging.getLogger("meeting_recorder")
    cap = _Capture()
    log.addHandler(cap)
    log.setLevel(logging.DEBUG)
    return log, cap


def _stop_and_finalize(c):
    """Stop, then deliver the finalize result the GLib poller would deliver
    (with no GLib the stop itself finalizes and this is a no-op)."""
    c.stop_manual()
    c._poll_finalize()


def test_build_command_replaces_every_path_placeholder():
    p = Path("/tmp/rec/Zoom_2026-12-13_10-00-00.mkv")
    argv = build_command(["tool", "{path}", "--in={path}", "plain"], p)
    assert argv == ["tool", str(p), f"--in={p}", "plain"]


def test_build_command_uses_the_absolute_path():
    argv = build_command(["tool", "{path}"], Path("relative/x.mkv"))
    assert Path(argv[1]).is_absolute() and argv[1].endswith("relative/x.mkv")


def test_config_defaults_to_no_command():
    assert Config.from_dict(load_defaults()).post_record_command == []


def test_config_rejects_a_shell_string():
    data = load_defaults()
    data["post_record_command"] = "mr-postprocess {path}"
    assert Config.from_dict(data).post_record_command == []
    data["post_record_command"] = ["mr-postprocess", "{path}"]
    assert Config.from_dict(data).post_record_command == ["mr-postprocess", "{path}"]


def test_saved_recording_fires_the_command_with_its_path():
    def run():
        out = Path(tempfile.mkdtemp(prefix="mr-hook-")) / "argv.txt"
        c = _controller()
        c.cfg.post_record_command = [sys.executable, "-c", _DUMP, str(out),
                                     "{path}", "--file={path}"]
        finished = []
        c.on_finished = finished.append
        c.start_manual()
        saved = c.recorder.path
        _stop_and_finalize(c)
        assert finished == [saved]
        assert _wait_for(out).splitlines() == [str(saved.resolve()),
                                               f"--file={saved.resolve()}"]
    _with_fake_tray(run)


def test_command_fires_once_even_if_finalize_is_reported_twice():
    def run():
        out = Path(tempfile.mkdtemp(prefix="mr-hook-")) / "count.txt"
        c = _controller()
        c.cfg.post_record_command = [
            sys.executable, "-c",
            "import sys; open(sys.argv[1], 'a').write('x')", str(out)]
        c.start_manual()
        _stop_and_finalize(c)
        c._notify_finalized(c.recorder.path)  # shutdown() racing the poller
        _wait_for(out)
        time.sleep(0.3)
        assert out.read_text() == "x"
    _with_fake_tray(run)


def test_discarded_recording_does_not_fire_the_command():
    def run():
        out = Path(tempfile.mkdtemp(prefix="mr-hook-")) / "argv.txt"
        c = _controller()
        c.cfg.post_record_command = [sys.executable, "-c", _DUMP, str(out), "{path}"]
        c.start_manual()
        c._on_widget_discard()
        time.sleep(0.5)
        assert not out.exists()
    _with_fake_tray(run)


def test_command_does_not_block_the_app():
    def run():
        c = _controller()
        c.cfg.post_record_command = [sys.executable, "-c",
                                     "import time; time.sleep(5)", "{path}"]
        c.start_manual()
        t0 = time.monotonic()
        _stop_and_finalize(c)
        assert time.monotonic() - t0 < 1.0, "the hook blocked the controller"
    _with_fake_tray(run)


def test_missing_command_only_logs_and_recording_still_completes():
    def run():
        log, cap = _capture_log()
        try:
            c = _controller()
            c.cfg.post_record_command = ["/nonexistent/mr-postprocess", "{path}"]
            finished = []
            c.on_finished = finished.append
            c.start_manual()
            _stop_and_finalize(c)
            assert finished == [c.recorder.path]
            assert ("info", "Recording saved") in c.notifier.calls
            assert "could not start" in cap.text()
        finally:
            log.removeHandler(cap)
    _with_fake_tray(run)


def test_failing_command_exit_status_is_logged():
    log, cap = _capture_log()
    try:
        proc = run_post_record_command(
            [sys.executable, "-c", "import sys; sys.exit(3)", "{path}"],
            Path("/tmp/x.mkv"))
        proc.wait(timeout=5)
        deadline = time.monotonic() + 5
        while "status 3" not in cap.text() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert "exited with status 3" in cap.text()
    finally:
        log.removeHandler(cap)


def test_no_command_configured_starts_nothing():
    assert run_post_record_command([], Path("/tmp/x.mkv")) is None
    assert run_post_record_command(["true"], None) is None
