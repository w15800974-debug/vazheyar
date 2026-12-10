"""Entrypoint and lifecycle orchestration for VazheYar (daemon, selection popup, live OCR, settings)."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk
from PIL import Image

from . import APP_ID, APP_NAME_EN, APP_VERSION
from .clipboard import ClipboardTracker
from .config import AppConfig, HistoryStore, TranslationCache
from .ipc import DaemonDBusServer, call_daemon, is_daemon_running
from .ocr import OcrError, run_ocr_on_image
from .translator import TranslatorService
from .tray import StatusNotifierTray
from .ui.popup_window import FloatingTranslatorWindow
from .ui.region_overlay import RegionOverlayController
from .ui.settings_window import SettingsWindow
from .ui.style import apply_app_theme
from .wayland_portal import (
    capture_screenshot_async,
    ensure_default_shortcuts,
    export_window_handle,
    get_screenshot_permission_state,
    register_portal_app,
    sync_autostart_preference,
)


class VazheYarController:
    """Shared controller coordinating windows, tray, IPC, OCR workflow, and config."""

    def __init__(self, app: Adw.Application, is_daemon: bool = False) -> None:
        self.app = app
        self.is_daemon = is_daemon
        self.config = AppConfig.load()
        self.cache = TranslationCache()
        self.history = HistoryStore()
        self.translator = TranslatorService(cache=self.cache)
        self.clipboard_tracker = ClipboardTracker()

        self.tray: StatusNotifierTray | None = None
        self.ipc_server: DaemonDBusServer | None = None
        self.popup_window: FloatingTranslatorWindow | None = None
        self.settings_window: SettingsWindow | None = None
        self._overlay: RegionOverlayController | None = None

    def start_daemon_services(self) -> None:
        register_portal_app(APP_ID)
        ensure_default_shortcuts(self.config)
        sync_autostart_preference(self.config.autostart)

        self.tray = StatusNotifierTray(
            on_open_window=lambda tok: self.show_popup(startup_token=tok),
            on_translate_selection=lambda tok: self.show_popup(capture_on_focus=True, startup_token=tok),
            on_ocr=lambda tok: self.start_ocr_flow(startup_token=tok),
            on_toggle_watch=self._toggle_watch_from_tray,
            on_settings=lambda tok: self.show_settings(startup_token=tok),
            on_quit=self.quit_app,
            initial_watch=self.config.clipboard_watch,
        )
        self.tray.start()

        self.ipc_server = DaemonDBusServer(
            on_open_translator=lambda tok: self.show_popup(startup_token=tok),
            on_open_settings=lambda tok: self.show_settings(startup_token=tok),
            on_trigger_ocr=self.start_ocr_flow,
            on_reload_config=self._reload_config_from_ipc,
            on_close_unpinned=self.close_unpinned_popup,
            on_quit=self.quit_app,
        )
        self.ipc_server.start()

    def _reload_config_from_ipc(self) -> None:
        self.config = AppConfig.load()
        if self.tray is not None:
            self.tray.set_watch_state(self.config.clipboard_watch)
        if self.popup_window is not None:
            self.popup_window.config = self.config
            self.popup_window.notify_settings_closed()

    def _toggle_watch_from_tray(self) -> bool:
        self.config.clipboard_watch = not self.config.clipboard_watch
        self.config.save()
        if self.popup_window is not None:
            self.popup_window.config = self.config
            self.popup_window.notify_settings_closed()
        return self.config.clipboard_watch

    def close_unpinned_popup(self) -> None:
        if self.popup_window is not None and not self.popup_window._pinned:
            self.popup_window.close()

    def show_popup(
        self,
        initial_text: str = "",
        mode_tag: str = "manual",
        capture_on_focus: bool = False,
        startup_token: str = "",
        ocr_empty_notice: bool = False,
    ) -> None:
        apply_app_theme()
        if self.popup_window is not None:
            if startup_token:
                try:
                    self.popup_window.set_startup_id(startup_token)
                except Exception:
                    pass
            if initial_text:
                self.popup_window.set_source_and_translate(initial_text, mode=mode_tag)
            elif ocr_empty_notice:
                self.popup_window.show_ocr_empty_notice()
            self.popup_window.present()
            return

        def on_pin_changed(pinned: bool) -> None:
            if not self.is_daemon:
                call_daemon("RegisterPopupPid", os.getpid(), pinned, signature="ib")

        def on_watch_toggled(_enabled: bool) -> None:
            if self.tray is not None:
                self.tray.set_watch_state(self.config.clipboard_watch)
            elif not self.is_daemon:
                call_daemon("ReloadConfig")

        win = FloatingTranslatorWindow(
            application=self.app,
            config=self.config,
            translator=self.translator,
            history=self.history,
            clipboard_tracker=self.clipboard_tracker,
            on_trigger_ocr=lambda source_win: self.start_ocr_flow(source_window=source_win),
            on_open_settings=lambda parent: self.show_settings(transient_for=parent),
            on_watch_toggled=on_watch_toggled,
            on_pin_changed=on_pin_changed,
            initial_text=initial_text,
            mode_tag=mode_tag,
            capture_on_focus=capture_on_focus,
            startup_token=startup_token,
        )

        if ocr_empty_notice:
            win.show_ocr_empty_notice()

        def on_closed(_w) -> bool:
            self.popup_window = None
            return False

        win.connect("close-request", on_closed)
        self.popup_window = win
        if not self.is_daemon:
            call_daemon("RegisterPopupPid", os.getpid(), False, signature="ib")
        win.present()

    def show_settings(self, transient_for: Gtk.Window | None = None, startup_token: str = "") -> None:
        apply_app_theme()
        if self.settings_window is not None:
            if startup_token:
                try:
                    self.settings_window.set_startup_id(startup_token)
                except Exception:
                    pass
            self.settings_window.present()
            return

        def on_cfg_updated() -> None:
            if self.tray is not None:
                self.tray.set_watch_state(self.config.clipboard_watch)
            elif not self.is_daemon:
                call_daemon("ReloadConfig")
            if self.popup_window is not None:
                self.popup_window.config = self.config

        def on_open_in_translator(text: str) -> None:
            if self.settings_window is not None:
                self.settings_window.close()
            self.show_popup(initial_text=text, mode_tag="manual")

        win = SettingsWindow(
            application=self.app,
            config=self.config,
            translator=self.translator,
            history=self.history,
            clipboard_tracker=self.clipboard_tracker,
            transient_for=transient_for,
            on_config_updated=on_cfg_updated,
            on_open_in_translator=on_open_in_translator,
        )
        if startup_token:
            try:
                win.set_startup_id(startup_token)
            except Exception:
                pass

        def on_closed(_w) -> bool:
            self.settings_window = None
            if self.popup_window is not None:
                self.popup_window.notify_settings_closed()
            return False

        win.connect("close-request", on_closed)
        self.settings_window = win
        win.present()

    def start_ocr_flow(
        self,
        force_interactive: bool | None = None,
        source_window: Gtk.Window | None = None,
        startup_token: str = "",
    ) -> None:
        apply_app_theme()
        register_portal_app(APP_ID)
        interactive = (
            force_interactive
            if force_interactive is not None
            else (self.config.ocr_capture_mode == "gnome")
        )
        self.app.hold()

        def release_hold() -> None:
            try:
                self.app.release()
            except Exception:
                pass

        def process_screenshot_file(img_path: str) -> None:
            path_obj = Path(img_path)
            try:
                with Image.open(path_obj) as loaded:
                    screenshot = loaded.copy()
            except Exception as exc:
                self._show_ocr_error_dialog(f"باز کردن تصویر اسکرین‌شات ناموفق بود: {exc}")
                release_hold()
                return
            finally:
                try:
                    path_obj.unlink(missing_ok=True)
                except OSError:
                    pass

            if interactive:
                self._run_ocr_and_present(screenshot, release_hold)
                return

            def on_region_selected(cropped: Image.Image) -> None:
                self._overlay = None
                self._run_ocr_and_present(cropped, release_hold)

            def on_region_cancelled() -> None:
                self._overlay = None
                release_hold()

            self._overlay = RegionOverlayController(
                screenshot=screenshot,
                on_selected=on_region_selected,
                on_cancelled=on_region_cancelled,
            )
            self._overlay.present()

        def on_direct_portal_done(img_path: str | None, cancelled: bool, err_msg: str) -> None:
            if cancelled or not img_path:
                if err_msg:
                    self._show_ocr_error_dialog(err_msg)
                release_hold()
                return
            process_screenshot_file(img_path)

        # Fast unobstructed capture when user already granted screenshot permission in GNOME
        perm_state = get_screenshot_permission_state(APP_ID)
        if perm_state == "no":
            self._show_ocr_error_dialog(
                "دسترسی اسکرین‌شات برای واژه‌یار در گنوم مسدود (Deny) شده است.\n"
                "لطفاً از مسیر GNOME Settings ← Apps ← VazheYar گزینه Screenshot را فعال کنید."
            )
            release_hold()
            return

        if perm_state == "yes":
            if source_window is not None:
                source_window.close()
                GLib.timeout_add(
                    180,
                    lambda: (capture_screenshot_async(interactive=interactive, on_complete=on_direct_portal_done), False)[1],  # type: ignore[misc]
                )
            else:
                capture_screenshot_async(interactive=interactive, on_complete=on_direct_portal_done)
            return

        # First-time permission flow: GNOME Shell 50 requires our app to own the focused window
        # before showing the system AccessDialog ("Only the focused app is allowed to show a system access dialog").
        bridge = Adw.Window(application=self.app)
        bridge.set_title("واژه‌یار — دسترسی اسکرین‌شات")
        bridge.set_default_size(400, 175)
        bridge.set_resizable(False)
        bridge.add_css_class("vazheyar-window")
        if source_window is not None:
            bridge.set_transient_for(source_window)
            bridge.set_modal(True)
        if startup_token:
            try:
                bridge.set_startup_id(startup_token)
            except Exception:
                pass

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(20)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)

        title_lbl = Gtk.Label(label="درخواست اجازه اسکرین‌شات از گنوم")
        title_lbl.add_css_class("vazheyar-brand")
        title_lbl.set_xalign(1.0)
        box.append(title_lbl)

        desc_lbl = Gtk.Label(
            label="برای فعال‌سازی OCR زنده، یک‌بار در پنجره سیستم روی گزینه Allow (اجازه) کلیک کنید."
        )
        desc_lbl.add_css_class("vazheyar-muted")
        desc_lbl.set_wrap(True)
        desc_lbl.set_xalign(1.0)
        box.append(desc_lbl)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_row.set_halign(Gtk.Align.END)
        req_btn = Gtk.Button(label="درخواست اجازه")
        req_btn.add_css_class("suggested-action")
        cancel_btn = Gtk.Button(label="انصراف")
        btn_row.append(req_btn)
        btn_row.append(cancel_btn)
        box.append(btn_row)
        bridge.set_content(box)

        bridge_state = {"portal_started": False, "closed": False}

        def close_bridge() -> None:
            if bridge_state["closed"]:
                return
            bridge_state["closed"] = True
            try:
                bridge.close()
            except Exception:
                pass

        def on_bridge_cancelled(*_args) -> bool:
            if not bridge_state["portal_started"] and not bridge_state["closed"]:
                bridge_state["closed"] = True
                release_hold()
            return False

        cancel_btn.connect("clicked", lambda _b: (close_bridge(), release_hold() if not bridge_state["portal_started"] else None))
        bridge.connect("close-request", on_bridge_cancelled)

        def on_first_portal_done(first_img_path: str | None, cancelled: bool, err_msg: str) -> None:
            close_bridge()
            if cancelled or not first_img_path:
                if err_msg:
                    self._show_ocr_error_dialog(err_msg)
                release_hold()
                return

            if source_window is not None:
                source_window.close()

            if interactive:
                process_screenshot_file(first_img_path)
                return

            # Recapture cleanly after permission grant so the bridge window is never in the screenshot
            def on_clean_recapture(clean_path: str | None, r_cancelled: bool, _r_err: str) -> None:
                if clean_path and not r_cancelled:
                    try:
                        Path(first_img_path).unlink(missing_ok=True)
                    except OSError:
                        pass
                    process_screenshot_file(clean_path)
                else:
                    process_screenshot_file(first_img_path)

            GLib.timeout_add(
                220,
                lambda: (capture_screenshot_async(interactive=False, on_complete=on_clean_recapture), False)[1],  # type: ignore[misc]
            )

        def trigger_portal_from_bridge() -> None:
            if bridge_state["portal_started"] or bridge_state["closed"]:
                return
            bridge_state["portal_started"] = True
            req_btn.set_sensitive(False)

            def launch_call() -> bool:
                if bridge_state["closed"]:
                    return False
                export_window_handle(
                    bridge,
                    lambda parent_handle: capture_screenshot_async(
                        interactive=interactive,
                        parent_window=parent_handle,
                        on_complete=on_first_portal_done,
                    ),
                )
                return False

            GLib.timeout_add(45, launch_call)

        def on_bridge_active(_w, _param) -> None:
            if bridge.is_active():
                trigger_portal_from_bridge()

        bridge.connect("notify::is-active", on_bridge_active)
        req_btn.connect("clicked", lambda _b: trigger_portal_from_bridge())
        bridge.present()
        if bridge.is_active():
            trigger_portal_from_bridge()

    def _run_ocr_and_present(self, cropped: Image.Image, release_hold_cb) -> None:
        ocr_lang = self.config.ocr_lang or "eng"

        def worker() -> None:
            err_text = ""
            extracted = ""
            try:
                res = run_ocr_on_image(cropped, lang=ocr_lang, clean_lines=True)
                extracted = res.text
            except OcrError as exc:
                err_text = str(exc)
            except Exception as exc:
                err_text = f"خطای غیرمنتظره در OCR: {exc}"

            def done_ui() -> bool:
                try:
                    if err_text:
                        self._show_ocr_error_dialog(err_text)
                    elif extracted.strip():
                        self.show_popup(initial_text=extracted, mode_tag="ocr")
                    else:
                        self.show_popup(initial_text="", mode_tag="ocr", ocr_empty_notice=True)
                finally:
                    release_hold_cb()
                return False

            GLib.idle_add(done_ui)

        threading.Thread(target=worker, daemon=True).start()

    def _show_ocr_error_dialog(self, message: str) -> None:
        apply_app_theme()
        win = Adw.Window(application=self.app)
        win.set_title("خطا در اسکرین‌شات / OCR")
        win.set_default_size(430, 210)
        win.add_css_class("vazheyar-window")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(20)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)

        lbl = Gtk.Label(label=message)
        lbl.set_wrap(True)
        lbl.set_xalign(1.0)
        box.append(lbl)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_row.set_halign(Gtk.Align.END)

        gnome_btn = Gtk.Button(label="تلاش با رابط گنوم")
        gnome_btn.add_css_class("suggested-action")

        def retry_direct(_b) -> None:
            win.close()
            self.start_ocr_flow(force_interactive=False)

        def retry_gnome(_b) -> None:
            win.close()
            self.start_ocr_flow(force_interactive=True)

        retry_btn = Gtk.Button(label="تلاش مجدد")
        retry_btn.connect("clicked", retry_direct)
        gnome_btn.connect("clicked", retry_gnome)
        close_btn = Gtk.Button(label="بستن")
        close_btn.connect("clicked", lambda _b: win.close())
        btn_row.append(retry_btn)
        btn_row.append(gnome_btn)
        btn_row.append(close_btn)
        box.append(btn_row)

        win.set_content(box)
        win.present()

    def quit_app(self) -> None:
        if self.tray is not None:
            self.tray.stop()
        if self.ipc_server is not None:
            self.ipc_server.stop()
        self.app.quit()


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="vazheyar",
        description="VazheYar — Fast Persian/English translator and live OCR for Ubuntu GNOME Wayland",
    )
    parser.add_argument("--version", action="store_true", help="نمایش نسخه برنامه و خروج")
    parser.add_argument("--background", action="store_true", help="اجرا در پس‌زمینه (System Tray)")
    parser.add_argument("--translate-selection", action="store_true", help="ترجمه فوری متن انتخاب‌شده یا کلیپ‌بورد")
    parser.add_argument("--ocr", action="store_true", help="انتخاب محدوده صفحه و ترجمه با OCR زنده")
    parser.add_argument("--settings", action="store_true", help="باز کردن پنجره تنظیمات")
    parser.add_argument("--setup-shortcuts", action="store_true", help="ثبت کلیدهای میانبر در گنوم")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv if argv is not None else sys.argv[1:])

    if args.version:
        print(f"{APP_NAME_EN} {APP_VERSION}")
        return 0

    if args.setup_shortcuts:
        cfg = AppConfig.load()
        cfg.shortcuts_initialized = False
        ensure_default_shortcuts(cfg)
        print("Shortcuts configured:" if cfg.shortcuts_initialized else "GNOME media-keys schema not found.")
        return 0

    activation_token = os.environ.get("XDG_ACTIVATION_TOKEN") or os.environ.get("DESKTOP_STARTUP_ID") or ""

    # Mode 1: Background Tray Daemon
    if args.background:
        if is_daemon_running():
            return 0
        app = Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        ctrl = VazheYarController(app, is_daemon=True)

        def on_activate(_app) -> None:
            app.hold()
            ctrl.start_daemon_services()

        app.connect("activate", on_activate)
        signal.signal(signal.SIGTERM, lambda *_a: GLib.idle_add(ctrl.quit_app))
        return app.run([])

    # Mode 2: Shortcut-triggered Selection Translate (fresh Wayland process -> guaranteed focus!)
    if args.translate_selection:
        call_daemon("CloseUnpinnedPopup")
        app = Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        ctrl = VazheYarController(app, is_daemon=False)
        app.connect(
            "activate",
            lambda _a: ctrl.show_popup(capture_on_focus=True, startup_token=activation_token),
        )
        signal.signal(signal.SIGTERM, lambda *_a: GLib.idle_add(app.quit))
        return app.run([])

    # Mode 3: Shortcut-triggered Region Screenshot OCR
    if args.ocr:
        call_daemon("CloseUnpinnedPopup")
        app = Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        ctrl = VazheYarController(app, is_daemon=False)
        app.connect("activate", lambda _a: ctrl.start_ocr_flow(startup_token=activation_token))
        signal.signal(signal.SIGTERM, lambda *_a: GLib.idle_add(app.quit))
        return app.run([])

    # Mode 4: Open Settings
    if args.settings:
        if is_daemon_running() and call_daemon("OpenSettings", activation_token, signature="s"):
            return 0
        app = Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        ctrl = VazheYarController(app, is_daemon=False)
        app.connect("activate", lambda _a: ctrl.show_settings(startup_token=activation_token))
        return app.run([])

    # Mode 5: Normal Launch (App Grid / CLI without flags)
    if is_daemon_running() and call_daemon("OpenTranslator", activation_token, signature="s"):
        return 0

    # Daemon wasn't running yet: start daemon + tray + shortcuts AND show translator window!
    app = Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
    ctrl = VazheYarController(app, is_daemon=True)

    def on_default_activate(_app) -> None:
        app.hold()
        ctrl.start_daemon_services()
        ctrl.show_popup(startup_token=activation_token)

    app.connect("activate", on_default_activate)
    signal.signal(signal.SIGTERM, lambda *_a: GLib.idle_add(ctrl.quit_app))
    return app.run([])


if __name__ == "__main__":
    raise SystemExit(main())
