"""Libadwaita RTL Settings, GNOME Shortcut Recorder, Network Proxy Tester & History Browser."""

from __future__ import annotations

import datetime
import threading
import time
from typing import Callable

from gi.repository import Adw, Gdk, GLib, Gtk

from ..clipboard import ClipboardTracker
from ..config import AppConfig, HistoryStore
from ..network import describe_active_proxy
from ..translator import LANG_LABELS, TranslatorService
from ..wayland_portal import (
    apply_gnome_shortcuts,
    format_accelerator_persian,
    get_shortcut_status,
    sync_autostart_preference,
)
from .style import apply_app_theme

ENGINE_CHOICES = [
    ("auto", "خودکار (گوگل + پشتیبان‌های رایگان)"),
    ("google_gtx", "گوگل ترنسلیت (GTX)"),
    ("google_clients5", "گوگل ترنسلیت (آینه Clients5)"),
    ("lingva", "لینگوا (Lingva)"),
    ("mymemory", "MyMemory"),
]

OCR_LANG_CHOICES = [
    ("eng", "انگلیسی (دقیق‌تر و سریع‌تر برای متون انگلیسی)"),
    ("eng+fas", "انگلیسی + فارسی (متون ترکیبی)"),
]

OCR_MODE_CHOICES = [
    ("direct", "انتخاب سریع مستقیم (یک‌بار اجازه سیستم، بدون کلیک اضافه)"),
    ("gnome", "رابط تعاملی گنوم (GNOME Screenshot UI)"),
]

PROXY_MODE_CHOICES = [
    ("system", "پیروی از تنظیمات شبکه و پروکسی سیستم (توصیه‌شده)"),
    ("none", "اتصال مستقیم (بدون پروکسی)"),
    ("manual", "پروکسی دستی (HTTP / SOCKS5)"),
]


