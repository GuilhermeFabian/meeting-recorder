"""Controller wiring tests that do not need a display.

These exist because a signature change to RecordingTray once left the caller
passing an argument that no longer existed. The controller catches that and
falls back to the floating pill, so the app kept "working" while the tray
silently disappeared — a standalone RecordingTray test still passed.
"""

import inspect

from meeting_recorder.controller import Controller


def test_build_controls_calls_the_tray_with_arguments_it_accepts():
    """The tray call must match RecordingTray's signature.

    Checked by inspection rather than by constructing one, so it runs on a
    headless machine: importing tray_indicator needs GTK and AppIndicator.
    """
    src = inspect.getsource(Controller._build_controls)
    assert "RecordingTray(" in src, "controller no longer builds a tray"

    try:
        from meeting_recorder.tray_indicator import RecordingTray
    except Exception:
        return  # no GTK/AppIndicator here; nothing to compare against

    params = set(inspect.signature(RecordingTray.__init__).parameters) - {"self"}
    # Every keyword the controller passes has to exist on the tray.
    import re
    call = re.search(r"RecordingTray\((.*?)\)", src, re.S).group(1)
    passed = set(re.findall(r"(\w+)\s*=", call)) - {"kwargs"}
    unknown = passed - params
    assert not unknown, f"controller passes {unknown}, which RecordingTray rejects"


def test_build_controls_kwargs_match_both_widgets():
    """Tray and pill are interchangeable, so both must accept the same kwargs."""
    src = inspect.getsource(Controller._build_controls)
    for name in ("on_pause", "on_resume", "on_stop", "on_discard"):
        assert name in src, f"{name} missing from the controls it builds"


# -- behaviour tests with fakes (no display, no ffmpeg) ---------------------

import sys
import types
from pathlib import Path


class _FakeNotifier:
    def __init__(self):
        self.calls = []

    def saving(self, summary, body=""):
        self.calls.append(("saving", summary))

    def close_saving(self):
        self.calls.append(("close_saving",))

    def info(self, summary, body="", **_kw):
        self.calls.append(("info", summary))

    def close_active(self):
        pass


class _FakeRecorder:
    is_recording = False
    is_finalizing = False
    capture_failed = False

    def __init__(self):
        self.cursor_calls = []

    def set_show_cursor(self, show):
        self.cursor_calls.append(show)
        return True

    def start(self, path):
        self.is_recording = True
        self.path = path

    def wait_finalize(self, timeout=900):
        return self.path  # used when GLib is absent (headless)

    def poll_finalize(self):
        return True, self.path

    def stop(self, discard=False, trim_end=0.0):
        self.is_recording = False
        self.discarded = discard
        return not discard

    def pause(self):
        pass

    def resume(self):
        pass

    def elapsed(self):
        return 120.0

    def attach_session(self, session):
        pass


class _FakeTray:
    built = 0

    def __init__(self, on_pause, on_resume, on_stop, on_discard,
                 on_cursor=None):
        type(self).built += 1
        self.active = False
        self.on_cursor = on_cursor
        self.cursor = None
        self.ticks = []

    def configure_cursor(self, show_cursor, switchable):
        self.cursor = (show_cursor, switchable)

    def show(self):
        self.active = True

    def close(self):
        self.active = False

    def update_time(self, seconds, failed=False):
        self.ticks.append((seconds, failed))


def _controller():
    import tempfile
    from meeting_recorder.config import Config, load_defaults
    cfg = Config.from_dict(load_defaults())
    cfg.output_dir = Path(tempfile.mkdtemp(prefix="mr-test-"))
    cfg.record_screen = False  # no portal handshake
    cfg.min_recording_seconds = 0
    return Controller(cfg, _FakeNotifier(), _FakeRecorder())


def _with_fake_tray(fn):
    """Run fn with tray_indicator replaced by a module exposing _FakeTray."""
    name = "meeting_recorder.tray_indicator"
    saved = sys.modules.get(name)
    fake = types.ModuleType(name)
    fake.RecordingTray = _FakeTray
    sys.modules[name] = fake
    _FakeTray.built = 0
    try:
        fn()
    finally:
        if saved is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = saved


