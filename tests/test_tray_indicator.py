"""RecordingTray against a fake gi/AppIndicator3/Gtk (CI has no display).

Checks what reaches the top bar: the label and icon per state, that nothing
is re-sent on every 500 ms tick, the three-item menu, and the cursor item.
"""

import importlib
import sys
import types

_MOD = "meeting_recorder.tray_indicator"


class _Recorder:
    """Every call made on a fake object, in order."""

    def __init__(self):
        self.calls = []


class _Indicator:
    def __init__(self, ident, icon, category):
        self.calls = [("new", ident, icon)]
        self.menu = None

    @classmethod
    def new(cls, ident, icon, category):
        return cls(ident, icon, category)

    def __getattr__(self, name):          # set_title, set_status, set_label...
        return lambda *a: self.calls.append((name,) + a)

    def set_menu(self, menu):
        self.menu = menu

    def last(self, name):
        return [c for c in self.calls if c[0] == name][-1][1:]

    def count(self, name):
        return sum(1 for c in self.calls if c[0] == name)


class _Item:
    def __init__(self, label=None):
        self.label = label
        self.sensitive = True
        self.active = False
        self.handlers = {}
        self.blocked = set()

    def connect(self, signal, fn):
        hid = len(self.handlers) + 1
        self.handlers[hid] = (signal, fn)
        return hid

    def emit(self, signal):
        for hid, (sig, fn) in self.handlers.items():
            if sig == signal and hid not in self.blocked:
                fn(self)

    def handler_block(self, hid):
        self.blocked.add(hid)

    def handler_unblock(self, hid):
        self.blocked.discard(hid)

    def set_label(self, label):
        self.label = label

    def set_sensitive(self, value):
        self.sensitive = value

    def set_active(self, value):
        if value != self.active:
            self.active = value
            self.emit("toggled")

    def get_active(self):
        return self.active

    def activate(self):
        if isinstance(self, _CheckItem):
            self.set_active(not self.active)
        else:
            self.emit("activate")

    def show(self):
        pass


class _CheckItem(_Item):
    pass


class _Separator(_Item):
    pass


class _Menu:
    def __init__(self):
        self.items = []

    def append(self, item):
        self.items.append(item)

    def show_all(self):
        pass


class _Theme:
    installed = {"meeting-recorder", "meeting-recorder-recording",
                 "meeting-recorder-recording-off", "meeting-recorder-paused",
                 "meeting-recorder-failed"}

    def has_icon(self, name):
        return name in self.installed


def _fake_gi(animations=True):
    gi = types.ModuleType("gi")
    gi.require_version = lambda *a: None
    repo = types.ModuleType("gi.repository")

    ai = types.SimpleNamespace(
        Indicator=_Indicator,
        IndicatorCategory=types.SimpleNamespace(APPLICATION_STATUS="app"),
        IndicatorStatus=types.SimpleNamespace(ACTIVE="active",
                                              PASSIVE="passive"))
    gtk = types.SimpleNamespace(
        Menu=_Menu, MenuItem=_Item, CheckMenuItem=_CheckItem,
        SeparatorMenuItem=_Separator,
        IconTheme=types.SimpleNamespace(get_default=_Theme))

    class _Schema:
        def has_key(self, key):
            return key == "enable-animations"

    class _Source:
        def lookup(self, schema_id, recursive):
            return _Schema()

    class _Settings:
        @staticmethod
        def new(schema_id):
            return types.SimpleNamespace(get_boolean=lambda key: animations)

    gio = types.SimpleNamespace(
        SettingsSchemaSource=types.SimpleNamespace(get_default=_Source),
        Settings=_Settings)
    repo.AppIndicator3, repo.Gtk, repo.Gio = ai, gtk, gio
    gi.repository = repo
    return gi, repo


def _with_tray(fn, animations=True):
    names = ("gi", "gi.repository", _MOD)
    saved = {n: sys.modules.get(n) for n in names}
    gi, repo = _fake_gi(animations)
    sys.modules["gi"], sys.modules["gi.repository"] = gi, repo
    sys.modules.pop(_MOD, None)
    try:
        mod = importlib.import_module(_MOD)
        events = []
        tray = mod.RecordingTray(
            on_pause=lambda: events.append("pause"),
            on_resume=lambda: events.append("resume"),
            on_stop=lambda: events.append("stop"),
            on_discard=lambda: events.append("discard"),
            on_cursor=lambda show: events.append(("cursor", show)))
        fn(tray, tray.ind, events)
    finally:
        for n, m in saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


def test_menu_has_exactly_the_three_items():
    def run(tray, ind, events):
        items = ind.menu.items
        kinds = [type(i).__name__ for i in items]
        assert kinds == ["_Item", "_Item", "_Separator", "_CheckItem"]
        assert [i.label for i in items] == [
            "Pausar", "Parar e salvar", None, "Mostrar cursor na gravação"]
        assert ("set_title", "MeetingRecorder") in ind.calls
    _with_tray(run)


