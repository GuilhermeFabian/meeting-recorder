"""Floating recording-control widget (top-right, always on top).

A small pill showing a blinking record dot + elapsed time, with Pause/Resume,
Stop (save) and Discard buttons — like the controls other screen recorders overlay while recording.
It runs on the same GLib main loop as the daemon. Creation is guarded by the
caller so a missing display never breaks recording.
"""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .indicator_state import fmt_elapsed as _fmt  # noqa: E402,F401
from .utils import LOG

_CSS = b"""
.rec-pill { background-color: rgba(28,28,30,0.94); border-radius: 14px;
            padding: 6px 10px; }
.rec-dot { color: #ff3b30; font-size: 15px; }
.rec-time { color: #ffffff; font-family: monospace; font-size: 14px;
            font-weight: bold; }
.rec-pill button { padding: 2px 8px; min-height: 0; min-width: 0;
                   border-radius: 8px; }
"""

_MARGIN = 16




class DiscardConfirm:
    """"Discard this recording?" dialog, shared by the tray and the pill.

    Discarding cannot be undone and the menu item sits right under Stop &
    Save, so one stray click must not throw a meeting away. Non-blocking: the
    answer arrives through the `response` signal on the daemon's GLib loop.
    """

    def __init__(self) -> None:
        self._dialog: Gtk.Dialog | None = None

    def ask(self, on_confirm: Callable[[], None]) -> None:
        if self._dialog is not None:
            self._dialog.present()  # already asking
            return
        dlg = Gtk.MessageDialog(
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.NONE,
            text="Discard this recording?")
        dlg.format_secondary_text(
            "Recording stops and nothing is saved. This can't be undone.")
        dlg.set_title("Smart Meeting Recorder")
        dlg.set_keep_above(True)
        dlg.add_button("Keep Recording", Gtk.ResponseType.CANCEL)
        discard = dlg.add_button("Discard", Gtk.ResponseType.ACCEPT)
        discard.get_style_context().add_class("destructive-action")
        dlg.set_default_response(Gtk.ResponseType.CANCEL)

        def _response(d: Gtk.Dialog, response: int) -> None:
            self.cancel()
            if response == Gtk.ResponseType.ACCEPT:
                on_confirm()

        dlg.connect("response", _response)
        self._dialog = dlg
        dlg.show_all()

    def cancel(self) -> None:
        """Drop an open dialog — e.g. the call ended while it was up."""
        dlg, self._dialog = self._dialog, None
        if dlg is not None:
            dlg.destroy()


class RecordingWidget:
    def __init__(self, on_pause: Callable[[], None],
                 on_resume: Callable[[], None],
                 on_stop: Callable[[], None],
                 on_discard: Callable[[], None]) -> None:
        self.on_pause = on_pause
        self.on_resume = on_resume
        self.on_stop = on_stop
        self.on_discard = on_discard
        self._confirm = DiscardConfirm()
        self.paused = False
        self._blink_on = True
        self._blink_source: int | None = None

        self.win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.win.set_decorated(False)
        self.win.set_keep_above(True)
        self.win.set_skip_taskbar_hint(True)
        self.win.set_skip_pager_hint(True)
        self.win.set_resizable(False)
        self.win.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        self.win.set_accept_focus(False)

        # Transparent window so the rounded pill reads cleanly.
        self.win.set_app_paintable(True)
        screen = self.win.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.win.set_visual(visual)

        provider = Gtk.CssProvider()
        provider.load_from_data(_CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pill.get_style_context().add_class("rec-pill")
        self.win.add(pill)

        self.dot = Gtk.Label(label="●")  # ●
        self.dot.get_style_context().add_class("rec-dot")
        pill.pack_start(self.dot, False, False, 0)

        self.time_label = Gtk.Label(label="00:00")
        self.time_label.get_style_context().add_class("rec-time")
        pill.pack_start(self.time_label, False, False, 4)

        self.pause_btn = Gtk.Button(label="⏸")  # ⏸
        self.pause_btn.set_tooltip_text("Pause")
        self.pause_btn.connect("clicked", self._on_pause_clicked)
        pill.pack_start(self.pause_btn, False, False, 0)

        self.stop_btn = Gtk.Button(label="⏹")   # ⏹
        self.stop_btn.set_tooltip_text("Stop & save")
        self.stop_btn.connect("clicked", lambda _b: self.on_stop())
        pill.pack_start(self.stop_btn, False, False, 0)

        self.discard_btn = Gtk.Button(label="✕")
        self.discard_btn.set_tooltip_text("Stop & discard (nothing saved)")
        self.discard_btn.connect(
            "clicked", lambda _b: self._confirm.ask(self.on_discard))
        pill.pack_start(self.discard_btn, False, False, 0)

    # -- lifecycle ---------------------------------------------------------
    def show(self) -> None:
        self.win.show_all()
        # Position after realize so the true size is known.
        GLib.idle_add(self._position)
        self._blink_source = GLib.timeout_add(600, self._blink)

    def close(self) -> None:
        self._confirm.cancel()
        if self._blink_source is not None:
            GLib.source_remove(self._blink_source)
            self._blink_source = None
        self.win.destroy()

    def _position(self) -> bool:
        from .screencast import is_wayland
        if is_wayland():
            # Wayland clients cannot place their own windows: Gtk.Window.move()
            # is a no-op and Mutter has no layer-shell protocol. The pill still
            # works, the compositor just decides where it goes.
            LOG.info("Wayland: the compositor positions the recording controls")
            return False
        try:
            display = Gdk.Display.get_default()
            monitor = (display.get_primary_monitor()
                       or display.get_monitor(0))
            geo = monitor.get_geometry()
            w, _h = self.win.get_size()
            self.win.move(geo.x + geo.width - w - _MARGIN, geo.y + _MARGIN)
        except Exception:  # pragma: no cover - best effort
            LOG.debug("widget positioning failed", exc_info=True)
        return False

    # -- state -------------------------------------------------------------
    def update_time(self, seconds: float) -> None:
        prefix = "❚❚ " if self.paused else ""  # ❚❚ when paused
        self.time_label.set_text(prefix + _fmt(seconds))

    def _on_pause_clicked(self, _btn: Gtk.Button) -> None:
        if self.paused:
            self.paused = False
            self.on_resume()
        else:
            self.paused = True
            self.on_pause()
        self._refresh_pause_visual()

    def _refresh_pause_visual(self) -> None:
        self.pause_btn.set_label("▶" if self.paused else "⏸")  # ▶ / ⏸
        self.pause_btn.set_tooltip_text("Resume" if self.paused else "Pause")
        if self.paused:
            self.dot.set_opacity(0.4)

    def _blink(self) -> bool:
        if self.paused:
            self.dot.set_opacity(0.4)
        else:
            self._blink_on = not self._blink_on
            self.dot.set_opacity(1.0 if self._blink_on else 0.25)
        return True
