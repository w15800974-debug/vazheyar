"""GNOME 50 + Wayland native integrations: XDG Screenshot Portal, Portal Registry, shortcuts & autostart."""

from __future__ import annotations

import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

try:
    gi.require_version("GdkWayland", "4.0")
    from gi.repository import GdkWayland
except Exception:  # pragma: no cover - non-Wayland or headless fallback
    GdkWayland = None  # type: ignore[assignment]

from . import APP_ID
from .config import AppConfig

MEDIA_KEYS_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
CUSTOM_BINDING_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"
TRANSLATE_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/vazheyar-translate/"
OCR_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/vazheyar-ocr/"

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_SCREENSHOT_IFACE = "org.freedesktop.portal.Screenshot"
PORTAL_REQUEST_IFACE = "org.freedesktop.portal.Request"
HOST_REGISTRY_IFACE = "org.freedesktop.host.portal.Registry"
PERMISSION_STORE_BUS = "org.freedesktop.impl.portal.PermissionStore"
PERMISSION_STORE_PATH = "/org/freedesktop/impl/portal/PermissionStore"
PERMISSION_STORE_IFACE = "org.freedesktop.impl.portal.PermissionStore"


@dataclass
class ShortcutStatus:
    supported: bool
    translate_binding: str
    ocr_binding: str
    translate_registered: bool
    ocr_registered: bool


def _resolve_exec_prefix() -> str:
    """Resolve the executable path for GNOME custom shortcut commands."""
    if shutil.which("vazheyar"):
        return "/usr/bin/vazheyar" if Path("/usr/bin/vazheyar").exists() else shutil.which("vazheyar") or "vazheyar"
    main_file = Path(__file__).resolve().parent.parent.parent / "bin" / "vazheyar"
    if main_file.exists():
        return str(main_file)
    return "vazheyar"


def _has_gnome_media_keys_schema() -> bool:
    source = Gio.SettingsSchemaSource.get_default()
    if source is None:
        return False
    return (
        source.lookup(MEDIA_KEYS_SCHEMA, True) is not None
        and source.lookup(CUSTOM_BINDING_SCHEMA, True) is not None
    )


def register_portal_app(app_id: str = APP_ID) -> None:
    """Register host app ID synchronously with XDG Desktop Portal Registry before portal calls."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(
            PORTAL_BUS,
            PORTAL_PATH,
            HOST_REGISTRY_IFACE,
            "Register",
            GLib.Variant("(sa{sv})", (app_id, {})),
            None,
            Gio.DBusCallFlags.NONE,
            1500,
            None,
        )
    except Exception:
        pass


def get_screenshot_permission_state(app_id: str = APP_ID) -> str:
    """Return 'yes', 'no', or 'ask' from XDG PermissionStore (strictly read-only)."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus.call_sync(
            PERMISSION_STORE_BUS,
            PERMISSION_STORE_PATH,
            PERMISSION_STORE_IFACE,
            "Lookup",
            GLib.Variant("(ss)", ("screenshot", "screenshot")),
            GLib.VariantType("(a{sas}v)"),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        permissions, _data = res.unpack()
        if not isinstance(permissions, dict):
            return "ask"
        app_perms = permissions.get(app_id)
        if not isinstance(app_perms, (list, tuple)) or not app_perms:
            return "ask"
        if "yes" in app_perms:
            return "yes"
        if "no" in app_perms:
            return "no"
        return "ask"
    except Exception:
        return "ask"


def has_screenshot_permission(app_id: str = APP_ID) -> bool:
    """Return True if XDG PermissionStore already allows screenshot access for app_id."""
    return get_screenshot_permission_state(app_id) == "yes"


def export_window_handle(window: Gtk.Window, on_ready: Callable[[str], None]) -> None:
    """Export a Wayland parent_window handle (`wayland:<handle>`) for XDG Portal dialogs."""
    surface = window.get_surface()
    if surface is None or GdkWayland is None or not isinstance(surface, GdkWayland.WaylandToplevel):
        on_ready("")
        return

    done = {"fired": False, "timer": 0}

    def finish(handle_str: str) -> None:
        if done["fired"]:
            return
        done["fired"] = True
        if done["timer"]:
            GLib.source_remove(done["timer"])
            done["timer"] = 0
        on_ready(handle_str)

    def on_exported(_toplevel, handle: str | None, *_extra) -> None:
        finish(f"wayland:{handle}" if handle else "")

    done["timer"] = GLib.timeout_add(400, lambda: (finish(""), False)[1])  # type: ignore[misc]
    try:
        ok = surface.export_handle(on_exported)
        if not ok:
            finish("")
    except Exception:
        finish("")