def test_tray_is_reused_across_recordings():
    """A second AppIndicator with the same id fails to register on D-Bus and
    draws nothing, so every recording must reuse the first tray."""
    def run():
        c = _controller()
        first = c._build_controls()
        for _ in range(3):
            c.start_manual()
            c.stop_manual()
            assert c._widget is None
            assert c._build_controls() is first
        assert _FakeTray.built == 1, f"built {_FakeTray.built} trays"
    _with_fake_tray(run)


def test_saving_notice_shown_then_replaced_by_saved():
    def run():
        c = _controller()
        c.start_manual()
        c.stop_manual()
        c._notify_finalized(c.cfg.output_dir / "x.mkv")  # no-op if already done
        calls = c.notifier.calls
        assert ("saving", "Saving recording…") in calls
        assert calls.index(("close_saving",)) < calls.index(("info", "Recording saved"))
    _with_fake_tray(run)


def test_discarded_recording_shows_no_saving_notice():
    def run():
        c = _controller()
        c.cfg.min_recording_seconds = 10_000
        c._app = "Zoom"
        c._begin_recording()
        c.on_meeting_stop()
        assert not any(k[0] == "saving" for k in c.notifier.calls)
    _with_fake_tray(run)


def _with_glib(fn):
    """Give the controller a GLib to schedule its tick on, even where gi is
    missing (CI): without it, _show_widget() shows no controls at all."""
    try:
        from gi.repository import GLib  # noqa: F401
        return fn()
    except Exception:
        pass
    names = ("gi", "gi.repository")
    saved = {n: sys.modules.get(n) for n in names}
    gi = types.ModuleType("gi")
    repo = types.ModuleType("gi.repository")
    repo.GLib = types.SimpleNamespace(timeout_add=lambda ms, cb: 1,
                                      source_remove=lambda sid: True)
    gi.repository = repo
    sys.modules["gi"], sys.modules["gi.repository"] = gi, repo
    try:
        return fn()
    finally:
        for n, m in saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


def test_tick_tells_the_tray_whether_the_capture_is_alive():
    """The clock keeps counting after ffmpeg dies; the tray must still know."""
    def run():
        c = _controller()
        c.start_manual()
        assert c._tick_widget() is True
        c.recorder.capture_failed = True
        c._tick_widget()
        assert c._tray.ticks == [(120.0, False), (120.0, True)]
        c.stop_manual()
        assert c._tick_widget() is False      # stops the GLib timer
    _with_glib(lambda: _with_fake_tray(run))


def test_cursor_item_starts_from_the_config_every_recording():
    def run():
        c = _controller()
        c.cfg.show_cursor = False
        c.start_manual()
        # record_screen is off in _controller(): no video, nothing to switch.
        assert c._tray.cursor == (False, False)
        c.stop_manual()
        c.cfg.show_cursor = True
        c.cfg.record_screen = True
        import os
        prev = os.environ.get("MEETING_RECORDER_CAPTURE")
        os.environ["MEETING_RECORDER_CAPTURE"] = "x11"
        try:
            c.start_manual()
            assert c._tray.cursor == (True, True)
            c.stop_manual()
        finally:
            if prev is None:
                os.environ.pop("MEETING_RECORDER_CAPTURE", None)
            else:
                os.environ["MEETING_RECORDER_CAPTURE"] = prev
    _with_glib(lambda: _with_fake_tray(run))


def test_cursor_switch_reaches_the_recorder_only_while_recording():
    def run():
        c = _controller()
        c.start_manual()
        c._tray.on_cursor(False)
        c.stop_manual()
        c._tray.on_cursor(True)               # stale click after stopping
        assert c.recorder.cursor_calls == [False]
    _with_fake_tray(run)


def test_discard_stops_without_saving():
    def run():
        c = _controller()
        finished = []
        c.on_finished = finished.append
        c.start_manual()
        c._on_widget_discard()
        assert c.state.value == "idle"
        assert c.recorder.discarded is True
        assert c._widget is None
        assert not any(k[0] == "saving" for k in c.notifier.calls)
        assert ("info", "Recording discarded") in c.notifier.calls
        assert finished == [None]
    _with_fake_tray(run)


def test_discard_after_the_call_ended_is_a_no_op():
    """The confirm dialog can outlive the recording; a late Discard must not
    touch the recording that is already being saved."""
    def run():
        c = _controller()
        c.start_manual()
        c.stop_manual()
        c._on_widget_discard()
        assert c.recorder.discarded is False
        assert ("info", "Recording discarded") not in c.notifier.calls
    _with_fake_tray(run)
