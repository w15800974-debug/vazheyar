"""Modern Dark Mode RTL styling with Vazirmatn typography and smart BiDi direction helpers."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk

from ..translator import is_rtl_text

APP_CSS = """
window.vazheyar-window {
    background-color: #12151c;
    color: #eef2ff;
    font-family: "Vazirmatn", "Vazir", "Noto Sans Arabic", system-ui, sans-serif;
}

.vazheyar-header {
    background-color: #161a24;
    border-bottom: 1px solid rgba(255, 255, 255, 0.07);
    min-height: 44px;
    padding: 4px 10px;
}

.vazheyar-brand {
    font-weight: 700;
    font-size: 14px;
    color: #e2e8f0;
}

.vazheyar-card {
    background-color: #1a1f2b;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 14px;
    padding: 10px 12px;
}

.vazheyar-card-output {
    background-color: #171d2a;
    border: 1px solid rgba(99, 140, 255, 0.25);
    border-radius: 14px;
    padding: 10px 12px;
}

.vazheyar-textview {
    background-color: transparent;
    color: #f1f5f9;
    font-size: 14px;
    caret-color: #60a5fa;
}

.vazheyar-textview-output {
    background-color: transparent;
    color: #f8fafc;
    font-size: 15px;
}

.text-rtl {
    font-family: "Vazirmatn", "Vazir", "Noto Sans Arabic", system-ui, sans-serif;
}

.text-ltr {
    font-family: "Inter", "Ubuntu Sans", "DejaVu Sans", "Vazirmatn", sans-serif;
}

.vazheyar-pill {
    background-color: rgba(96, 165, 250, 0.14);
    color: #93c5fd;
    border: 1px solid rgba(96, 165, 250, 0.24);
    border-radius: 999px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 600;
}

.vazheyar-pill-success {
    background-color: rgba(52, 211, 153, 0.16);
    color: #6ee7b7;
    border: 1px solid rgba(52, 211, 153, 0.28);
    border-radius: 999px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 600;
}

.vazheyar-pill-warn {
    background-color: rgba(251, 191, 36, 0.14);
    color: #fcd34d;
    border: 1px solid rgba(251, 191, 36, 0.25);
    border-radius: 999px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 600;
}

.vazheyar-muted {
    color: #94a3b8;
    font-size: 12px;
}

.vazheyar-phonetic {
    color: #93c5fd;
    font-size: 12px;
    font-family: "Inter", "Ubuntu Sans", sans-serif;
}

.vazheyar-dict-box {
    background-color: rgba(255, 255, 255, 0.03);
    border-radius: 10px;
    padding: 6px 10px;
}

.vazheyar-dict-pos {
    color: #7dd3fc;
    font-size: 11px;
    font-weight: 700;
}

.vazheyar-dict-terms {
    color: #cbd5e1;
    font-size: 12px;
}

.vazheyar-error-box {
    background-color: rgba(239, 68, 68, 0.12);
    border: 1px solid rgba(248, 113, 113, 0.3);
    border-radius: 12px;
    padding: 8px 12px;
    color: #fecaca;
}

.vazheyar-icon-btn {
    border-radius: 9px;
    min-width: 30px;
    min-height: 30px;
    padding: 4px 8px;
}

.vazheyar-active-toggle:checked {
    background-color: rgba(56, 189, 248, 0.24);
    color: #7dd3fc;
    border: 1px solid rgba(56, 189, 248, 0.45);
}

.vazheyar-copy-done {
    background-color: rgba(16, 185, 129, 0.22);
    color: #6ee7b7;
}

.vazheyar-shortcut-badge {
    background-color: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 8px;
    padding: 4px 10px;
    font-family: "JetBrains Mono", "Ubuntu Sans Mono", monospace;
    font-size: 12px;
    color: #e2e8f0;
}
"""

_THEME_APPLIED = False


def apply_app_theme() -> None:
    """Apply dark mode, global Persian RTL direction, and Vazirmatn CSS once per process."""
    global _THEME_APPLIED
    if _THEME_APPLIED:
        return
    _THEME_APPLIED = True

    try:
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    except Exception:
        pass

    Gtk.Widget.set_default_direction(Gtk.TextDirection.RTL)

    display = Gdk.Display.get_default()
    if display is None:
        return

    provider = Gtk.CssProvider()
    if hasattr(provider, "load_from_string"):
        provider.load_from_string(APP_CSS)
    else:
        provider.load_from_data(APP_CSS.encode("utf-8"))

    Gtk.StyleContext.add_provider_for_display(
        display,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )


def apply_text_direction(widget: Gtk.Widget, text: str, default_rtl: bool = True) -> None:
    """Set explicit LTR or RTL direction on text widgets so English punctuation stays intact."""
    rtl = is_rtl_text(text) if text.strip() else default_rtl
    widget.set_direction(Gtk.TextDirection.RTL if rtl else Gtk.TextDirection.LTR)
    if rtl:
        widget.remove_css_class("text-ltr")
        widget.add_css_class("text-rtl")
    else:
        widget.remove_css_class("text-rtl")
        widget.add_css_class("text-ltr")

    if isinstance(widget, Gtk.TextView):
        widget.set_justification(Gtk.Justification.RIGHT if rtl else Gtk.Justification.LEFT)
    elif isinstance(widget, Gtk.Label):
        widget.set_xalign(1.0 if rtl else 0.0)