def capture_screenshot_async(
    interactive: bool,
    on_complete: Callable[[str | None, bool, str], None],
    parent_window: str = "",
    timeout_seconds: int = 45,
) -> None:
    """Capture desktop screenshot via org.freedesktop.portal.Screenshot asynchronously.

    Calls `on_complete(local_file_path_or_None, cancelled, error_message)` on the GLib main loop.
    """
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except Exception as exc:
        on_complete(None, False, f"خطا در اتصال D-Bus: {exc}")
        return

    unique_name = bus.get_unique_name() or ""
    sender_clean = unique_name.lstrip(":").replace(".", "_")
    token = f"vazheyar_{os.getpid()}_{uuid.uuid4().hex[:10]}"
    expected_req_path = f"/org/freedesktop/portal/desktop/request/{sender_clean}/{token}"

    state: dict[str, object] = {"done": False, "sub_ids": [], "timer_id": 0}

    def cleanup() -> None:
        timer_id = state.get("timer_id") or 0
        if timer_id:
            GLib.source_remove(int(timer_id))
            state["timer_id"] = 0
        for sid in list(state["sub_ids"]):  # type: ignore[arg-type]
            try:
                bus.signal_unsubscribe(int(sid))
            except Exception:
                pass
        state["sub_ids"] = []

    def finish(path: str | None, cancelled: bool, err: str) -> None:
        if state["done"]:
            return
        state["done"] = True
        cleanup()
        on_complete(path, cancelled, err)

    def on_response(_conn, _sender, _obj_path, _iface, _signal, params) -> None:
        try:
            response_code, results = params.unpack()
        except Exception as exc:
            finish(None, False, f"پاسخ نامعتبر از پورتال اسکرین‌شات: {exc}")
            return

        if response_code == 1:
            finish(None, True, "")
            return
        if response_code != 0:
            finish(None, False, f"پورتال اسکرین‌شات دسترسی را رد کرد (کد {response_code}).")
            return

        uri = results.get("uri") if isinstance(results, dict) else None
        if not uri:
            finish(None, False, "پورتال تصویری برنگرداند.")
            return

        try:
            local_path, _ = GLib.filename_from_uri(str(uri))
        except Exception:
            local_path = str(uri).removeprefix("file://")
        finish(local_path, False, "")

    def subscribe_path(path: str) -> None:
        sid = bus.signal_subscribe(
            PORTAL_BUS,
            PORTAL_REQUEST_IFACE,
            "Response",
            path,
            None,
            Gio.DBusSignalFlags.NONE,
            on_response,
        )
        state["sub_ids"].append(sid)  # type: ignore[attr-defined]

    subscribe_path(expected_req_path)

    def on_timeout() -> bool:
        state["timer_id"] = 0
        finish(None, False, "زمان انتظار برای دریافت اسکرین‌شات به پایان رسید.")
        return False

    state["timer_id"] = GLib.timeout_add_seconds(timeout_seconds, on_timeout)

    def on_call_done(source, res) -> None:
        try:
            ret = source.call_finish(res)
            returned_path = ret.unpack()[0]
            if returned_path and returned_path != expected_req_path and not state["done"]:
                subscribe_path(str(returned_path))
        except Exception as exc:
            finish(None, False, f"فراخوانی پورتال اسکرین‌شات ناموفق بود: {exc}")

    options = {
        "handle_token": GLib.Variant("s", token),
        "interactive": GLib.Variant("b", interactive),
    }
    bus.call(
        PORTAL_BUS,
        PORTAL_PATH,
        PORTAL_SCREENSHOT_IFACE,
        "Screenshot",
        GLib.Variant("(sa{sv})", (parent_window, options)),
        GLib.VariantType("(o)"),
        Gio.DBusCallFlags.NONE,
        10000,
        None,
        on_call_done,
    )


