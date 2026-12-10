"""Pure-Python Gio.DBus StatusNotifierItem + com.canonical.dbusmenu for GNOME AppIndicator."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from gi.repository import Gio, GLib

SNI_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
    <property name="AttentionMovieName" type="s" access="read"/>
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="ProvideXdgActivationToken">
      <arg name="token" type="s" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="XAyatanaSecondaryActivate">
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
  </interface>
</node>
"""

DBUSMENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg type="i" name="parentId" direction="in"/>
      <arg type="i" name="recursionDepth" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="u" name="revision" direction="out"/>
      <arg type="(ia{sv}av)" name="layout" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="a(ia{sv})" name="properties" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="name" direction="in"/>
      <arg type="v" name="value" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="eventId" direction="in"/>
      <arg type="v" name="data" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg type="a(isvu)" name="events" direction="in"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" name="id" direction="in"/>
      <arg type="b" name="needUpdate" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="ai" name="updatesNeeded" direction="out"/>
      <arg type="ai" name="idErrors" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg type="a(ia{sv})" name="updatedProps" direction="out"/>
      <arg type="a(ias)" name="removedProps" direction="out"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg type="u" name="revision" direction="out"/>
      <arg type="i" name="parent" direction="out"/>
    </signal>
  </interface>
</node>
"""


def _resolve_icon_theme_dir() -> tuple[str, str, Path | None]:
    """Return `(icon_theme_path, icon_name, svg_file_or_None)`.

    ubuntu-appindicators passes IconThemePath to St.IconTheme.set_search_path(),
    which expects the parent directory containing theme folders (e.g. /usr/share/icons),
    NOT /usr/share/icons/hicolor.
    """
    sys_status = Path("/usr/share/icons/hicolor/scalable/status/vazheyar-symbolic.svg")
    if sys_status.exists():
        return "/usr/share/icons", "vazheyar-symbolic", sys_status
    repo_icons = Path(__file__).resolve().parent.parent.parent / "data" / "icons"
    repo_svg = repo_icons / "hicolor" / "scalable" / "status" / "vazheyar-symbolic.svg"
    if repo_svg.exists():
        return str(repo_icons), "vazheyar-symbolic", repo_svg
    return "/usr/share/icons", "accessories-dictionary-symbolic", None


def _build_icon_pixmap(svg_path: Path | None, size: int = 24) -> list[tuple[int, int, bytes]]:
    """Build SNI ARGB32 network-byte-order IconPixmap fallback from SVG."""
    if svg_path is None or not svg_path.exists():
        return []
    try:
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(svg_path), size, size, True)
        if not pb.get_has_alpha():
            pb = pb.add_alpha(False, 0, 0, 0)
        w = pb.get_width()
        h = pb.get_height()
        stride = pb.get_rowstride()
        raw = pb.get_pixels()
        argb = bytearray(w * h * 4)
        idx = 0
        for y in range(h):
            row_off = y * stride
            for x in range(w):
                p = row_off + x * 4
                r, g, b, a = raw[p], raw[p + 1], raw[p + 2], raw[p + 3]
                argb[idx] = a
                argb[idx + 1] = r
                argb[idx + 2] = g
                argb[idx + 3] = b
                idx += 4
        return [(w, h, bytes(argb))]
    except Exception:
        return []


class StatusNotifierTray:
    """GTK4-safe native tray icon communicating directly with GNOME ubuntu-appindicators."""

    MENU_OPEN_WINDOW = 1
    MENU_TRANSLATE_SELECTION = 2
    MENU_OCR = 3
    MENU_SEP_1 = 4
    MENU_TOGGLE_WATCH = 5
    MENU_SETTINGS = 6
    MENU_SEP_2 = 7
    MENU_QUIT = 8

    def __init__(
        self,
        on_open_window: Callable[[str], None],
        on_translate_selection: Callable[[str], None],
        on_ocr: Callable[[str], None],
        on_toggle_watch: Callable[[], bool],
        on_settings: Callable[[str], None],
        on_quit: Callable[[], None],
        initial_watch: bool = False,
    ) -> None:
        self._on_open_window = on_open_window
        self._on_translate_selection = on_translate_selection
        self._on_ocr = on_ocr
        self._on_toggle_watch = on_toggle_watch
        self._on_settings = on_settings
        self._on_quit = on_quit
        self._watch_enabled = initial_watch
        self._revision = 1
        self._pending_token = ""

        self._icon_theme_path, self._icon_name, svg_path = _resolve_icon_theme_dir()
        self._icon_pixmap = _build_icon_pixmap(svg_path, size=24)
        self._sni_info = Gio.DBusNodeInfo.new_for_xml(SNI_XML)
        self._menu_info = Gio.DBusNodeInfo.new_for_xml(DBUSMENU_XML)

        self._bus_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
        self._conn: Gio.DBusConnection | None = None
        self._owner_id = 0
        self._watch_id = 0
        self._sni_reg_id = 0
        self._menu_reg_id = 0

    def start(self) -> None:
        self._owner_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            self._bus_name,
            Gio.BusNameOwnerFlags.NONE,
            self._on_bus_acquired,
            self._on_name_acquired,
            None,
        )
        self._watch_id = Gio.bus_watch_name(
            Gio.BusType.SESSION,
            "org.kde.StatusNotifierWatcher",
            Gio.BusNameWatcherFlags.NONE,
            self._on_watcher_appeared,
            None,
        )

    def stop(self) -> None:
        if self._watch_id:
            Gio.bus_unwatch_name(self._watch_id)
            self._watch_id = 0
        if self._conn:
            for reg_id in (self._sni_reg_id, self._menu_reg_id):
                if reg_id:
                    try:
                        self._conn.unregister_object(reg_id)
                    except Exception:
                        pass
            self._sni_reg_id = 0
            self._menu_reg_id = 0
        if self._owner_id:
            Gio.bus_unown_name(self._owner_id)
            self._owner_id = 0

    def set_watch_state(self, enabled: bool) -> None:
        self._watch_enabled = enabled
        self._revision += 1
        if self._conn is None:
            return
        try:
            props = {
                "toggle-state": GLib.Variant("i", 1 if self._watch_enabled else 0),
            }
            self._conn.emit_signal(
                None,
                MENU_PATH,
                "com.canonical.dbusmenu",
                "ItemsPropertiesUpdated",
                GLib.Variant("(a(ia{sv})a(ias))", ([(self.MENU_TOGGLE_WATCH, props)], [])),
            )
            self._conn.emit_signal(
                None,
                MENU_PATH,
                "com.canonical.dbusmenu",
                "LayoutUpdated",
                GLib.Variant("(ui)", (self._revision, 0)),
            )
        except Exception:
            pass

    def _on_bus_acquired(self, conn: Gio.DBusConnection, _name: str) -> None:
        self._conn = conn
        self._sni_reg_id = conn.register_object(
            SNI_PATH,
            self._sni_info.lookup_interface("org.kde.StatusNotifierItem"),
            self._on_sni_method,
            self._on_sni_get_prop,
            None,
        )
        self._menu_reg_id = conn.register_object(
            MENU_PATH,
            self._menu_info.lookup_interface("com.canonical.dbusmenu"),
            self._on_menu_method,
            self._on_menu_get_prop,
            None,
        )

    def _on_name_acquired(self, _conn: Gio.DBusConnection, _name: str) -> None:
        self._register_with_watcher()

    def _on_watcher_appeared(self, _conn: Gio.DBusConnection, _name: str, _owner: str) -> None:
        self._register_with_watcher()

    def _register_with_watcher(self) -> None:
        if self._conn is None:
            return
        try:
            self._conn.call(
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.kde.StatusNotifierWatcher",
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", (self._bus_name,)),
                None,
                Gio.DBusCallFlags.NONE,
                2000,
                None,
                None,
            )
        except Exception:
            pass

    def _take_activation_token(self) -> str:
        tok = self._pending_token
        self._pending_token = ""
        return tok

    def _on_sni_get_prop(self, _conn, _sender, _path, _iface, prop_name: str) -> GLib.Variant | None:
        props = {
            "Category": GLib.Variant("s", "ApplicationStatus"),
            "Id": GLib.Variant("s", "vazheyar"),
            "Title": GLib.Variant("s", "واژه‌یار — مترجم سریع"),
            "Status": GLib.Variant("s", "Active"),
            "WindowId": GLib.Variant("i", 0),
            "IconThemePath": GLib.Variant("s", self._icon_theme_path),
            "Menu": GLib.Variant("o", MENU_PATH),
            "ItemIsMenu": GLib.Variant("b", False),
            "IconName": GLib.Variant("s", self._icon_name),
            "IconPixmap": GLib.Variant("a(iiay)", self._icon_pixmap),
            "OverlayIconName": GLib.Variant("s", ""),
            "OverlayIconPixmap": GLib.Variant("a(iiay)", []),
            "AttentionIconName": GLib.Variant("s", ""),
            "AttentionIconPixmap": GLib.Variant("a(iiay)", []),
            "AttentionMovieName": GLib.Variant("s", ""),
        }
        return props.get(prop_name)

    def _on_sni_method(self, _conn, _sender, _path, _iface, method_name: str, params, invocation) -> None:
        if method_name == "ProvideXdgActivationToken":
            self._pending_token = str(params.unpack()[0] or "")
        elif method_name in ("Activate", "SecondaryActivate", "XAyatanaSecondaryActivate"):
            tok = self._take_activation_token()
            GLib.idle_add(self._on_open_window, tok)
        elif method_name in ("ContextMenu", "Scroll"):
            pass
        invocation.return_value(None)

    def _menu_item_props(self, item_id: int) -> dict[str, GLib.Variant]:
        if item_id == 0:
            return {"children-display": GLib.Variant("s", "submenu")}
        if item_id == self.MENU_OPEN_WINDOW:
            return {"label": GLib.Variant("s", "پنجره ترجمه سریع"), "enabled": GLib.Variant("b", True), "visible": GLib.Variant("b", True)}
        if item_id == self.MENU_TRANSLATE_SELECTION:
            return {"label": GLib.Variant("s", "ترجمه متن انتخاب‌شده / کلیپ‌بورد"), "enabled": GLib.Variant("b", True), "visible": GLib.Variant("b", True)}
        if item_id == self.MENU_OCR:
            return {"label": GLib.Variant("s", "ترجمه محدوده صفحه (OCR زنده)"), "enabled": GLib.Variant("b", True), "visible": GLib.Variant("b", True)}
        if item_id in (self.MENU_SEP_1, self.MENU_SEP_2):
            return {"type": GLib.Variant("s", "separator"), "visible": GLib.Variant("b", True)}
        if item_id == self.MENU_TOGGLE_WATCH:
            return {
                "label": GLib.Variant("s", "شنود خودکار کلیپ‌بورد"),
                "toggle-type": GLib.Variant("s", "checkmark"),
                "toggle-state": GLib.Variant("i", 1 if self._watch_enabled else 0),
                "enabled": GLib.Variant("b", True),
                "visible": GLib.Variant("b", True),
            }
        if item_id == self.MENU_SETTINGS:
            return {"label": GLib.Variant("s", "تنظیمات و کلیدهای میانبر"), "enabled": GLib.Variant("b", True), "visible": GLib.Variant("b", True)}
        if item_id == self.MENU_QUIT:
            return {"label": GLib.Variant("s", "خروج"), "enabled": GLib.Variant("b", True), "visible": GLib.Variant("b", True)}
        return {}

    def _menu_item_variant(self, item_id: int) -> GLib.Variant:
        return GLib.Variant("(ia{sv}av)", (item_id, self._menu_item_props(item_id), []))

    def _on_menu_get_prop(self, _conn, _sender, _path, _iface, prop_name: str) -> GLib.Variant | None:
        props = {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "rtl"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", [self._icon_theme_path]),
        }
        return props.get(prop_name)

    def _on_menu_method(self, _conn, _sender, _path, _iface, method_name: str, params, invocation) -> None:
        if method_name == "GetLayout":
            parent_id, recursion_depth, _prop_names = params.unpack()
            if parent_id == 0:
                children = (
                    [
                        self._menu_item_variant(i)
                        for i in (
                            self.MENU_OPEN_WINDOW,
                            self.MENU_TRANSLATE_SELECTION,
                            self.MENU_OCR,
                            self.MENU_SEP_1,
                            self.MENU_TOGGLE_WATCH,
                            self.MENU_SETTINGS,
                            self.MENU_SEP_2,
                            self.MENU_QUIT,
                        )
                    ]
                    if recursion_depth != 0
                    else []
                )
                root = (0, self._menu_item_props(0), children)
            else:
                root = (parent_id, self._menu_item_props(parent_id), [])
            invocation.return_value(GLib.Variant("(u(ia{sv}av))", (self._revision, root)))
            return

        if method_name == "GetGroupProperties":
            ids, _prop_names = params.unpack()
            res = [(item_id, self._menu_item_props(item_id)) for item_id in ids]
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (res,)))
            return

        if method_name == "GetProperty":
            item_id, prop_name = params.unpack()
            val = self._menu_item_props(item_id).get(prop_name, GLib.Variant("s", ""))
            invocation.return_value(GLib.Variant("(v)", (val,)))
            return

        if method_name == "Event":
            item_id, event_id, _data, _ts = params.unpack()
            if event_id == "clicked":
                self._dispatch_menu_click(item_id)
            invocation.return_value(None)
            return

        if method_name == "EventGroup":
            events = params.unpack()[0]
            for item_id, event_id, _data, _ts in events:
                if event_id == "clicked":
                    self._dispatch_menu_click(item_id)
            invocation.return_value(GLib.Variant("(ai)", ([],)))
            return

        if method_name == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
            return

        if method_name == "AboutToShowGroup":
            invocation.return_value(GLib.Variant("(aiai)", ([], [])))
            return

        invocation.return_value(None)

    def _dispatch_menu_click(self, item_id: int) -> None:
        tok = self._take_activation_token()
        if item_id == self.MENU_OPEN_WINDOW:
            GLib.idle_add(self._on_open_window, tok)
        elif item_id == self.MENU_TRANSLATE_SELECTION:
            GLib.idle_add(self._on_translate_selection, tok)
        elif item_id == self.MENU_OCR:
            GLib.idle_add(self._on_ocr, tok)
        elif item_id == self.MENU_TOGGLE_WATCH:
            def toggle_and_sync() -> bool:
                new_state = self._on_toggle_watch()
                self.set_watch_state(new_state)
                return False

            GLib.idle_add(toggle_and_sync)
        elif item_id == self.MENU_SETTINGS:
            GLib.idle_add(self._on_settings, tok)
        elif item_id == self.MENU_QUIT:
            GLib.idle_add(self._on_quit)
