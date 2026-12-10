"""Fullscreen multi-monitor HiDPI-aware Wayland region selector overlay for live OCR."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import cairo
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
from PIL import Image


@dataclass
class _MonitorSlice:
    monitor: Gdk.Monitor
    image: Image.Image
    pixbuf: GdkPixbuf.Pixbuf


def _pil_to_pixbuf(img: Image.Image) -> GdkPixbuf.Pixbuf:
    rgb = img.convert("RGB")
    w, h = rgb.size
    data = GLib.Bytes.new(rgb.tobytes())
    return GdkPixbuf.Pixbuf.new_from_bytes(
        data,
        GdkPixbuf.Colorspace.RGB,
        False,
        8,
        w,
        h,
        w * 3,
    )


def _compute_monitor_slices(screenshot: Image.Image, display: Gdk.Display) -> list[_MonitorSlice]:
    """Map full portal screenshot pixels accurately onto each Gdk.Monitor logical rectangle."""
    monitors_model = display.get_monitors()
    monitors: list[Gdk.Monitor] = [
        monitors_model.get_item(i)
        for i in range(monitors_model.get_n_items())
        if monitors_model.get_item(i) is not None
    ]
    if not monitors:
        return []

    geoms = [m.get_geometry() for m in monitors]
    min_x = min(g.x for g in geoms)
    min_y = min(g.y for g in geoms)
    max_x = max(g.x + g.width for g in geoms)
    max_y = max(g.y + g.height for g in geoms)

    logical_w = max(1, max_x - min_x)
    logical_h = max(1, max_y - min_y)
    img_w, img_h = screenshot.size
    scale_x = img_w / logical_w
    scale_y = img_h / logical_h

    slices: list[_MonitorSlice] = []
    for mon, g in zip(monitors, geoms):
        left = max(0, min(img_w - 1, round((g.x - min_x) * scale_x)))
        top = max(0, min(img_h - 1, round((g.y - min_y) * scale_y)))
        right = max(left + 1, min(img_w, round((g.x + g.width - min_x) * scale_x)))
        bottom = max(top + 1, min(img_h, round((g.y + g.height - min_y) * scale_y)))
        cropped = screenshot.crop((left, top, right, bottom))
        slices.append(_MonitorSlice(monitor=mon, image=cropped, pixbuf=_pil_to_pixbuf(cropped)))
    return slices


class RegionOverlayController:
    """Presents fullscreen selection overlays across all monitors and returns the cropped PIL Image."""

    def __init__(
        self,
        screenshot: Image.Image,
        on_selected: Callable[[Image.Image], None],
        on_cancelled: Callable[[], None],
    ) -> None:
        self._screenshot = screenshot
        self._on_selected = on_selected
        self._on_cancelled = on_cancelled
        self._windows: list[Gtk.Window] = []
        self._finished = False

    def present(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            self._cancel()
            return

        slices = _compute_monitor_slices(self._screenshot, display)
        if not slices:
            # Fallback single window without monitor binding
            slices = [_MonitorSlice(monitor=None, image=self._screenshot, pixbuf=_pil_to_pixbuf(self._screenshot))]  # type: ignore[arg-type]

        for sl in slices:
            win = self._build_monitor_window(sl)
            self._windows.append(win)
            win.present()
            if sl.monitor is not None:
                win.fullscreen_on_monitor(sl.monitor)
            else:
                win.fullscreen()

    def _close_all(self) -> None:
        for w in self._windows:
            try:
                w.close()
            except Exception:
                pass
        self._windows.clear()

    def _cancel(self) -> None:
        if self._finished:
            return
        self._finished = True
        self._close_all()
        GLib.idle_add(self._on_cancelled)

    def _complete_crop(self, cropped: Image.Image) -> None:
        if self._finished:
            return
        self._finished = True
        self._close_all()
        GLib.idle_add(self._on_selected, cropped)

    def _build_monitor_window(self, sl: _MonitorSlice) -> Gtk.Window:
        win = Gtk.Window()
        win.set_decorated(False)
        win.set_title("انتخاب محدوده برای ترجمه")
        win.set_cursor(Gdk.Cursor.new_from_name("crosshair", None))

        area = Gtk.DrawingArea()
        area.set_hexpand(True)
        area.set_vexpand(True)
        area.set_focusable(True)
        win.set_child(area)

        drag_state = {
            "active": False,
            "start_x": 0.0,
            "start_y": 0.0,
            "cur_x": 0.0,
            "cur_y": 0.0,
            "hover_x": -1.0,
            "hover_y": -1.0,
        }

        def get_rect() -> tuple[float, float, float, float]:
            x0 = min(drag_state["start_x"], drag_state["cur_x"])
            y0 = min(drag_state["start_y"], drag_state["cur_y"])
            x1 = max(drag_state["start_x"], drag_state["cur_x"])
            y1 = max(drag_state["start_y"], drag_state["cur_y"])
            return x0, y0, x1 - x0, y1 - y0

        def on_draw(_area: Gtk.DrawingArea, cr: cairo.Context, width: int, height: int) -> None:
            pix_w = sl.pixbuf.get_width()
            pix_h = sl.pixbuf.get_height()
            sx = width / max(1, pix_w)
            sy = height / max(1, pix_h)

            # Paint full monitor screenshot
            cr.save()
            cr.scale(sx, sy)
            Gdk.cairo_set_source_pixbuf(cr, sl.pixbuf, 0, 0)
            cr.paint()
            cr.restore()

            # Dark scrim outside selection
            cr.save()
            cr.set_source_rgba(0.03, 0.05, 0.09, 0.48)
            cr.paint()
            cr.restore()

            rx, ry, rw, rh = get_rect()
            if drag_state["active"] and rw >= 2 and rh >= 2:
                # Re-paint bright crisp cutout inside selected box
                cr.save()
                cr.rectangle(rx, ry, rw, rh)
                cr.clip()
                cr.scale(sx, sy)
                Gdk.cairo_set_source_pixbuf(cr, sl.pixbuf, 0, 0)
                cr.paint()
                cr.restore()

                # Glowing border
                cr.save()
                cr.set_source_rgba(0.38, 0.65, 0.98, 0.96)
                cr.set_line_width(2.0)
                cr.rectangle(rx + 1, ry + 1, max(0.0, rw - 2), max(0.0, rh - 2))
                cr.stroke()

                # Subtle corner handles
                cr.set_source_rgba(0.95, 0.98, 1.0, 0.95)
                handle = 6.0
                for hx, hy in (
                    (rx, ry),
                    (rx + rw - handle, ry),
                    (rx, ry + rh - handle),
                    (rx + rw - handle, ry + rh - handle),
                ):
                    cr.rectangle(hx, hy, handle, handle)
                cr.fill()

                # Pixel size badge
                dim_text = f"{round(rw)} × {round(rh)}"
                cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
                cr.set_font_size(12)
                ext = cr.text_extents(dim_text)
                bw = ext.width + 18
                bh = 24
                bx = max(8.0, min(width - bw - 8.0, rx))
                by = ry - bh - 6 if ry >= bh + 12 else ry + rh + 6
                cr.set_source_rgba(0.07, 0.09, 0.14, 0.9)
                cr.rectangle(bx, by, bw, bh)
                cr.fill()
                cr.set_source_rgba(0.58, 0.79, 1.0, 1.0)
                cr.move_to(bx + 9, by + 16)
                cr.show_text(dim_text)
                cr.restore()
            elif drag_state["hover_x"] >= 0:
                # Subtle crosshair guide before dragging
                cr.save()
                cr.set_source_rgba(0.55, 0.78, 1.0, 0.25)
                cr.set_line_width(1.0)
                cr.move_to(drag_state["hover_x"], 0)
                cr.line_to(drag_state["hover_x"], height)
                cr.move_to(0, drag_state["hover_y"])
                cr.line_to(width, drag_state["hover_y"])
                cr.stroke()
                cr.restore()

            # Top-center instruction pill
            hint = "کادر را روی متن بکشید  •  Esc برای انصراف"
            cr.save()
            cr.select_font_face("Vazirmatn", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(14)
            ext = cr.text_extents(hint)
            pw = ext.width + 36
            ph = 36
            px = (width - pw) / 2.0
            py = 22.0
            cr.set_source_rgba(0.08, 0.10, 0.15, 0.88)
            self._draw_rounded_rect(cr, px, py, pw, ph, 18)
            cr.fill_preserve()
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.16)
            cr.set_line_width(1.0)
            cr.stroke()
            cr.set_source_rgba(0.95, 0.97, 1.0, 0.96)
            cr.move_to(px + 18, py + 23)
            cr.show_text(hint)
            cr.restore()

        area.set_draw_func(on_draw)

        motion = Gtk.EventControllerMotion.new()

        def on_motion(_ctrl, x: float, y: float) -> None:
            drag_state["hover_x"] = x
            drag_state["hover_y"] = y
            if not drag_state["active"]:
                area.queue_draw()

        motion.connect("motion", on_motion)
        area.add_controller(motion)

        drag = Gtk.GestureDrag.new()
        drag.set_button(1)

        def on_drag_begin(_g, start_x: float, start_y: float) -> None:
            drag_state["active"] = True
            drag_state["start_x"] = start_x
            drag_state["start_y"] = start_y
            drag_state["cur_x"] = start_x
            drag_state["cur_y"] = start_y
            area.queue_draw()

        def on_drag_update(_g, off_x: float, off_y: float) -> None:
            drag_state["cur_x"] = drag_state["start_x"] + off_x
            drag_state["cur_y"] = drag_state["start_y"] + off_y
            area.queue_draw()

        def on_drag_end(_g, off_x: float, off_y: float) -> None:
            drag_state["cur_x"] = drag_state["start_x"] + off_x
            drag_state["cur_y"] = drag_state["start_y"] + off_y
            drag_state["active"] = False
            rx, ry, rw, rh = get_rect()
            if rw < 8 or rh < 8:
                area.queue_draw()
                return

            alloc_w = max(1, area.get_width())
            alloc_h = max(1, area.get_height())
            img_w, img_h = sl.image.size
            x0 = max(0, min(img_w - 1, round(rx * img_w / alloc_w)))
            y0 = max(0, min(img_h - 1, round(ry * img_h / alloc_h)))
            x1 = max(x0 + 1, min(img_w, round((rx + rw) * img_w / alloc_w)))
            y1 = max(y0 + 1, min(img_h, round((ry + rh) * img_h / alloc_h)))
            cropped = sl.image.crop((x0, y0, x1, y1))
            self._complete_crop(cropped)

        drag.connect("drag-begin", on_drag_begin)
        drag.connect("drag-update", on_drag_update)
        drag.connect("drag-end", on_drag_end)
        area.add_controller(drag)

        # Right-click cancels cleanly
        rclick = Gtk.GestureClick.new()
        rclick.set_button(3)
        rclick.connect("pressed", lambda *_args: self._cancel())
        area.add_controller(rclick)

        key_ctrl = Gtk.EventControllerKey.new()

        def on_key(_ctrl, keyval: int, _keycode: int, _state: Gdk.ModifierType) -> bool:
            if keyval == Gdk.KEY_Escape:
                self._cancel()
                return True
            return False

        key_ctrl.connect("key-pressed", on_key)
        win.add_controller(key_ctrl)

        win.connect("close-request", lambda *_args: (self._cancel(), False)[1])
        return win

    @staticmethod
    def _draw_rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
        import math

        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()