def get_shortcut_status(config: AppConfig) -> ShortcutStatus:
    """Inspect current GNOME custom-keybinding entries for VazheYar."""
    if not _has_gnome_media_keys_schema():
        return ShortcutStatus(
            supported=False,
            translate_binding=config.shortcut_translate,
            ocr_binding=config.shortcut_ocr,
            translate_registered=False,
            ocr_registered=False,
        )

    media = Gio.Settings.new(MEDIA_KEYS_SCHEMA)
    paths = set(media.get_strv("custom-keybindings"))

    tr_reg = TRANSLATE_PATH in paths
    ocr_reg = OCR_PATH in paths
    tr_bind = config.shortcut_translate
    ocr_bind = config.shortcut_ocr

    if tr_reg:
        s = Gio.Settings.new_with_path(CUSTOM_BINDING_SCHEMA, TRANSLATE_PATH)
        val = s.get_string("binding")
        if val:
            tr_bind = val
    if ocr_reg:
        s = Gio.Settings.new_with_path(CUSTOM_BINDING_SCHEMA, OCR_PATH)
        val = s.get_string("binding")
        if val:
            ocr_bind = val

    return ShortcutStatus(
        supported=True,
        translate_binding=tr_bind,
        ocr_binding=ocr_bind,
        translate_registered=tr_reg,
        ocr_registered=ocr_reg,
    )


def apply_gnome_shortcuts(translate_binding: str, ocr_binding: str) -> bool:
    """Register or update VazheYar's two GNOME custom keybindings without touching existing user bindings."""
    if not _has_gnome_media_keys_schema():
        return False

    exec_bin = _resolve_exec_prefix()
    media = Gio.Settings.new(MEDIA_KEYS_SCHEMA)
    existing = list(media.get_strv("custom-keybindings"))

    changed_list = False
    for path in (TRANSLATE_PATH, OCR_PATH):
        if path not in existing:
            existing.append(path)
            changed_list = True

    tr_settings = Gio.Settings.new_with_path(CUSTOM_BINDING_SCHEMA, TRANSLATE_PATH)
    tr_settings.set_string("name", "واژه‌یار — ترجمه فوری متن انتخاب‌شده")
    tr_settings.set_string("command", f"{exec_bin} --translate-selection")
    tr_settings.set_string("binding", translate_binding.strip())

    ocr_settings = Gio.Settings.new_with_path(CUSTOM_BINDING_SCHEMA, OCR_PATH)
    ocr_settings.set_string("name", "واژه‌یار — ترجمه با اسکرین‌شات (OCR)")
    ocr_settings.set_string("command", f"{exec_bin} --ocr")
    ocr_settings.set_string("binding", ocr_binding.strip())

    if changed_list:
        media.set_strv("custom-keybindings", existing)

    Gio.Settings.sync()
    return True


def ensure_default_shortcuts(config: AppConfig) -> None:
    """Automatically configure GNOME shortcuts on first user run if not yet initialized."""
    if config.shortcuts_initialized:
        return
    ok = apply_gnome_shortcuts(config.shortcut_translate, config.shortcut_ocr)
    if ok:
        config.shortcuts_initialized = True
        config.save()


def sync_autostart_preference(enabled: bool) -> None:
    """Respect user autostart preference via XDG ~/.config/autostart override."""
    autostart_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart"
    user_desktop = autostart_dir / f"{APP_ID}.desktop"
    if enabled:
        if user_desktop.exists():
            try:
                user_desktop.unlink()
            except OSError:
                pass
    else:
        autostart_dir.mkdir(parents=True, exist_ok=True)
        user_desktop.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={APP_ID}\n"
            "Hidden=true\n",
            encoding="utf-8",
        )


def format_accelerator_persian(accel: str) -> str:
    """Format a GTK/GNOME accelerator string like `<Super><Shift>t` cleanly for display."""
    if not accel:
        return "تعیین نشده"
    text = accel
    replacements = [
        ("<Super>", "Super + "),
        ("<Primary>", "Ctrl + "),
        ("<Control>", "Ctrl + "),
        ("<Ctrl>", "Ctrl + "),
        ("<Shift>", "Shift + "),
        ("<Alt>", "Alt + "),
    ]
    for old, new in replacements:
        text = text.replace(old, new)
    if text.endswith(" + "):
        text = text[:-3]
    parts = [p.strip() for p in text.split("+") if p.strip()]
    if parts:
        parts[-1] = parts[-1].upper() if len(parts[-1]) == 1 else parts[-1]
    return " + ".join(parts)