class ShortcutCaptureDialog(Adw.Window):
    """Modal dialog capturing a GNOME accelerator keypress via Gtk.EventControllerKey."""

    def __init__(self, parent: Gtk.Window, title_text: str, on_captured: Callable[[str], None]) -> None:
        super().__init__(transient_for=parent, modal=True)
        self._on_captured = on_captured
        self.set_default_size(360, 190)
        self.set_resizable(False)
        self.set_title("تعیین کلید میانبر")
        self.add_css_class("vazheyar-window")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(22)
        box.set_margin_bottom(18)
        box.set_margin_start(22)
        box.set_margin_end(22)
        box.set_valign(Gtk.Align.CENTER)

        lbl = Gtk.Label(label=title_text)
        lbl.add_css_class("vazheyar-brand")
        lbl.set_wrap(True)
        box.append(lbl)

        hint = Gtk.Label(label="ترکیب کلید دلخواه را فشار دهید (مثلاً Super + Shift + T)\nبرای لغو کلید Esc را بزنید.")
        hint.add_css_class("vazheyar-muted")
        hint.set_justify(Gtk.Justification.CENTER)
        hint.set_wrap(True)
        box.append(hint)

        cancel_btn = Gtk.Button(label="انصراف")
        cancel_btn.set_halign(Gtk.Align.CENTER)
        cancel_btn.connect("clicked", lambda _b: self.close())
        box.append(cancel_btn)

        self.set_content(box)

        ctrl = Gtk.EventControllerKey.new()
        ctrl.connect("key-pressed", self._on_key)
        self.add_controller(ctrl)

    def _on_key(self, _ctrl, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        if keyval in (
            Gdk.KEY_Shift_L,
            Gdk.KEY_Shift_R,
            Gdk.KEY_Control_L,
            Gdk.KEY_Control_R,
            Gdk.KEY_Alt_L,
            Gdk.KEY_Alt_R,
            Gdk.KEY_Super_L,
            Gdk.KEY_Super_R,
            Gdk.KEY_Meta_L,
            Gdk.KEY_Meta_R,
        ):
            return True

        mods = state & Gtk.accelerator_get_default_mod_mask()
        if not mods:
            return True
        accel = Gtk.accelerator_name(keyval, mods)
        if accel:
            self.close()
            self._on_captured(accel)
            return True
        return False


class SettingsWindow(Adw.Window):
    """Comprehensive RTL settings, GNOME shortcut manager, proxy tester, and history viewer."""

    def __init__(
        self,
        application: Gtk.Application | None,
        config: AppConfig,
        translator: TranslatorService,
        history: HistoryStore,
        clipboard_tracker: ClipboardTracker,
        transient_for: Gtk.Window | None = None,
        on_config_updated: Callable[[], None] | None = None,
        on_open_in_translator: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(application=application)
        apply_app_theme()

        self.config = config
        self.translator = translator
        self.history = history
        self.clipboard_tracker = clipboard_tracker
        self._on_config_updated = on_config_updated
        self._on_open_in_translator = on_open_in_translator

        if transient_for is not None:
            self.set_transient_for(transient_for)

        self.set_title("تنظیمات واژه‌یار")
        self.set_default_size(640, 560)
        self.add_css_class("vazheyar-window")

        self._build_ui()
        self._refresh_shortcut_badges()
        self._refresh_proxy_status()
        self._refresh_history()

    def _notify_updated(self) -> None:
        self.config.save()
        if self._on_config_updated is not None:
            self._on_config_updated()

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_content(root)

        self._stack = Adw.ViewStack()
        self._stack.set_vexpand(True)

        header = Adw.HeaderBar()
        header.add_css_class("vazheyar-header")
        switcher = Adw.ViewSwitcher()
        switcher.set_stack(self._stack)
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)
        root.append(header)
        root.append(self._stack)

        self._stack.add_titled_with_icon(
            self._build_general_page(),
            "general",
            "میانبرها و رفتار",
            "input-keyboard-symbolic",
        )
        self._stack.add_titled_with_icon(
            self._build_engines_page(),
            "engines",
            "موتور و OCR",
            "accessories-dictionary-symbolic",
        )
        self._stack.add_titled_with_icon(
            self._build_network_page(),
            "network",
            "شبکه و پروکسی",
            "network-wired-symbolic",
        )
        self._stack.add_titled_with_icon(
            self._build_history_page(),
            "history",
            "تاریخچه",
            "document-open-recent-symbolic",
        )

    def _build_general_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        # GNOME Shortcuts Group
        sc_group = Adw.PreferencesGroup(
            title="کلیدهای میانبر سراسری گنوم (Wayland)",
            description="این کلیدها به‌صورت بومی در تنظیمات کیبورد گنوم ثبت می‌شوند و در همه برنامه‌ها کار می‌کنند.",
        )

        # Shortcut 1: Selection Translate
        row_tr = Adw.ActionRow(
            title="ترجمه فوری متن انتخاب‌شده",
            subtitle="متن هایلایت‌شده یا کلیپ‌بورد را از هر برنامه‌ای ترجمه می‌کند",
        )
        self._tr_badge = Gtk.Label()
        self._tr_badge.add_css_class("vazheyar-shortcut-badge")
        self._tr_badge.set_valign(Gtk.Align.CENTER)
        tr_btn = Gtk.Button(label="تغییر")
        tr_btn.set_valign(Gtk.Align.CENTER)
        tr_btn.connect("clicked", lambda _b: self._prompt_shortcut("translate"))
        row_tr.add_suffix(self._tr_badge)
        row_tr.add_suffix(tr_btn)
        sc_group.add(row_tr)

        # Shortcut 2: OCR
        row_ocr = Adw.ActionRow(
            title="ترجمه محدوده صفحه (OCR زنده)",
            subtitle="با کشیدن کادر روی عکس، ویدیو یا PDF متن را استخراج و ترجمه می‌کند",
        )
        self._ocr_badge = Gtk.Label()
        self._ocr_badge.add_css_class("vazheyar-shortcut-badge")
        self._ocr_badge.set_valign(Gtk.Align.CENTER)
        ocr_btn = Gtk.Button(label="تغییر")
        ocr_btn.set_valign(Gtk.Align.CENTER)
        ocr_btn.connect("clicked", lambda _b: self._prompt_shortcut("ocr"))
        row_ocr.add_suffix(self._ocr_badge)
        row_ocr.add_suffix(ocr_btn)
        sc_group.add(row_ocr)

        # Status & Reset row
        status_row = Adw.ActionRow(title="وضعیت ثبت در گنوم")
        self._sc_status_lbl = Gtk.Label()
        self._sc_status_lbl.set_valign(Gtk.Align.CENTER)
        reset_btn = Gtk.Button(label="بازگردانی پیش‌فرض")
        reset_btn.set_valign(Gtk.Align.CENTER)
        reset_btn.connect("clicked", self._reset_shortcuts)
        status_row.add_suffix(self._sc_status_lbl)
        status_row.add_suffix(reset_btn)
        sc_group.add(status_row)
        page.add(sc_group)

        # Behavior Group
        beh_group = Adw.PreferencesGroup(title="رفتار پنجره و سیستم")

        autostart_row = Adw.SwitchRow(
            title="اجرای خودکار هنگام ورود به سیستم",
            subtitle="واژه‌یار در پس‌زمینه (System Tray) آماده به‌کار می‌ماند",
        )
        autostart_row.set_active(self.config.autostart)
        autostart_row.connect("notify::active", self._on_autostart_toggled)
        beh_group.add(autostart_row)

        autoclose_row = Adw.SwitchRow(
            title="بستن خودکار پنجره شناور هنگام خروج فوکوس",
            subtitle="وقتی پین فعال نباشد، با کلیک بیرون از پنجره بسته می‌شود",
        )
        autoclose_row.set_active(self.config.auto_close_unpinned)
        autoclose_row.connect("notify::active", self._on_autoclose_toggled)
        beh_group.add(autoclose_row)

        self._watch_row = Adw.SwitchRow(
            title="شنود خودکار کلیپ‌بورد",
            subtitle="در گنوم Wayland هنگام پین بودن یا بازگشت به پنجره، کلیپ‌بورد جدید را خودکار ترجمه می‌کند",
        )
        self._watch_row.set_active(self.config.clipboard_watch)
        self._watch_row.connect("notify::active", self._on_watch_toggled)
        beh_group.add(self._watch_row)

        page.add(beh_group)
        return page

    def _build_engines_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        tr_group = Adw.PreferencesGroup(
            title="موتور ترجمه (۱۰۰٪ رایگان و بدون کلید API)",
            description="در صورت خطای موتور اول، واژه‌یار به‌طور خودکار به موتورهای پشتیبان سوئیچ می‌کند.",
        )

        engine_row = Adw.ComboRow(title="موتور ترجمه ترجیحی")
        engine_row.set_model(Gtk.StringList.new([label for _id, label in ENGINE_CHOICES]))
        engine_ids = [eid for eid, _lbl in ENGINE_CHOICES]
        engine_row.set_selected(engine_ids.index(self.config.engine) if self.config.engine in engine_ids else 0)
        engine_row.connect("notify::selected", lambda r, _p: self._set_cfg("engine", engine_ids[r.get_selected()]))
        tr_group.add(engine_row)

        lingva_row = Adw.EntryRow(title="آدرس سرور لینگوا (Lingva)")
        lingva_row.set_text(self.config.lingva_url)
        lingva_row.connect("changed", lambda r: self._set_cfg("lingva_url", r.get_text().strip() or "https://lingva.ml"))
        tr_group.add(lingva_row)
        page.add(tr_group)

        ocr_group = Adw.PreferencesGroup(title="تشخیص متن از تصویر (Tesseract OCR)")

        ocr_lang_row = Adw.ComboRow(title="زبان تشخیص OCR")
        ocr_lang_row.set_model(Gtk.StringList.new([lbl for _c, lbl in OCR_LANG_CHOICES]))
        ocr_lang_codes = [c for c, _l in OCR_LANG_CHOICES]
        ocr_lang_row.set_selected(ocr_lang_codes.index(self.config.ocr_lang) if self.config.ocr_lang in ocr_lang_codes else 0)
        ocr_lang_row.connect("notify::selected", lambda r, _p: self._set_cfg("ocr_lang", ocr_lang_codes[r.get_selected()]))
        ocr_group.add(ocr_lang_row)

        ocr_mode_row = Adw.ComboRow(title="روش ثبت اسکرین‌شات ناحیه‌ای")
        ocr_mode_row.set_model(Gtk.StringList.new([lbl for _c, lbl in OCR_MODE_CHOICES]))
        ocr_modes = [c for c, _l in OCR_MODE_CHOICES]
        ocr_mode_row.set_selected(
            ocr_modes.index(self.config.ocr_capture_mode) if self.config.ocr_capture_mode in ocr_modes else 0
        )
        ocr_mode_row.connect("notify::selected", lambda r, _p: self._set_cfg("ocr_capture_mode", ocr_modes[r.get_selected()]))
        ocr_group.add(ocr_mode_row)
        page.add(ocr_group)

        return page

    def _build_network_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        net_group = Adw.PreferencesGroup(
            title="پروکسی و تنظیمات شبکه",
            description="به‌طور پیش‌فرض تنظیمات پروکسی گنوم (HTTP / HTTPS / SOCKS / PAC) و متغیرهای محیطی رعایت می‌شوند.",
        )

        proxy_row = Adw.ComboRow(title="حالت پروکسی")
        proxy_row.set_model(Gtk.StringList.new([lbl for _c, lbl in PROXY_MODE_CHOICES]))
        proxy_codes = [c for c, _l in PROXY_MODE_CHOICES]
        proxy_row.set_selected(proxy_codes.index(self.config.proxy_mode) if self.config.proxy_mode in proxy_codes else 0)

        self._manual_proxy_row = Adw.EntryRow(title="آدرس پروکسی دستی (مثلاً socks5h://127.0.0.1:10808)")
        self._manual_proxy_row.set_text(self.config.manual_proxy_url)
        self._manual_proxy_row.set_sensitive(self.config.proxy_mode == "manual")

        def on_proxy_mode_changed(r: Adw.ComboRow, _p) -> None:
            mode = proxy_codes[r.get_selected()]
            self._manual_proxy_row.set_sensitive(mode == "manual")
            self._set_cfg("proxy_mode", mode)
            self._refresh_proxy_status()

        def on_manual_proxy_changed(r: Adw.EntryRow) -> None:
            self._set_cfg("manual_proxy_url", r.get_text().strip())
            self._refresh_proxy_status()

        proxy_row.connect("notify::selected", on_proxy_mode_changed)
        self._manual_proxy_row.connect("changed", on_manual_proxy_changed)
        net_group.add(proxy_row)
        net_group.add(self._manual_proxy_row)

        self._proxy_status_row = Adw.ActionRow(title="وضعیت پروکسی فعلی", subtitle="")
        test_btn = Gtk.Button(label="تست اتصال و ترجمه")
        test_btn.add_css_class("suggested-action")
        test_btn.set_valign(Gtk.Align.CENTER)
        test_btn.connect("clicked", self._run_connection_test)
        self._proxy_status_row.add_suffix(test_btn)
        net_group.add(self._proxy_status_row)

        self._test_result_row = Adw.ActionRow(title="نتیجه تست", subtitle="برای بررسی اتصال دکمه تست را بزنید.")
        net_group.add(self._test_result_row)

        page.add(net_group)
        return page

    def _build_history_page(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_margin_top(12)
        outer.set_margin_bottom(12)
        outer.set_margin_start(14)
        outer.set_margin_end(14)

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._hist_search = Gtk.SearchEntry()
        self._hist_search.set_placeholder_text("جستجو در تاریخچه ترجمه‌ها...")
        self._hist_search.set_hexpand(True)
        self._hist_search.connect("search-changed", lambda _e: self._refresh_history())
        top_bar.append(self._hist_search)

        clear_btn = Gtk.Button(label="پاک کردن همه")
        clear_btn.add_css_class("destructive-action")
        clear_btn.connect("clicked", self._clear_history)
        top_bar.append(clear_btn)
        outer.append(top_bar)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self._hist_list = Gtk.ListBox()
        self._hist_list.add_css_class("boxed-list")
        self._hist_list.set_selection_mode(Gtk.SelectionMode.NONE)
        scroll.set_child(self._hist_list)
        outer.append(scroll)
        return outer

    def _set_cfg(self, key: str, value: object) -> None:
        setattr(self.config, key, value)
        self._notify_updated()

    def _on_autostart_toggled(self, row: Adw.SwitchRow, _p) -> None:
        enabled = row.get_active()
        self.config.autostart = enabled
        sync_autostart_preference(enabled)
        self._notify_updated()

    def _on_autoclose_toggled(self, row: Adw.SwitchRow, _p) -> None:
        self.config.auto_close_unpinned = row.get_active()
        self._notify_updated()

    def _on_watch_toggled(self, row: Adw.SwitchRow, _p) -> None:
        self.config.clipboard_watch = row.get_active()
        self._notify_updated()

    def _prompt_shortcut(self, which: str) -> None:
        title = (
            "کلید میانبر جدید برای «ترجمه متن انتخاب‌شده»"
            if which == "translate"
            else "کلید میانبر جدید برای «اسکرین‌شات OCR»"
        )

        def on_captured(accel: str) -> None:
            if which == "translate":
                self.config.shortcut_translate = accel
            else:
                self.config.shortcut_ocr = accel
            apply_gnome_shortcuts(self.config.shortcut_translate, self.config.shortcut_ocr)
            self.config.shortcuts_initialized = True
            self._notify_updated()
            self._refresh_shortcut_badges()

        dlg = ShortcutCaptureDialog(self, title, on_captured)
        dlg.present()

    def _reset_shortcuts(self, _btn: Gtk.Button) -> None:
        self.config.shortcut_translate = "<Super><Shift>t"
        self.config.shortcut_ocr = "<Super><Shift>o"
        apply_gnome_shortcuts(self.config.shortcut_translate, self.config.shortcut_ocr)
        self.config.shortcuts_initialized = True
        self._notify_updated()
        self._refresh_shortcut_badges()

    def _refresh_shortcut_badges(self) -> None:
        status = get_shortcut_status(self.config)
        self._tr_badge.set_text(format_accelerator_persian(status.translate_binding))
        self._ocr_badge.set_text(format_accelerator_persian(status.ocr_binding))

        self._sc_status_lbl.remove_css_class("vazheyar-pill-success")
        self._sc_status_lbl.remove_css_class("vazheyar-pill-warn")
        if not status.supported:
            self._sc_status_lbl.set_text("محیط غیرگنوم (فراخوانی مستقیم CLI)")
            self._sc_status_lbl.add_css_class("vazheyar-pill-warn")
        elif status.translate_registered and status.ocr_registered:
            self._sc_status_lbl.set_text("ثبت‌شده در گنوم ✓")
            self._sc_status_lbl.add_css_class("vazheyar-pill-success")
        else:
            self._sc_status_lbl.set_text("نیاز به ثبت مجدد")
            self._sc_status_lbl.add_css_class("vazheyar-pill-warn")

    def _refresh_proxy_status(self) -> None:
        self._proxy_status_row.set_subtitle(describe_active_proxy(self.config))

    def _run_connection_test(self, btn: Gtk.Button) -> None:
        btn.set_sensitive(False)
        self._test_result_row.set_subtitle("در حال برقراری ارتباط با موتور ترجمه...")

        def worker() -> None:
            t0 = time.monotonic()
            try:
                res = self.translator.translate(
                    "Hello world",
                    self.config,
                    source_lang="en",
                    target_lang="fa",
                    bypass_cache=True,
                )
                ms = round((time.monotonic() - t0) * 1000)
                msg = f"موفق ({ms} میلی‌ثانیه • {res.engine_label}): «{res.translated_text}»"
            except Exception as exc:
                msg = f"ناموفق: {exc}"

            def done() -> bool:
                self._test_result_row.set_subtitle(msg)
                btn.set_sensitive(True)
                return False

            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_history(self) -> None:
        while (row := self._hist_list.get_row_at_index(0)) is not None:
            self._hist_list.remove(row)

        query = self._hist_search.get_text() if hasattr(self, "_hist_search") else ""
        items = self.history.list_recent(limit=80, query=query)
        if not items:
            empty = Adw.ActionRow(title="تاریخچه‌ای یافت نشد", subtitle="ترجمه‌های شما به‌صورت خودکار اینجا ذخیره می‌شوند.")
            self._hist_list.append(empty)
            return

        for item in items:
            src_preview = item["source_text"].replace("\n", " ")[:75]
            tgt_preview = item["translated_text"].replace("\n", " ")[:95]
            ts_str = datetime.datetime.fromtimestamp(item["created_at"]).strftime("%Y-%m-%d %H:%M")
            s_lang = LANG_LABELS.get(item["src_lang"], item["src_lang"])
            t_lang = LANG_LABELS.get(item["tgt_lang"], item["tgt_lang"])

            row = Adw.ActionRow(
                title=tgt_preview,
                subtitle=f"{src_preview}  •  {s_lang} ← {t_lang}  •  {ts_str}",
            )
            row.set_activatable(True)
            row.connect("activated", lambda _r, txt=item["source_text"]: self._open_history_item(txt))

            copy_btn = Gtk.Button(icon_name="edit-copy-symbolic")
            copy_btn.add_css_class("flat")
            copy_btn.set_valign(Gtk.Align.CENTER)
            copy_btn.set_tooltip_text("کپی ترجمه")
            copy_btn.connect(
                "clicked",
                lambda _b, txt=item["translated_text"]: self.clipboard_tracker.copy_text(
                    self.get_display() or Gdk.Display.get_default(), txt
                ),
            )

            del_btn = Gtk.Button(icon_name="user-trash-symbolic")
            del_btn.add_css_class("flat")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.set_tooltip_text("حذف")
            del_btn.connect("clicked", lambda _b, item_id=item["id"]: self._delete_history_item(item_id))

            row.add_suffix(copy_btn)
            row.add_suffix(del_btn)
            self._hist_list.append(row)

    def _open_history_item(self, source_text: str) -> None:
        if self._on_open_in_translator is not None:
            self._on_open_in_translator(source_text)

    def _delete_history_item(self, item_id: int) -> None:
        self.history.delete(item_id)
        self._refresh_history()

    def _clear_history(self, _btn: Gtk.Button) -> None:
        self.history.clear()
        self._refresh_history()
