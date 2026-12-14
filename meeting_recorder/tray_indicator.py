"""Top-bar recording indicator (AppIndicator3).

While recording, the GNOME top bar shows a red dot that blinks by shape
(filled <-> hollow ring, once per recorded second) and the elapsed time beside
it. Paused: amber pause bars and the time frozen. If the capture process dies,
an alert triangle and "Falhou", so the bar never claims a recording that is not
happening. When the recording ends the indicator goes away.

Clicking it opens a menu with exactly three items: Pausar/Continuar, Parar e
salvar and the "Mostrar cursor na gravação" check box, which only affects the
recording in progress. Deliberately nothing else (IND-1246 E4/D2).

What to show is decided in indicator_state.py (plain data, tested headless);
this module only pushes it to AppIndicator, and only when it changes — the
controller ticks every 500 ms and each update is a D-Bus round trip.

Requires the `ubuntu-appindicators` shell extension (enabled by default on
Ubuntu GNOME). Preferred over the floating pill widget; the caller falls back
to recording_widget.RecordingWidget if this can't be created.
"""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AppIndicator3", "0.1")
from gi.repository import AppIndicator3, Gio, Gtk  # noqa: E402

from . import indicator_state as view  # noqa: E402
from .utils import LOG  # noqa: E402

_ID = "meeting-recorder"


def _icon_name(candidates: tuple[str, ...]) -> str:
    """First candidate the icon theme actually has, else the last one.

    The panel is drawn by gnome-shell, which resolves icons against the
    *shell's* theme (Yaru here), not GTK's search path; `meeting-recorder*`
    live in hicolor, which every theme inherits.
    """
    try:
        theme = Gtk.IconTheme.get_default()
        for name in candidates:
            if theme.has_icon(name):
                return name
    except Exception:  # pragma: no cover - no theme (headless)
        LOG.debug("icon theme lookup failed", exc_info=True)
    return candidates[-1]


def animations_enabled() -> bool:
    """GNOME's Settings > Accessibility "animations" switch (default on)."""
    schema_id = "org.gnome.desktop.interface"
    try:
        source = Gio.SettingsSchemaSource.get_default()
        schema = source.lookup(schema_id, True) if source else None
        if schema is None or not schema.has_key("enable-animations"):
            return True
        return Gio.Settings.new(schema_id).get_boolean("enable-animations")
    except Exception:  # pragma: no cover - no GSettings
        LOG.debug("could not read enable-animations", exc_info=True)
        return True


class RecordingTray:
    """Top-bar indicator + menu mirroring the RecordingWidget interface."""

    def __init__(self, on_pause: Callable[[], None],
                 on_resume: Callable[[], None],
                 on_stop: Callable[[], None],
                 on_discard: Callable[[], None] | None = None,
                 on_cursor: Callable[[bool], None] | None = None) -> None:
        # on_discard is accepted so tray and pill share one set of arguments;
        # discarding lives in the pill only (IND-1246 D2).
        self.on_pause = on_pause
        self.on_resume = on_resume
        self.on_stop = on_stop
        self.on_cursor = on_cursor
        self.paused = False
        self._elapsed = 0.0
        self._failed = False
        self._animate = True
        self._cursor_switchable = False
        self._sent: dict[str, object] = {}   # what AppIndicator/GTK already has
        self._icons: dict[tuple[str, ...], str] = {}

        self.ind = AppIndicator3.Indicator.new(
            _ID, _icon_name(view.ICON_ON),
            AppIndicator3.IndicatorCategory.APPLICATION_STATUS)
        self.ind.set_title(view.TITLE)
        self.ind.set_status(AppIndicator3.IndicatorStatus.PASSIVE)

        self.menu = Gtk.Menu()

        self.pause_item = Gtk.MenuItem(label=view.LABEL_PAUSE)
        self.pause_item.connect("activate", self._on_pause_activate)
        self._add(self.pause_item)

        self.stop_item = Gtk.MenuItem(label=view.LABEL_STOP)
        self.stop_item.connect("activate", lambda _i: self.on_stop())
        self._add(self.stop_item)

        self._add(Gtk.SeparatorMenuItem())

        self.cursor_item = Gtk.CheckMenuItem(label=view.LABEL_CURSOR)
        self._cursor_handler = self.cursor_item.connect(
            "toggled", self._on_cursor_toggled)
        self._add(self.cursor_item)

        self.menu.show_all()
        self.ind.set_menu(self.menu)

    def _add(self, item: Gtk.MenuItem) -> None:
        self.menu.append(item)
        item.show()

    # -- lifecycle (same surface as RecordingWidget) -----------------------
    def configure_cursor(self, show_cursor: bool, switchable: bool) -> None:
        """Start a recording's cursor item from the configured default.

        `switchable` is False where the cursor cannot change mid-recording
        (Wayland: fixed in the portal session; audio only: no video).
        """
        self._cursor_switchable = switchable
        self.cursor_item.handler_block(self._cursor_handler)
        try:
            self.cursor_item.set_active(show_cursor)
        finally:
            self.cursor_item.handler_unblock(self._cursor_handler)

    def show(self) -> None:
        # The controller reuses one tray for every recording, so clear what
        # the previous one left behind.
        self.paused = False
        self._elapsed = 0.0
        self._failed = False
        self._animate = animations_enabled()
        self._sent.clear()
        self._icons.clear()   # pick up icons installed since the last run
        self._render()
        self.ind.set_status(AppIndicator3.IndicatorStatus.ACTIVE)

    def close(self) -> None:
        self.ind.set_status(AppIndicator3.IndicatorStatus.PASSIVE)
        self.ind.set_label("", "")
        self._sent.clear()

    def update_time(self, seconds: float, failed: bool = False) -> None:
        self._elapsed = seconds
        self._failed = failed
        self._render()

    # -- rendering ---------------------------------------------------------
    def _render(self) -> None:
        v = view.panel_view(elapsed=self._elapsed, paused=self.paused,
                            failed=self._failed, animate=self._animate,
                            cursor_switchable=self._cursor_switchable)
        icon = self._icons.get(v.icon)
        if icon is None:
            icon = self._icons[v.icon] = _icon_name(v.icon)
        self._push("icon", (icon, v.accessible), self.ind.set_icon_full)
        self._push("label", (v.label, v.guide), self.ind.set_label)
        self._push("pause_label", (v.pause_label,), self.pause_item.set_label)
        self._push("pause_sensitive", (v.pause_sensitive,),
                   self.pause_item.set_sensitive)
        self._push("cursor_sensitive", (v.cursor_sensitive,),
                   self.cursor_item.set_sensitive)

    def _push(self, key: str, args: tuple, setter: Callable) -> None:
        if self._sent.get(key) != args:
            setter(*args)
            self._sent[key] = args

    # -- menu actions ------------------------------------------------------
    def _on_pause_activate(self, _item: Gtk.MenuItem) -> None:
        if self.paused:
            self.paused = False
            self.on_resume()
        else:
            if self._failed:
                return  # disabled in the menu; nothing to pause
            self.paused = True
            self.on_pause()
        self._render()

    def _on_cursor_toggled(self, item: Gtk.CheckMenuItem) -> None:
        if self.on_cursor is not None:
            self.on_cursor(bool(item.get_active()))
