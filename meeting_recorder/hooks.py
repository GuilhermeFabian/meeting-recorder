"""Post-recording hook: run a user command on each saved recording.

Configured by `post_record_command` (an argv list). Every "{path}" inside an
argument is replaced by the final recording's absolute path, e.g.

    "post_record_command": ["mr-postprocess", "{path}"]

The command is started detached (own session, stdin closed) and is never
waited on from the GLib loop: a background thread reaps it and logs the exit
status. Whatever happens to the command, the recording is already saved —
failures are only logged.
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Sequence

from .utils import LOG

PLACEHOLDER = "{path}"


def build_command(template: Sequence[str], path: Path) -> list[str]:
    """Substitute "{path}" in every argument (pure; also inside larger args)."""
    target = str(Path(path).resolve())
    return [arg.replace(PLACEHOLDER, target) for arg in template]


def run_post_record_command(template: Sequence[str], path: Path):
    """Start the hook for `path` without blocking. Returns the Popen, or None.

    Never raises: a missing binary, a bad template or a crash in the command
    must not take the recorder down with it.
    """
    if not template or path is None:
        return None
    try:
        argv = build_command(template, path)
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            start_new_session=True,  # survives a Ctrl+C / `record` exiting
            close_fds=True,
        )
    except Exception as exc:  # noqa: BLE001 - any failure is only logged
        LOG.warning("post_record_command could not start (%s): %s",
                    template[0] if template else "?", exc)
        return None
    LOG.info("post_record_command started (pid %d) for %s", proc.pid, path)
    threading.Thread(target=_reap, args=(proc, argv[0]),
                     name="post-record-hook", daemon=True).start()
    return proc


def _reap(proc: subprocess.Popen, name: str) -> None:
    try:
        code = proc.wait()
    except Exception:  # noqa: BLE001
        LOG.debug("post_record_command wait failed", exc_info=True)
        return
    if code == 0:
        LOG.info("post_record_command finished (pid %d)", proc.pid)
    else:
        LOG.warning("post_record_command %s exited with status %d (pid %d)",
                    name, code, proc.pid)
