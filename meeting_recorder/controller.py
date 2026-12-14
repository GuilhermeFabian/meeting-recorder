"""Ties detector -> notifier -> recorder together as a small state machine.

States: IDLE -> PROMPTING -> RECORDING -> IDLE.
- Meeting detected  : prompt the user (or auto-record if configured).
- User clicks Record: start the recorder.
- Meeting ends      : stop + save, notify, return to IDLE.
An ignored session is remembered so we don't re-prompt for the same call.

Notifications are kept few, deliberately: the Record/Ignore prompt, a
"Saving…" notice while the file is finalized after the call, and the "saved"
result that replaces it (or a failure notice, which would otherwise lose a
recording silently). Discarding from the tray gets a short "discarded" notice
instead, so it is clear nothing was saved. Status *during* the call is the
top-bar indicator's job (icon + elapsed time) — anything more is noise. "Saved" carries an Open Folder
button: a button has to be clicked, so the file manager never appears
unbidden.
"""

from __future__ import annotations

import enum

from .config import Config
from .hooks import run_post_record_command
from .notifier import Notifier
from .recorder import Recorder
from .utils import LOG, build_output_path, open_folder


class State(enum.Enum):
    IDLE = "idle"
    PROMPTING = "prompting"
    RECORDING = "recording"