def test_show_puts_dot_and_zero_in_the_bar_and_close_removes_it():
    def run(tray, ind, events):
        tray.show()
        assert ind.last("set_status") == ("active",)
        assert ind.last("set_label") == ("00:00", "00:00")
        assert ind.last("set_icon_full") == ("meeting-recorder-recording",
                                             "Gravando")
        tray.close()
        assert ind.last("set_status") == ("passive",)
        assert ind.last("set_label") == ("", "")
    _with_tray(run)


def test_ticks_blink_and_count_without_resending_the_same_thing():
    def run(tray, ind, events):
        tray.show()
        icons, labels = ind.count("set_icon_full"), ind.count("set_label")
        for t in (0.5, 1.0, 1.5, 2.0, 2.5):   # the controller's 500 ms tick
            tray.update_time(t)
        # Icon changes at 1.0 (hollow) and 2.0 (filled); label at 1.0 and 2.0.
        assert ind.count("set_icon_full") - icons == 2
        assert ind.count("set_label") - labels == 2
        tray.update_time(3.0)
        assert ind.last("set_icon_full") == ("meeting-recorder-recording-off",
                                             "Gravando")
        assert ind.last("set_label") == ("00:03", "00:00")
        tray.update_time(3600.0)
        assert ind.last("set_label") == ("1:00:00", "0:00:00")
    _with_tray(run)


def test_steady_dot_with_animations_off():
    def run(tray, ind, events):
        tray.show()
        for t in (1.0, 2.0, 3.0):
            tray.update_time(t)
        assert ind.count("set_icon_full") == 1
        assert ind.last("set_icon_full")[0] == "meeting-recorder-recording"
    _with_tray(run, animations=False)


def test_pause_and_resume_from_the_menu():
    def run(tray, ind, events):
        tray.show()
        tray.update_time(65.4)
        pause = ind.menu.items[0]
        pause.activate()
        assert events == ["pause"]
        assert pause.label == "Continuar"
        assert ind.last("set_icon_full") == ("meeting-recorder-paused",
                                             "Gravação pausada")
        labels = ind.count("set_label")
        tray.update_time(65.4)                 # recorder.elapsed() is frozen
        assert ind.count("set_label") == labels
        assert ind.last("set_label") == ("01:05", "00:00")
        pause.activate()
        assert events == ["pause", "resume"]
        assert pause.label == "Pausar"
        assert ind.last("set_icon_full")[1] == "Gravando"
    _with_tray(run)


def test_failed_capture_state():
    def run(tray, ind, events):
        tray.configure_cursor(True, True)
        tray.show()
        tray.update_time(10.0, failed=True)
        pause, stop, _sep, cursor = ind.menu.items
        assert ind.last("set_icon_full") == ("meeting-recorder-failed",
                                             "Gravação interrompida")
        assert ind.last("set_label") == ("Falhou", "00:00")
        assert not pause.sensitive and not cursor.sensitive and stop.sensitive
        pause.emit("activate")                 # disabled: must do nothing
        stop.activate()
        assert events == ["stop"]
        # Back to normal if the capture comes back.
        tray.update_time(11.0, failed=False)
        assert pause.sensitive and cursor.sensitive
        assert ind.last("set_label") == ("00:11", "00:00")
    _with_tray(run)


def test_cursor_item_reset_does_not_fire_and_click_does():
    def run(tray, ind, events):
        cursor = ind.menu.items[3]
        tray.configure_cursor(True, True)
        tray.show()
        assert cursor.active and cursor.sensitive and events == []
        cursor.activate()
        assert events == [("cursor", False)] and not cursor.active
        # Next recording starts from the config again, silently.
        tray.close()
        tray.configure_cursor(True, True)
        tray.show()
        assert cursor.active and events == [("cursor", False)]
    _with_tray(run)


def test_cursor_item_disabled_on_wayland():
    def run(tray, ind, events):
        cursor = ind.menu.items[3]
        tray.configure_cursor(False, False)
        tray.show()
        assert not cursor.active and not cursor.sensitive
    _with_tray(run)


def test_new_recording_clears_the_previous_one():
    def run(tray, ind, events):
        tray.show()
        tray.update_time(400.0)
        ind.menu.items[0].activate()           # paused at 06:40
        tray.close()
        tray.show()
        assert not tray.paused
        assert ind.last("set_label") == ("00:00", "00:00")
        assert ind.menu.items[0].label == "Pausar"
        assert ind.last("set_icon_full")[0] == "meeting-recorder-recording"
    _with_tray(run)
