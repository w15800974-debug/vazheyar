"""Sleek floating dark-mode RTL quick translator window for GNOME 50 Wayland."""

from __future__ import annotations

import threading
import time
from typing import Callable

from gi.repository import Adw, Gdk, GLib, Gtk

from ..clipboard import ClipboardTracker, read_selection_or_clipboard_async
from ..config import AppConfig, HistoryStore, TranslationCache
from ..translator import (
    LANG_LABELS,
    TranslationResult,
    TranslatorService,
    detect_script_lang,
    resolve_lang_pair,
)
from .style import apply_app_theme, apply_text_direction

LANG_DROPDOWN_CODES = ["auto", "en", "fa"]
SRC_DROPDOWN_LABELS = ["تشخیص خودکار", "انگلیسی", "فارسی"]
TGT_DROPDOWN_LABELS = ["هدف خودکار", "انگلیسی", "فارسی"]


class FloatingTranslatorWindow(Adw.Window):
    """Floating translation popup supporting selection capture, OCR results, pin, watch & manual input."""

    def __init__(
        self,
        application: Gtk.Application | None,
        config: AppConfig,
        translator: TranslatorService,
        history: HistoryStore,
        clipboard_tracker: ClipboardTracker,
        on_trigger_ocr: Callable[[], None] | None = None,
        on_open_settings: Callable[[Gtk.Window | None], None] | None = None,
        on_watch_toggled: Callable[[bool], None] | None = None,
        on_pin_changed: Callable[[bool], None] | None = None,
        initial_text: str = "",
        mode_tag: str = "manual",
        capture_on_focus: bool = False,
        startup_token: str = "",
    ) -> None:
        super().__init__(application=application)
        apply_app_theme()

        self.config = config
        self.translator = translator
        self.history = history
        self.clipboard_tracker = clipboard_tracker
        self._on_trigger_ocr = on_trigger_ocr
        self._on_open_settings = on_open_settings
        self._on_watch_toggled = on_watch_toggled
        self._on_pin_changed = on_pin_changed

        self._mode_tag = mode_tag
        self._capture_on_focus = capture_on_focus
        self._capture_done = not capture_on_focus
        self._pinned = False
        self._settings_open = False
        self._closing = False
        self._created_ts = time.monotonic()

        self._req_counter = 0
        self._debounce_timer = 0
        self._copy_reset_timer = 0
        self._blur_timer = 0
        self._programmatic_text_edit = False
        self._last_watched_clip = ""
        self._last_result: TranslationResult | None = None
        self._clip_handler_id = 0

        self.set_title("واژه‌یار — مترجم سریع")
        self.set_default_size(max(380, config.popup_width), max(300, config.popup_height))
        self.set_resizable(True)
        self.add_css_class("vazheyar-window")
        if startup_token:
            try:
                self.set_startup_id(startup_token)
            except Exception:
                pass

        self._build_ui()
        self._bind_events()

        if initial_text.strip():
            self.set_source_and_translate(initial_text, mode=mode_tag)
        elif capture_on_focus:
            self._set_status("در حال خواندن متن انتخاب‌شده...", spinning=True)

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_content(root)

        # Header Bar (RTL aware)
        header = Adw.HeaderBar()
        header.add_css_class("vazheyar-header")
        header.set_show_end_title_buttons(True)
        header.set_show_start_title_buttons(False)

        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_lbl = Gtk.Label(label="واژه‌یار")
        title_lbl.add_css_class("vazheyar-brand")
        title_box.append(title_lbl)

        self._mode_badge = Gtk.Label(label="")
        self._mode_badge.add_css_class("vazheyar-pill")
        self._mode_badge.set_visible(False)
        title_box.append(self._mode_badge)
        if self._mode_tag == "ocr":
            self._mode_badge.set_text("OCR زنده")
            self._mode_badge.set_visible(True)
        elif self._mode_tag == "selection":
            self._mode_badge.set_text("متن انتخابی")
            self._mode_badge.set_visible(True)

        header.set_title_widget(title_box)

        # Action buttons in header
        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

        self._ocr_btn = Gtk.Button(icon_name="applets-screenshooter-symbolic")
        self._ocr_btn.add_css_class("flat")
        self._ocr_btn.add_css_class("vazheyar-icon-btn")
        self._ocr_btn.set_tooltip_text("ترجمه محدوده صفحه (OCR)")
        self._ocr_btn.connect("clicked", self._handle_ocr_clicked)
        actions_box.append(self._ocr_btn)

        self._watch_btn = Gtk.ToggleButton(icon_name="edit-paste-symbolic")
        self._watch_btn.add_css_class("flat")
        self._watch_btn.add_css_class("vazheyar-icon-btn")
        self._watch_btn.add_css_class("vazheyar-active-toggle")
        self._watch_btn.set_tooltip_text("شنود خودکار کلیپ‌بورد")
        self._watch_btn.set_active(self.config.clipboard_watch)
        self._watch_btn.connect("toggled", self._handle_watch_toggled)
        actions_box.append(self._watch_btn)

        self._pin_btn = Gtk.ToggleButton(icon_name="view-pin-symbolic")
        self._pin_btn.add_css_class("flat")
        self._pin_btn.add_css_class("vazheyar-icon-btn")
        self._pin_btn.add_css_class("vazheyar-active-toggle")
        self._pin_btn.set_tooltip_text("پین کردن پنجره (عدم بستن خودکار)")
        self._pin_btn.connect("toggled", self._handle_pin_toggled)
        actions_box.append(self._pin_btn)

        self._settings_btn = Gtk.Button(icon_name="preferences-system-symbolic")
        self._settings_btn.add_css_class("flat")
        self._settings_btn.add_css_class("vazheyar-icon-btn")
        self._settings_btn.set_tooltip_text("تنظیمات و میانبرها")
        self._settings_btn.connect("clicked", self._handle_settings_clicked)
        actions_box.append(self._settings_btn)

        header.pack_start(actions_box)
        root.append(header)

        # Main scrollable body
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_margin_top(10)
        body.set_margin_bottom(12)
        body.set_margin_start(12)
        body.set_margin_end(12)
        body.set_vexpand(True)
        root.append(body)

        # Language Bar
        lang_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._src_dropdown = Gtk.DropDown.new_from_strings(SRC_DROPDOWN_LABELS)
        self._src_dropdown.set_selected(self._code_to_idx(self.config.source_lang))
        self._src_dropdown.connect("notify::selected", self._on_lang_changed)

        self._swap_btn = Gtk.Button(icon_name="object-flip-horizontal-symbolic")
        self._swap_btn.add_css_class("flat")
        self._swap_btn.add_css_class("vazheyar-icon-btn")
        self._swap_btn.set_tooltip_text("جابه‌جایی زبان مبدأ و مقصد")
        self._swap_btn.connect("clicked", self._handle_swap_clicked)

        self._tgt_dropdown = Gtk.DropDown.new_from_strings(TGT_DROPDOWN_LABELS)
        self._tgt_dropdown.set_selected(self._code_to_idx(self.config.target_lang))
        self._tgt_dropdown.connect("notify::selected", self._on_lang_changed)

        self._detected_pill = Gtk.Label(label="خودکار")
        self._detected_pill.add_css_class("vazheyar-pill")
        self._detected_pill.set_hexpand(True)
        self._detected_pill.set_halign(Gtk.Align.END)

        lang_bar.append(self._src_dropdown)
        lang_bar.append(self._swap_btn)
        lang_bar.append(self._tgt_dropdown)
        lang_bar.append(self._detected_pill)
        body.append(lang_bar)

        # Source Card
        src_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        src_card.add_css_class("vazheyar-card")

        src_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        src_lbl = Gtk.Label(label="متن مبدأ")
        src_lbl.add_css_class("vazheyar-muted")
        src_lbl.set_hexpand(True)
        src_lbl.set_xalign(1.0)
        src_top.append(src_lbl)

        self._char_count_lbl = Gtk.Label(label="")
        self._char_count_lbl.add_css_class("vazheyar-muted")
        src_top.append(self._char_count_lbl)

        self._paste_btn = Gtk.Button(icon_name="edit-paste-symbolic")
        self._paste_btn.add_css_class("flat")
        self._paste_btn.add_css_class("vazheyar-icon-btn")
        self._paste_btn.set_tooltip_text("چسباندن از کلیپ‌بورد و ترجمه")
        self._paste_btn.connect("clicked", self._handle_paste_clicked)
        src_top.append(self._paste_btn)

        self._clear_btn = Gtk.Button(icon_name="edit-clear-symbolic")
        self._clear_btn.add_css_class("flat")
        self._clear_btn.add_css_class("vazheyar-icon-btn")
        self._clear_btn.set_tooltip_text("پاک کردن متن")
        self._clear_btn.connect("clicked", self._handle_clear_clicked)
        src_top.append(self._clear_btn)

        self._run_btn = Gtk.Button(label="ترجمه")
        self._run_btn.add_css_class("suggested-action")
        self._run_btn.connect("clicked", lambda _b: self._trigger_translate_now(mode="manual"))
        src_top.append(self._run_btn)

        src_card.append(src_top)

        src_scroll = Gtk.ScrolledWindow()
        src_scroll.set_min_content_height(78)
        src_scroll.set_max_content_height(150)
        src_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self._src_view = Gtk.TextView()
        self._src_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._src_view.add_css_class("vazheyar-textview")
        self._src_buffer = self._src_view.get_buffer()
        self._src_buffer.connect("changed", self._on_source_buffer_changed)
        apply_text_direction(self._src_view, "", default_rtl=False)
        src_scroll.set_child(self._src_view)
        src_card.append(src_scroll)
        body.append(src_card)

        # Output Card
        out_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        out_card.add_css_class("vazheyar-card-output")
        out_card.set_vexpand(True)

        out_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        out_lbl = Gtk.Label(label="ترجمه")
        out_lbl.add_css_class("vazheyar-muted")
        out_top.append(out_lbl)

        self._spinner = Gtk.Spinner()
        self._spinner.set_visible(False)
        out_top.append(self._spinner)

        self._status_lbl = Gtk.Label(label="آماده")
        self._status_lbl.add_css_class("vazheyar-muted")
        self._status_lbl.set_hexpand(True)
        self._status_lbl.set_xalign(1.0)
        self._status_lbl.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        out_top.append(self._status_lbl)

        self._copy_btn = Gtk.Button()
        copy_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        copy_content.append(Gtk.Image.new_from_icon_name("edit-copy-symbolic"))
        self._copy_lbl = Gtk.Label(label="کپی")
        copy_content.append(self._copy_lbl)
        self._copy_btn.set_child(copy_content)
        self._copy_btn.add_css_class("flat")
        self._copy_btn.set_tooltip_text("کپی ترجمه در کلیپ‌بورد")
        self._copy_btn.connect("clicked", self._handle_copy_clicked)
        out_top.append(self._copy_btn)
        out_card.append(out_top)

        # Error / notice bar (hidden normally)
        self._error_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._error_box.add_css_class("vazheyar-error-box")
        self._error_box.set_visible(False)
        self._error_lbl = Gtk.Label(label="")
        self._error_lbl.set_wrap(True)
        self._error_lbl.set_hexpand(True)
        self._error_lbl.set_xalign(1.0)
        self._retry_btn = Gtk.Button(label="تلاش مجدد")
        self._retry_btn.connect("clicked", lambda _b: self._trigger_translate_now(bypass_cache=True))
        self._error_box.append(self._error_lbl)
        self._error_box.append(self._retry_btn)
        out_card.append(self._error_box)

        out_scroll = Gtk.ScrolledWindow()
        out_scroll.set_min_content_height(100)
        out_scroll.set_vexpand(True)
        out_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        out_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._out_view = Gtk.TextView()
        self._out_view.set_editable(False)
        self._out_view.set_cursor_visible(False)
        self._out_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._out_view.add_css_class("vazheyar-textview-output")
        self._out_buffer = self._out_view.get_buffer()
        apply_text_direction(self._out_view, "", default_rtl=True)
        out_inner.append(self._out_view)

        self._phonetic_lbl = Gtk.Label(label="")
        self._phonetic_lbl.add_css_class("vazheyar-phonetic")
        self._phonetic_lbl.set_selectable(True)
        self._phonetic_lbl.set_wrap(True)
        self._phonetic_lbl.set_xalign(0.0)
        self._phonetic_lbl.set_direction(Gtk.TextDirection.LTR)
        self._phonetic_lbl.set_visible(False)
        out_inner.append(self._phonetic_lbl)

        self._dict_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._dict_box.add_css_class("vazheyar-dict-box")
        self._dict_box.set_visible(False)
        out_inner.append(self._dict_box)

        out_scroll.set_child(out_inner)
        out_card.append(out_scroll)
        body.append(out_card)

    def _bind_events(self) -> None:
        key_ctrl = Gtk.EventControllerKey.new()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

        self.connect("notify::is-active", self._on_active_changed)
        self.connect("close-request", self._on_close_request)

        if self.config.clipboard_watch:
            self._attach_clipboard_watch()

        if self._capture_on_focus:
            GLib.timeout_add(240, self._fallback_capture_if_needed)

    def _attach_clipboard_watch(self) -> None:
        display = self.get_display() or Gdk.Display.get_default()
        if display is None or self._clip_handler_id:
            return
        try:
            clip = display.get_clipboard()
            self._clip_handler_id = clip.connect("changed", self._on_system_clipboard_changed)
        except Exception:
            pass

    def _detach_clipboard_watch(self) -> None:
        if not self._clip_handler_id:
            return
        display = self.get_display() or Gdk.Display.get_default()
        if display is not None:
            try:
                display.get_clipboard().disconnect(self._clip_handler_id)
            except Exception:
                pass
        self._clip_handler_id = 0

    def _on_system_clipboard_changed(self, _clip: Gdk.Clipboard) -> None:
        if not self.config.clipboard_watch or self._closing:
            return
        self._read_clipboard_if_watch_new()

    def _read_clipboard_if_watch_new(self) -> None:
        display = self.get_display() or Gdk.Display.get_default()

        def on_read(text: str, _kind: str) -> None:
            if not text or self._closing:
                return
            if self.clipboard_tracker.is_internal_echo(text):
                return
            if text == self._last_watched_clip or text == self.get_source_text():
                return
            self._last_watched_clip = text
            self.set_source_and_translate(text, mode="clipboard")

        read_selection_or_clipboard_async(display, on_read, prefer_primary=False)

    def _on_active_changed(self, *_args) -> None:
        active = self.is_active()
        if active:
            if self._blur_timer:
                GLib.source_remove(self._blur_timer)
                self._blur_timer = 0
            if self._capture_on_focus and not self._capture_done:
                self._perform_selection_capture()
            elif self.config.clipboard_watch:
                self._read_clipboard_if_watch_new()
        else:
            if (
                not self._pinned
                and self.config.auto_close_unpinned
                and not self._settings_open
                and self._capture_done
                and (time.monotonic() - self._created_ts) > 0.55
            ):
                if self._blur_timer:
                    GLib.source_remove(self._blur_timer)
                self._blur_timer = GLib.timeout_add(140, self._close_if_still_inactive)

    def _close_if_still_inactive(self) -> bool:
        self._blur_timer = 0
        if not self.is_active() and not self._pinned and not self._settings_open and not self._closing:
            self.close()
        return False

    def _fallback_capture_if_needed(self) -> bool:
        if not self._capture_done and not self._closing:
            self._perform_selection_capture()
        return False

    def _perform_selection_capture(self) -> None:
        if self._capture_done:
            return
        self._capture_done = True
        display = self.get_display() or Gdk.Display.get_default()

        def on_captured(text: str, source_kind: str) -> None:
            if self._closing:
                return
            if text:
                self._mode_tag = "selection" if source_kind == "primary" else "clipboard"
                self._mode_badge.set_text("متن انتخابی" if source_kind == "primary" else "کلیپ‌بورد")
                self._mode_badge.set_visible(True)
                self.set_source_and_translate(text, mode=self._mode_tag)
            else:
                self._set_status("متن انتخاب‌شده یا کلیپ‌بوردی یافت نشد — می‌توانید متن را بنویسید یا Paste کنید.", spinning=False)
                self._src_view.grab_focus()

        read_selection_or_clipboard_async(display, on_captured, prefer_primary=True)

    def _on_key_pressed(self, _ctrl, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        if keyval == Gdk.KEY_Escape and not self._pinned:
            self.close()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and (state & Gdk.ModifierType.CONTROL_MASK):
            self._trigger_translate_now(mode="manual")
            return True
        return False

    def _on_close_request(self, *_args) -> bool:
        self._closing = True
        if self._debounce_timer:
            GLib.source_remove(self._debounce_timer)
            self._debounce_timer = 0
        if self._blur_timer:
            GLib.source_remove(self._blur_timer)
            self._blur_timer = 0
        self._detach_clipboard_watch()
        w, h = self.get_default_size()
        cur_w = self.get_width() or w
        cur_h = self.get_height() or h
        if cur_w >= 340 and cur_h >= 260:
            self.config.popup_width = cur_w
            self.config.popup_height = cur_h
            self.config.save()
        return False

    @staticmethod
    def _code_to_idx(code: str) -> int:
        try:
            return LANG_DROPDOWN_CODES.index(code)
        except ValueError:
            return 0

    def _get_selected_langs(self) -> tuple[str, str]:
        src = LANG_DROPDOWN_CODES[self._src_dropdown.get_selected()]
        tgt = LANG_DROPDOWN_CODES[self._tgt_dropdown.get_selected()]
        return src, tgt

    def _on_lang_changed(self, *_args) -> None:
        src, tgt = self._get_selected_langs()
        self.config.source_lang = src
        self.config.target_lang = tgt
        self.config.save()
        if self.get_source_text().strip():
            self._trigger_translate_now(mode="manual")

    def _handle_swap_clicked(self, _btn: Gtk.Button) -> None:
        src, tgt = self._get_selected_langs()
        current_text = self.get_source_text().strip()
        if src == "auto" and tgt == "auto":
            detected = detect_script_lang(current_text) if current_text else "en"
            new_src = "fa" if detected == "en" else "en"
            new_tgt = "en" if new_src == "fa" else "fa"
        else:
            eff_src, eff_tgt = resolve_lang_pair(current_text or "hello", src, tgt)
            new_src = eff_tgt
            new_tgt = eff_src if eff_src != "auto" else ("en" if eff_tgt == "fa" else "fa")

        self._src_dropdown.set_selected(self._code_to_idx(new_src))
        self._tgt_dropdown.set_selected(self._code_to_idx(new_tgt))
        if self._last_result and self._last_result.translated_text.strip():
            self.set_source_and_translate(self._last_result.translated_text, mode="manual")

    def _handle_pin_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._pinned = btn.get_active()
        if self._pinned:
            self._mode_badge.set_text("پین شده")
            self._mode_badge.set_visible(True)
        else:
            self._mode_badge.set_visible(False)
        if self._on_pin_changed is not None:
            self._on_pin_changed(self._pinned)

    def _handle_watch_toggled(self, btn: Gtk.ToggleButton) -> None:
        enabled = btn.get_active()
        self.config.clipboard_watch = enabled
        self.config.save()
        if enabled:
            self._attach_clipboard_watch()
            self._set_status("شنود کلیپ‌بورد فعال شد", spinning=False)
        else:
            self._detach_clipboard_watch()
            self._set_status("شنود کلیپ‌بورد غیرفعال شد", spinning=False)
        if self._on_watch_toggled is not None:
            self._on_watch_toggled(enabled)

    def _handle_ocr_clicked(self, _btn: Gtk.Button) -> None:
        if self._on_trigger_ocr is None:
            return
        app = self.get_application()
        if app is not None:
            app.hold()
        self.close()

        def run_ocr_and_release() -> bool:
            try:
                self._on_trigger_ocr()
            finally:
                if app is not None:
                    app.release()
            return False

        GLib.timeout_add(160, run_ocr_and_release)

    def _handle_settings_clicked(self, _btn: Gtk.Button) -> None:
        if self._on_open_settings is not None:
            self._settings_open = True
            self._on_open_settings(self)

    def notify_settings_closed(self) -> None:
        self._settings_open = False
        self._watch_btn.set_active(self.config.clipboard_watch)

    def _handle_paste_clicked(self, _btn: Gtk.Button) -> None:
        display = self.get_display() or Gdk.Display.get_default()
        read_selection_or_clipboard_async(
            display,
            lambda txt, _k: self.set_source_and_translate(txt, mode="clipboard") if txt else None,
            prefer_primary=False,
        )

    def _handle_clear_clicked(self, _btn: Gtk.Button) -> None:
        self._programmatic_text_edit = True
        self._src_buffer.set_text("")
        self._programmatic_text_edit = False
        self._out_buffer.set_text("")
        self._phonetic_lbl.set_visible(False)
        self._dict_box.set_visible(False)
        self._error_box.set_visible(False)
        self._last_result = None
        self._set_status("آماده", spinning=False)
        self._src_view.grab_focus()

    def _handle_copy_clicked(self, _btn: Gtk.Button) -> None:
        if not self._last_result or not self._last_result.translated_text.strip():
            return
        text = self._last_result.translated_text.strip()
        self.clipboard_tracker.copy_text(self.get_display() or Gdk.Display.get_default(), text)
        self._copy_lbl.set_text("کپی شد ✓")
        self._copy_btn.add_css_class("vazheyar-copy-done")
        if self._copy_reset_timer:
            GLib.source_remove(self._copy_reset_timer)
        self._copy_reset_timer = GLib.timeout_add(1600, self._reset_copy_button)

    def _reset_copy_button(self) -> bool:
        self._copy_reset_timer = 0
        self._copy_lbl.set_text("کپی")
        self._copy_btn.remove_css_class("vazheyar-copy-done")
        return False

    def get_source_text(self) -> str:
        start, end = self._src_buffer.get_bounds()
        return self._src_buffer.get_text(start, end, True)

    def set_source_and_translate(self, text: str, mode: str = "manual") -> None:
        cleaned = text.strip()
        self._mode_tag = mode
        self._programmatic_text_edit = True
        self._src_buffer.set_text(cleaned)
        self._programmatic_text_edit = False
        apply_text_direction(self._src_view, cleaned, default_rtl=False)
        self._char_count_lbl.set_text(f"{len(cleaned)} نویسه" if cleaned else "")
        if cleaned:
            self._trigger_translate_now(mode=mode)

    def show_ocr_empty_notice(self) -> None:
        self._mode_badge.set_text("OCR زنده")
        self._mode_badge.set_visible(True)
        self._set_status("متنی در محدوده انتخابی تشخیص داده نشد.", spinning=False)
        self._error_lbl.set_text("متنی در ناحیه اسکرین‌شات پیدا نشد. لطفاً کادر واضح‌تری اطراف متن بکشید.")
        self._error_box.set_visible(True)

    def _on_source_buffer_changed(self, _buf: Gtk.TextBuffer) -> None:
        text = self.get_source_text()
        apply_text_direction(self._src_view, text, default_rtl=False)
        self._char_count_lbl.set_text(f"{len(text.strip())} نویسه" if text.strip() else "")
        if self._programmatic_text_edit:
            return
        if self._debounce_timer:
            GLib.source_remove(self._debounce_timer)
            self._debounce_timer = 0
        if text.strip():
            self._debounce_timer = GLib.timeout_add(480, self._on_debounce_fire)

    def _on_debounce_fire(self) -> bool:
        self._debounce_timer = 0
        self._trigger_translate_now(mode="manual")
        return False

    def _set_status(self, message: str, spinning: bool = False) -> None:
        self._status_lbl.set_text(message)
        self._spinner.set_visible(spinning)
        if spinning:
            self._spinner.start()
        else:
            self._spinner.stop()

    def _trigger_translate_now(self, mode: str | None = None, bypass_cache: bool = False) -> None:
        text = self.get_source_text().strip()
        if not text:
            return
        if mode is not None:
            self._mode_tag = mode

        src_pref, tgt_pref = self._get_selected_langs()
        self._req_counter += 1
        req_id = self._req_counter
        self._error_box.set_visible(False)
        self._set_status("در حال ترجمه...", spinning=True)

        def worker() -> None:
            try:
                result = self.translator.translate(
                    text,
                    self.config,
                    source_lang=src_pref,
                    target_lang=tgt_pref,
                    bypass_cache=bypass_cache,
                )
                if self._mode_tag != "clipboard" or len(text) >= 2:
                    self.history.add(
                        source_text=result.source_text,
                        translated_text=result.translated_text,
                        src_lang=result.detected_source,
                        tgt_lang=result.target_lang,
                        engine=result.engine_label,
                        mode=self._mode_tag,
                    )
                GLib.idle_add(self._on_translate_success, req_id, result)
            except Exception as exc:
                GLib.idle_add(self._on_translate_error, req_id, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_translate_success(self, req_id: int, result: TranslationResult) -> bool:
        if req_id != self._req_counter or self._closing:
            return False
        self._last_result = result
        self._error_box.set_visible(False)
        self._out_buffer.set_text(result.translated_text)
        apply_text_direction(self._out_view, result.translated_text, default_rtl=(result.target_lang == "fa"))

        src_lbl = LANG_LABELS.get(result.detected_source, result.detected_source.upper())
        tgt_lbl = LANG_LABELS.get(result.target_lang, result.target_lang.upper())
        self._detected_pill.set_text(f"{src_lbl} ← {tgt_lbl}")
        cache_note = " (حافظه)" if result.from_cache else ""
        self._set_status(f"{result.engine_label}{cache_note}", spinning=False)

        if result.phonetic:
            self._phonetic_lbl.set_text(f"/{result.phonetic}/")
            self._phonetic_lbl.set_visible(True)
        else:
            self._phonetic_lbl.set_visible(False)

        self._render_dictionary(result)
        return False

    def _render_dictionary(self, result: TranslationResult) -> None:
        child = self._dict_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._dict_box.remove(child)
            child = nxt

        if not result.dictionary:
            self._dict_box.set_visible(False)
            return

        for entry in result.dictionary[:4]:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            pos_lbl = Gtk.Label(label=entry.pos or "معنی")
            pos_lbl.add_css_class("vazheyar-dict-pos")
            pos_lbl.set_valign(Gtk.Align.START)

            terms_lbl = Gtk.Label(label="، ".join(entry.terms))
            terms_lbl.add_css_class("vazheyar-dict-terms")
            terms_lbl.set_wrap(True)
            terms_lbl.set_selectable(True)
            terms_lbl.set_hexpand(True)
            apply_text_direction(terms_lbl, " ".join(entry.terms), default_rtl=True)

            row.append(pos_lbl)
            row.append(terms_lbl)
            self._dict_box.append(row)

        self._dict_box.set_visible(True)

    def _on_translate_error(self, req_id: int, error_msg: str) -> bool:
        if req_id != self._req_counter or self._closing:
            return False
        self._set_status("خطا در ترجمه", spinning=False)
        self._error_lbl.set_text(error_msg)
        self._error_box.set_visible(True)
        return False
