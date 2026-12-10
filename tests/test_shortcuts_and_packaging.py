"""Unit tests for shortcuts formatting, clipboard tracker, syntax, and packaging files."""

from __future__ import annotations

import compileall
from pathlib import Path
from unittest import TestCase

from vazheyar.clipboard import ClipboardTracker
from vazheyar.wayland_portal import format_accelerator_persian

REPO_ROOT = Path(__file__).resolve().parent.parent


class PackagingAndHelperTests(TestCase):
    def test_format_accelerator_persian(self) -> None:
        self.assertEqual(format_accelerator_persian("<Super><Shift>t"), "Super + Shift + T")
        self.assertEqual(format_accelerator_persian("<Primary><Alt>o"), "Ctrl + Alt + O")
        self.assertEqual(format_accelerator_persian(""), "تعیین نشده")

    def test_clipboard_internal_echo_suppression(self) -> None:
        tracker = ClipboardTracker()
        tracker.copy_text(None, "")
        self.assertFalse(tracker.is_internal_echo("hello"))
        # Simulate direct internal state update (copy_text without wl-copy side effect)
        tracker._last_internal_text = "سلام دنیا"
        tracker._last_internal_ts = 10**12
        self.assertTrue(tracker.is_internal_echo("  سلام دنیا  ", window_seconds=10**13))
        self.assertFalse(tracker.is_internal_echo("متن دیگر", window_seconds=10**13))

    def test_python_sources_compile_cleanly(self) -> None:
        ok = compileall.compile_dir(str(REPO_ROOT / "src"), quiet=1)
        self.assertTrue(ok)

    def test_required_packaging_files_exist(self) -> None:
        expected = [
            "bin/vazheyar",
            "Makefile",
            "debian/control",
            "debian/rules",
            "debian/changelog",
            "debian/postinst",
            "debian/postrm",
            "data/org.vazheyar.App.desktop",
            "data/org.vazheyar.App-autostart.desktop",
            "data/org.vazheyar.App.metainfo.xml",
            "data/icons/hicolor/scalable/apps/org.vazheyar.App.svg",
            "data/icons/hicolor/scalable/status/vazheyar-symbolic.svg",
            ".github/workflows/build-release.yml",
        ]
        for rel in expected:
            self.assertTrue((REPO_ROOT / rel).is_file(), f"Missing required file: {rel}")
