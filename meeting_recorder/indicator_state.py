"""What the top-bar indicator shows, as plain data (no GTK).

The tray (tray_indicator.py) only pushes this to AppIndicator; keeping the
decisions here lets them be tested on a machine without a display, which is
every CI runner. Spec: IND-1248 (design) and the D1-D6/E1-E6 decisions of
IND-1246.

States:
- recording: red dot that blinks by *shape* (filled <-> hollow ring) once per
  recorded second, 0.5 Hz, so it does not depend on colour alone. With the
  desktop's animations turned off it stays filled.
- paused:    amber pause bars, the time frozen where it stopped.
- failed:    the capture process died while recording (E5): an alert triangle
  and "Falhou" instead of the time, so a dead ffmpeg no longer looks live.
"""

from __future__ import annotations

from dataclasses import dataclass

# Icon candidates, best first. Our own coloured icons (hicolor, deliberately
# not *-symbolic: gnome-shell paints symbolic icons in the panel's white), then
# theme fallbacks for a source checkout where ours are not installed. The
# hollow phase falls back to the filled dot, so a missing file leaves the dot
# steady instead of making it vanish every other second.
ICON_ON = ("meeting-recorder-recording", "media-record-symbolic",
           "meeting-recorder")
ICON_OFF = ("meeting-recorder-recording-off", "meeting-recorder-recording",
            "media-record-symbolic", "meeting-recorder")
ICON_PAUSED = ("meeting-recorder-paused", "media-playback-pause-symbolic",
               "meeting-recorder")
ICON_FAILED = ("meeting-recorder-failed", "dialog-warning", "meeting-recorder")

TITLE = "MeetingRecorder"
LABEL_PAUSE = "Pausar"
LABEL_RESUME = "Continuar"
LABEL_STOP = "Parar e salvar"
LABEL_CURSOR = "Mostrar cursor na gravação"
LABEL_FAILED = "Falhou"

A11Y_RECORDING = "Gravando"
A11Y_PAUSED = "Gravação pausada"
A11Y_FAILED = "Gravação interrompida"

# Width guides for AppIndicator's label (2nd argument of set_label): the panel
# reserves this much room, so the bar does not shift as the digits change.
GUIDE_SHORT = "00:00"
GUIDE_LONG = "0:00:00"


def fmt_elapsed(seconds: float) -> str:
    """mm:ss under an hour, h:mm:ss from then on."""
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def width_guide(seconds: float) -> str:
    return GUIDE_LONG if seconds >= 3600 else GUIDE_SHORT


@dataclass(frozen=True)
class PanelView:
    icon: tuple[str, ...]     # icon-name candidates, best first
    accessible: str           # accessible name of the icon
    label: str                # text beside the icon
    guide: str                # width guide for that text
    pause_label: str          # "Pausar" / "Continuar"
    pause_sensitive: bool
    cursor_sensitive: bool


def panel_view(*, elapsed: float, paused: bool, failed: bool,
               animate: bool, cursor_switchable: bool) -> PanelView:
    """The indicator for one moment of a recording.

    `failed` only counts while recording: a paused run has no capture process
    on purpose. The blink phase comes from the recorded time, so it stops on
    its own while paused and resumes in the same phase.
    """
    if paused:
        return PanelView(ICON_PAUSED, A11Y_PAUSED, fmt_elapsed(elapsed),
                         width_guide(elapsed), LABEL_RESUME, True,
                         cursor_switchable)
    if failed:
        # Stop & save stays available (it keeps what was captured); pausing or
        # switching the cursor would mean restarting a capture that just died.
        return PanelView(ICON_FAILED, A11Y_FAILED, LABEL_FAILED, GUIDE_SHORT,
                         LABEL_PAUSE, False, False)
    hollow = animate and int(elapsed) % 2 == 1
    return PanelView(ICON_OFF if hollow else ICON_ON, A11Y_RECORDING,
                     fmt_elapsed(elapsed), width_guide(elapsed), LABEL_PAUSE,
                     True, cursor_switchable)
