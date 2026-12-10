"""Session D-Bus coordination between the background tray daemon and shortcut-spawned popups."""

from __future__ import annotations

from typing import Callable

from gi.repository import Gio, GLib

from . import DBUS_INTERFACE, DBUS_PATH, DBUS_SERVICE

SERVICE_XML = f"""
<node>
  <interface name="{DBUS_INTERFACE}">
    <method name="OpenTranslator">
      <arg type="s" name="activation_token" direction="in"/>
    </method>
    <method name="OpenSettings">
      <arg type="s" name="activation_token" direction="in"/>
    </method>
    <method name="TriggerOcr"/>
    <method name="ReloadConfig"/>
    <method name="CloseUnpinnedPopup"/>
    <method name="RegisterPopupPid">
      <arg type="i" name="pid" direction="in"/>
      <arg type="b" name="pinned" direction="in"/>
    </method>
    <method name="Quit"/>
  </interface>
</node>
"""


class DaemonDBusServer:
    """Exports org.vazheyar.Service on the session bus for the background daemon."""

    def __init__(
        self,
        on_open_translator: Callable[[str], None],
        on_open_settings: Callable[[str], None],
        on_trigger_ocr: Callable[[], None],
        on_reload_config: Callable[[], None],
        on_close_unpinned: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._callbacks = {
            "OpenTranslator": on_open_translator,
            "OpenSettings": on_open_settings,
            "TriggerOcr": on_trigger_ocr,
            "ReloadConfig": on_reload_config,
            "CloseUnpinnedPopup": on_close_unpinned,
            "Quit": on_quit,
        }
        self._node_info = Gio.DBusNodeInfo.new_for_xml(SERVICE_XML)
        self._owner_id = 0
        self._reg_id = 0
        self._conn: Gio.DBusConnection | None = None
        self._external_popups: dict[int, bool] = {}

    def start(self) -> None:
        self._owner_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            DBUS_SERVICE,
            Gio.BusNameOwnerFlags.NONE,
            self._on_bus_acquired,
            None,
            None,
        )

    def stop(self) -> None:
        if self._conn and self._reg_id:
            try:
                self._conn.unregister_object(self._reg_id)
            except Exception:
                pass
            self._reg_id = 0
        if self._owner_id:
            Gio.bus_unown_name(self._owner_id)
            self._owner_id = 0

    def _on_bus_acquired(self, conn: Gio.DBusConnection, _name: str) -> None:
        self._conn = conn
        iface_info = self._node_info.lookup_interface(DBUS_INTERFACE)
        self._reg_id = conn.register_object(
            DBUS_PATH,
            iface_info,
            self._handle_method_call,
            None,
            None,
        )

    def _handle_method_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _obj_path: str,
        _iface: str,
        method_name: str,
        params: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        try:
            if method_name in ("OpenTranslator", "OpenSettings"):
                token = params.unpack()[0]
                GLib.idle_add(self._callbacks[method_name], token)
            elif method_name in ("TriggerOcr", "ReloadConfig", "CloseUnpinnedPopup", "Quit"):
                if method_name == "CloseUnpinnedPopup":
                    self._close_external_unpinned()
                GLib.idle_add(self._callbacks[method_name])
            elif method_name == "RegisterPopupPid":
                pid, pinned = params.unpack()
                self._external_popups[int(pid)] = bool(pinned)
            invocation.return_value(None)
        except Exception as exc:
            invocation.return_dbus_error(f"{DBUS_INTERFACE}.Error", str(exc))

    def _close_external_unpinned(self) -> None:
        import os
        import signal

        stale: list[int] = []
        for pid, pinned in list(self._external_popups.items()):
            if not pinned:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                except Exception:
                    pass
                stale.append(pid)
        for pid in stale:
            self._external_popups.pop(pid, None)


def call_daemon(method: str, *args: object, signature: str = "") -> bool:
    """Fire-and-forget call to the running background daemon; returns False if daemon isn't active."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        variant = GLib.Variant(f"({signature})", args) if signature else None
        bus.call_sync(
            DBUS_SERVICE,
            DBUS_PATH,
            DBUS_INTERFACE,
            method,
            variant,
            None,
            Gio.DBusCallFlags.NO_AUTO_START,
            800,
            None,
        )
        return True
    except Exception:
        return False


def is_daemon_running() -> bool:
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", (DBUS_SERVICE,)),
            GLib.VariantType("(b)"),
            Gio.DBusCallFlags.NONE,
            500,
            None,
        )
        return bool(res.unpack()[0])
    except Exception:
        return False