class Controller:
    def __init__(self, cfg: Config, notifier: Notifier, recorder: Recorder):
        self.cfg = cfg
        self.notifier = notifier
        self.recorder = recorder
        self.state = State.IDLE
        self._app: str | None = None
        self._ignored_session = False
        self._widget = None          # controls on screen now: tray or floating pill
        self._tray = None            # the one RecordingTray, reused across recordings
        self._timer_source = None    # GLib timeout id for the elapsed-time updates
        self._session = None         # Wayland ScreenCast session, while recording
        self._pending_path = None    # output path awaiting the portal handshake
        self._run_done = False       # end-of-recording reported for this run?
        self._manual = False         # started by `record`, not by the detector
        # Called with the saved Path (or None) once a recording is fully
        # finalized. `record` uses it to know when it can exit.
        self.on_finished = None

    # -- called by `record` (no detector involved) --------------------------
    def start_manual(self, app_name: str = "Manual") -> None:
        """Start recording right now, skipping detection and the prompt.

        Goes through the same path as a detected meeting so a manual recording
        gets the identical controls: tray icon (or pill), live timer, pause and
        resume, and — on Wayland — the ScreenCast handshake.
        """
        if self.state is not State.IDLE:
            LOG.warning("start_manual() ignored: already %s", self.state.value)
            return
        self._app = app_name
        self._ignored_session = False
        self._manual = True
        self._begin_recording()

    def stop_manual(self) -> None:
        """Stop a manual recording; `on_finished` fires when the file is ready."""
        if self.state is State.RECORDING:
            self._finish_recording()
        self.state = State.IDLE
        self._app = None

    # -- called by the detector --------------------------------------------
    def on_meeting_start(self, app_name: str) -> None:
        if self.state is not State.IDLE:
            return
        self._app = app_name
        self._ignored_session = False
        if self.cfg.auto_record:
            self._begin_recording()
            return
        self.state = State.PROMPTING
        self.notifier.prompt_record(
            app_name, self.cfg.prompt_timeout_seconds,
            on_record=self._on_user_record,
            on_ignore=self._on_user_ignore,
        )

    def on_meeting_stop(self, overshoot: float = 0.0) -> None:
        """`overshoot` = seconds recorded after the call's audio actually ended
        (the detector's debounce wait); it gets trimmed off the saved file.
        """
        self.notifier.close_active()
        if self.state is State.RECORDING:
            self._finish_recording(trim_end=overshoot)
        self.state = State.IDLE
        self._app = None

    # -- notification callbacks --------------------------------------------
    def _on_user_record(self) -> None:
        if self.state is State.PROMPTING:
            self._begin_recording()

    def _on_user_ignore(self) -> None:
        if self.state is State.PROMPTING:
            LOG.info("User declined recording for %s", self._app)
            self._ignored_session = True
            self.state = State.IDLE

    # -- recording helpers -------------------------------------------------
    def _begin_recording(self) -> None:
        path = build_output_path(self.cfg.output_dir, self._app or "Meeting",
                                 self.cfg.container)
        self.state = State.RECORDING
        self._run_done = False
        # Show the controls straight away, before any capture starts. On Wayland
        # the portal handshake happens first and can take seconds (or stall on a
        # dialog), and leaving the screen empty in the meantime reads as "Record
        # did nothing" — the tray icon is the only feedback the user gets.
        self._show_widget()
        if self._needs_portal():
            # Wayland: the compositor must hand us a stream before we can
            # capture anything, and that handshake is asynchronous.
            self._pending_path = path
            self._open_portal()
            return
        self._start_capture(path)

    def _needs_portal(self) -> bool:
        if not self.cfg.record_screen:
            return False
        from .screencast import use_portal_capture
        return use_portal_capture()

    def _open_portal(self) -> None:
        from .screencast import (CURSOR_EMBEDDED, CURSOR_HIDDEN,
                                 ScreenCastSession, source_types_for)
        # No "preparing" notification: the portal puts its own dialog on screen,
        # which is a clearer prompt than anything we could add next to it.
        self._session = ScreenCastSession()
        self._session.open(source_types_for(self.cfg.capture_mode),
                           self.cfg.wayland_restore_token,
                           self._on_portal_ready, self._on_portal_error,
                           cursor_mode=(CURSOR_EMBEDDED if self.cfg.show_cursor
                                        else CURSOR_HIDDEN))

    def _on_portal_ready(self, session) -> None:
        if self.state is not State.RECORDING or self._pending_path is None:
            session.close()  # the call ended while the dialog was still up
            return
        if session.restore_token:
            from .config import save_restore_token
            save_restore_token(session.restore_token)
        self.recorder.attach_session(session)
        path, self._pending_path = self._pending_path, None
        self._start_capture(path)

    def _on_portal_error(self, message: str) -> None:
        if self.state is not State.RECORDING or self._pending_path is None:
            return
        LOG.warning("Screen capture unavailable (%s); recording audio only",
                    message)
        self._session = None
        path, self._pending_path = self._pending_path, None
        self._start_capture(path)

    def _start_capture(self, path) -> None:
        self._run_done = False
        self.recorder.start(path)
        self.state = State.RECORDING
        self._show_widget()  # no-op when _begin_recording already showed it

    def _finish_recording(self, trim_end: float = 0.0,
                          discard: bool = False) -> None:
        self._close_widget()
        if not self.recorder.is_recording:
            # The call ended while the portal dialog was still up.
            self._close_portal()
            self._run_complete(None)
            return
        if discard:
            self.recorder.stop(discard=True)
            self._close_portal()
            LOG.info("Discarded by the user; nothing saved")
            self.notifier.info("Recording discarded", "Nothing was saved.")
            self._run_complete(None)
            return
        # min_recording_seconds exists to drop false-positive meeting detections;
        # a manual `record` was asked for explicitly, so it always saves.
        too_short = (not self._manual and
                     self.recorder.elapsed() - trim_end < self.cfg.min_recording_seconds)
        if too_short:
            self.recorder.stop(discard=True)
            self._close_portal()
            LOG.info("Discarded: call was shorter than min_recording_seconds")
            self._run_complete(None)
            return
        started = self.recorder.stop(trim_end=trim_end)
        # After stop(): capture is torn down, so the portal stream is free to go.
        self._close_portal()
        if not started:
            LOG.warning("Recording stopped but no file was saved")
            self._run_complete(None)
            return
        # Finalize (denoise + normalize + mix) runs in the background so the
        # daemon stays responsive; poll it and notify when the file is ready.
        # It takes minutes for a long call, and the tray icon is already gone,
        # so say that saving is underway — otherwise it looks like nothing
        # happened.
        self.notifier.saving("Saving recording…",
                             "Processing audio — the file will be ready shortly.")
        try:
            from gi.repository import GLib
            GLib.timeout_add(1000, self._poll_finalize)
        except Exception:  # pragma: no cover - no GLib: fall back to blocking
            path = self.recorder.wait_finalize()
            self._notify_finalized(path)

    def _close_portal(self) -> None:
        """Release the ScreenCast session so the compositor stops the stream."""
        session, self._session = self._session, None
        self._pending_path = None
        self.recorder.attach_session(None)
        if session is not None:
            session.close()

    def _poll_finalize(self) -> bool:
        done, path = self.recorder.poll_finalize()
        if not done:
            return True  # keep polling
        self._notify_finalized(path)
        return False

    def _run_complete(self, path) -> None:
        """Fire the end-of-recording hook exactly once for this run."""
        if self._run_done:
            return
        self._run_done = True
        if path is not None and self.cfg.post_record_command:
            # Detached; a failing hook only logs and never touches the file.
            try:
                run_post_record_command(self.cfg.post_record_command, path)
            except Exception:  # pragma: no cover - the hook itself never raises
                LOG.warning("post_record_command failed", exc_info=True)
        if self.on_finished:
            self.on_finished(path)

    def _notify_finalized(self, path) -> None:
        # shutdown() can block on the finalize that _poll_finalize is already
        # watching, so both can land here for one recording — report once.
        if self._run_done:
            return
        self.notifier.close_saving()
        # These stay on screen until dismissed: "saved" is clickable (opening the
        # folder), and a failure needs to be seen.
        if path is None:
            self.notifier.info("Recording failed", "Could not finalize the file.",
                               persistent=True)
        else:
            # A named action renders as a button, so the folder opens only when
            # it is clicked — never on its own, which would put a file manager
            # in front of whatever the user does after a call.
            self.notifier.info(
                "Recording saved", path.name,
                icon="folder-videos",
                on_click=lambda p=path: open_folder(p),
                click_label="📁 Open Folder",
                persistent=True,
            )
        self._run_complete(path)

    # -- recording controls (tray icon, or floating pill fallback) ---------
    def _show_widget(self) -> None:
        if self._widget is not None:
            return  # already on screen; called from both start paths
        self._widget = self._build_controls()
        if self._widget is None:
            return
        try:
            from gi.repository import GLib
            if self._widget is self._tray:
                # Each recording starts from the configured cursor default; a
                # switch from the menu lasts only for that recording.
                self._tray.configure_cursor(self.cfg.show_cursor,
                                            self._cursor_switchable())
            self._widget.show()
            self._timer_source = GLib.timeout_add(500, self._tick_widget)
        except Exception:  # pragma: no cover
            LOG.debug("could not show recording controls", exc_info=True)
            self._widget = None

    def _build_controls(self):
        """Prefer the top-bar tray icon; fall back to the floating pill.

        The tray is built once and reused. An AppIndicator exports itself on
        D-Bus at a path derived from its id, and the old one is never freed
        (its menu's callbacks keep it alive), so a second indicator with the
        same id failed with "An object is already exported" and drew nothing:
        every recording after the first in a daemon's life had no tray icon.
        """
        if self._tray is not None:
            return self._tray
        kwargs = dict(on_pause=self.recorder.pause,
                      on_resume=self.recorder.resume,
                      on_stop=self._on_widget_stop,
                      on_discard=self._on_widget_discard)
        try:
            from .tray_indicator import RecordingTray
            # The cursor switch is the tray's alone; the pill stays as it was.
            self._tray = RecordingTray(on_cursor=self._on_widget_cursor,
                                       **kwargs)
            return self._tray
        except Exception:
            LOG.warning("Tray icon unavailable, falling back to the floating "
                        "pill", exc_info=True)
        try:
            from .recording_widget import RecordingWidget
            return RecordingWidget(**kwargs)
        except Exception:  # no display / GTK missing — record without controls
            LOG.debug("recording controls unavailable", exc_info=True)
            return None

    def _cursor_switchable(self) -> bool:
        """X11 only: on Wayland the cursor is fixed in the portal session, and
        audio-only recordings have no video to put it in (IND-1246 E3)."""
        return self.cfg.record_screen and not self._needs_portal()

    def _tick_widget(self) -> bool:
        if self.state is not State.RECORDING or self._widget is None:
            return False
        if self._widget is self._tray:
            # The clock keeps counting even if ffmpeg died, so the tray also
            # needs to know whether the capture is really alive (E5).
            self._tray.update_time(self.recorder.elapsed(),
                                   failed=self.recorder.capture_failed)
        else:
            self._widget.update_time(self.recorder.elapsed())
        return True

    def _on_widget_cursor(self, show: bool) -> None:
        if self.state is State.RECORDING:
            self.recorder.set_show_cursor(show)

    def _on_widget_stop(self) -> None:
        if self.state is State.RECORDING:
            LOG.info("User stopped recording from the widget")
            self._finish_recording()
            self.state = State.IDLE

    def _on_widget_discard(self) -> None:
        # Not RECORDING any more means the call ended while the confirm dialog
        # was up, and that recording is already being saved — leave it be.
        if self.state is State.RECORDING:
            LOG.info("User discarded the recording from the widget")
            self._finish_recording(discard=True)
            self.state = State.IDLE

    def _close_widget(self) -> None:
        if self._timer_source is not None:
            try:
                from gi.repository import GLib
                GLib.source_remove(self._timer_source)
            except Exception:  # pragma: no cover
                pass
            self._timer_source = None
        if self._widget is not None:
            self._widget.close()
            self._widget = None

    # -- shutdown ----------------------------------------------------------
    def shutdown(self) -> None:
        if self.recorder.is_recording:
            self._finish_recording()
        if self.recorder.is_finalizing:
            # Block on exit so an in-flight recording is never lost.
            LOG.info("Waiting for finalize to finish before exiting…")
            self._notify_finalized(self.recorder.wait_finalize())
