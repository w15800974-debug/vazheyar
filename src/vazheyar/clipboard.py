"""Wayland/GNOME 50 compatible selection and clipboard reader with internal-copy tracking."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Callable

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk


class ClipboardTracker:
    """Tracks internal copies so clipboard watch mode never triggers on our own copied translations."""

    def __init__(self) -> None:
        self._last_internal_text: str = ""
        self._last_internal_ts: float = 0.0

    def copy_text(self, display: Gdk.Display | None, text: str) -> None:
        if not text:
            return
        self._last_internal_text = text.strip()
        self._last_internal_ts = time.monotonic()
        if display is not None:
            try:
                display.get_clipboard().set(text)
                return
            except Exception:
                pass
        # Fallback copy for headless/non-GDK invocations
        if shutil.which("wl-copy"):
            subprocess.Popen(["wl-copy"], stdin=subprocess.PIPE).communicate(text.encode("utf-8"), timeout=1)
        elif shutil.which("xclip"):
            subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE).communicate(
                text.encode("utf-8"), timeout=1
            )

    def is_internal_echo(self, text: str, window_seconds: float = 4.0) -> bool:
        cleaned = text.strip()
        if not cleaned or not self._last_internal_text:
            return False
        if cleaned == self._last_internal_text and (time.monotonic() - self._last_internal_ts) <= window_seconds:
            return True
        return False


def _external_read_selection(primary: bool) -> str:
    """Fallback CLI reader for X11/XWayland or wlroots compositors."""
    cmds: list[list[str]] = []
    session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if shutil.which("wl-paste") and session_type != "x11":
        args = ["wl-paste", "--no-newline"]
        if primary:
            args.insert(1, "--primary")
        cmds.append(args)
    if shutil.which("xclip"):
        sel = "primary" if primary else "clipboard"
        cmds.append(["xclip", "-o", "-selection", sel])

    for cmd in cmds:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=0.35,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout and proc.stdout.strip():
                return proc.stdout.strip()
        except Exception:
            continue
    return ""


def read_selection_or_clipboard_async(
    display: Gdk.Display | None,
    callback: Callable[[str, str], None],
    prefer_primary: bool = True,
) -> None:
    """Read PRIMARY selection first, then CLIPBOARD via GTK4 Wayland native APIs.

    Calls `callback(text, source_kind)` where `source_kind` is `'primary'`, `'clipboard'`, or `''`.
    """
    if display is None:
        for is_primary, kind in ((True, "primary"), (False, "clipboard")):
            if not prefer_primary and is_primary:
                continue
            txt = _external_read_selection(primary=is_primary)
            if txt:
                callback(txt, kind)
                return
        callback("", "")
        return

    def read_clipboard_second() -> None:
        clip = display.get_clipboard()
        clip.read_text_async(None, on_clipboard_done)

    def on_clipboard_done(source, res) -> None:
        try:
            text = source.read_text_finish(res)
            if text and text.strip():
                callback(text.strip(), "clipboard")
                return
        except Exception:
            pass
        # External CLI fallback (useful on XWayland/X11 or wlr-data-control)
        if prefer_primary:
            ext_p = _external_read_selection(primary=True)
            if ext_p:
                callback(ext_p, "primary")
                return
        ext_c = _external_read_selection(primary=False)
        if ext_c:
            callback(ext_c, "clipboard")
            return
        callback("", "")

    def on_primary_done(source, res) -> None:
        try:
            text = source.read_text_finish(res)
            if text and text.strip():
                callback(text.strip(), "primary")
                return
        except Exception:
            pass
        read_clipboard_second()

    if prefer_primary:
        primary_clip = display.get_primary_clipboard()
        primary_clip.read_text_async(None, on_primary_done)
    else:
        read_clipboard_second()
