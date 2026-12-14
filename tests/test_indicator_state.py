"""What the top-bar indicator shows in each state (IND-1248, no display)."""

from meeting_recorder import indicator_state as v


def _view(elapsed=0.0, paused=False, failed=False, animate=True,
          cursor_switchable=True):
    return v.panel_view(elapsed=elapsed, paused=paused, failed=failed,
                        animate=animate, cursor_switchable=cursor_switchable)


def test_elapsed_format_and_width_guide():
    assert v.fmt_elapsed(0) == "00:00"
    assert v.fmt_elapsed(462.9) == "07:42"
    assert v.fmt_elapsed(3599.99) == "59:59"
    assert v.fmt_elapsed(3600) == "1:00:00"
    assert v.fmt_elapsed(43509) == "12:05:09"
    assert v.width_guide(3599.9) == "00:00"
    assert v.width_guide(3600) == "0:00:00"


def test_recording_blinks_by_shape_once_per_recorded_second():
    phases = [_view(t).icon for t in (0.0, 0.4, 0.99, 1.0, 1.7, 2.0, 3.2)]
    on, off = v.ICON_ON, v.ICON_OFF
    assert phases == [on, on, on, off, off, on, off]
    view = _view(61.5)
    assert (view.label, view.guide, view.accessible) == ("01:01", "00:00",
                                                         "Gravando")
    assert view.pause_label == "Pausar" and view.pause_sensitive


def test_hollow_phase_falls_back_to_the_filled_dot_not_to_nothing():
    """Without the -off icon installed the dot stays steady instead of
    disappearing every other second."""
    assert v.ICON_OFF[0] == "meeting-recorder-recording-off"
    assert v.ICON_OFF[1] == v.ICON_ON[0]


def test_no_blinking_when_animations_are_off():
    assert {_view(t, animate=False).icon for t in (0, 1, 2, 3)} == {v.ICON_ON}


def test_long_recording_uses_the_long_width_guide():
    view = _view(3600.2)
    assert (view.label, view.guide) == ("1:00:00", "0:00:00")


def test_paused_shows_bars_frozen_time_and_continuar():
    view = _view(125.0, paused=True)
    assert view.icon == v.ICON_PAUSED
    assert view.accessible == "Gravação pausada"
    assert view.label == "02:05"
    assert view.pause_label == "Continuar" and view.pause_sensitive
    # The blink phase does not apply while paused, whatever the second.
    assert _view(126.0, paused=True).icon == v.ICON_PAUSED
    # The cursor can still be switched in pause; it applies on resume.
    assert view.cursor_sensitive


def test_failed_capture_shows_alert_and_disables_pause_and_cursor():
    view = _view(300.0, failed=True)
    assert view.icon == v.ICON_FAILED
    assert view.accessible == "Gravação interrompida"
    assert (view.label, view.guide) == ("Falhou", "00:00")
    assert not view.pause_sensitive and not view.cursor_sensitive
    # Paused means no capture process on purpose; that is not a failure.
    assert _view(300.0, paused=True, failed=True).icon == v.ICON_PAUSED


def test_cursor_item_disabled_where_it_cannot_switch():
    assert not _view(cursor_switchable=False).cursor_sensitive
    assert not _view(paused=True, cursor_switchable=False).cursor_sensitive


def test_menu_texts_are_portuguese():
    assert (v.LABEL_PAUSE, v.LABEL_RESUME, v.LABEL_STOP, v.LABEL_CURSOR) == (
        "Pausar", "Continuar", "Parar e salvar", "Mostrar cursor na gravação")
