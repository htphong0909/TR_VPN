import os
import threading
from typing import Any, Callable, Optional


def format_tray_status(status: dict[str, Any]) -> tuple[str, str, bool]:
    """Return (menu_status_text, tray_tooltip_<=63_chars, can_disconnect)."""
    state = (status or {}).get("state") or "DISCONNECTED"
    host = (status or {}).get("host") or ""
    can_disconnect = state in ("CONNECTING", "CONNECTED", "RECONNECTING")

    if state == "CONNECTED":
        menu_text = f"Trạng thái: Đã kết nối ({host or 'VPN'})"
        tip = f"Auto Korea VPN - {host}" if host else "Auto Korea VPN - Đã kết nối"
    elif state == "CONNECTING":
        menu_text = f"Trạng thái: Đang kết nối ({host or '...'})"
        tip = "Auto Korea VPN - Đang kết nối..."
    elif state == "RECONNECTING":
        menu_text = f"Trạng thái: Đang chuyển server ({host or '...'})"
        tip = "Auto Korea VPN - Đang chuyển server..."
    elif state == "DISCONNECTING":
        menu_text = "Trạng thái: Đang ngắt kết nối..."
        tip = "Auto Korea VPN - Đang ngắt kết nối..."
    else:
        menu_text = "Trạng thái: Chưa kết nối"
        tip = "Auto Korea VPN - Chưa kết nối"

    if len(tip) > 63:
        tip = tip[:60] + "..."
    return menu_text, tip, can_disconnect


class WindowTrayManager:
    """Coordinate close-to-tray hiding, restore, and full shutdown via WinForms NotifyIcon."""

    def __init__(
        self,
        window: Any,
        icon_path: Optional[str],
        status_provider: Callable[[], dict[str, Any]],
        on_disconnect: Callable[[], Any],
        on_exit: Callable[[], Any],
    ):
        self._window = window
        self._icon_path = icon_path
        self._status_provider = status_provider
        self._on_disconnect = on_disconnect
        self._on_exit = on_exit
        self.force_exit = False
        self._exit_started = False
        self._lock = threading.Lock()
        self._notify_icon = None
        self._menu = None
        self._status_item = None
        self._disconnect_item = None
        self._icon_handle = None
        self._owns_icon_handle = True

    def on_window_closing(self) -> bool:
        """Intercept window X close button: return False to cancel close in pywebview unless force_exit."""
        if self.force_exit:
            return True
        self.hide_to_tray()
        return False

    def hide_to_tray(self) -> None:
        if self._window is not None:
            try:
                self._window.hide()
            except Exception:
                pass

    def restore_from_tray(self) -> None:
        if self._window is None:
            return
        try:
            self._window.restore()
        except Exception:
            pass
        try:
            self._window.show()
        except Exception:
            pass

    def minimize_to_taskbar(self) -> None:
        if self._window is not None:
            try:
                self._window.minimize()
            except Exception:
                pass

    def _invoke_on_ui_thread(
        self, fn: Callable[[], None], *, require_live_form: bool = False
    ) -> bool:
        """Marshal WinForms control calls onto BrowserForm's STA UI thread when available."""
        try:
            uid = getattr(self._window, "uid", None)
            if uid is not None:
                from webview.platforms import winforms as wv_winforms
                from System import Func, Type

                form = wv_winforms.BrowserView.instances.get(uid)
                if form is not None and not form.IsDisposed:
                    if form.InvokeRequired:
                        form.Invoke(Func[Type](fn))
                        return True
                    try:
                        fn()
                        return True
                    except Exception:
                        return False
        except Exception:
            if require_live_form:
                return False

        if require_live_form:
            return False
        try:
            fn()
            return True
        except Exception:
            return False

    def _refresh_tray_labels(self) -> None:
        try:
            st = self._status_provider()
        except Exception:
            st = {"state": "DISCONNECTED"}
        menu_text, tip, can_disconnect = format_tray_status(st)
        try:
            if self._status_item is not None:
                self._status_item.Text = menu_text
            if self._disconnect_item is not None:
                self._disconnect_item.Enabled = can_disconnect
            if self._notify_icon is not None:
                self._notify_icon.Text = tip
        except Exception:
            pass

    def request_exit(self) -> None:
        """Perform full shutdown: disconnect VPN, dispose tray icon, and destroy window."""
        with self._lock:
            if self._exit_started:
                return
            self._exit_started = True
            self.force_exit = True

        self.dispose()
        try:
            self._on_exit()
        except Exception:
            pass
        if self._window is not None:
            try:
                self._window.destroy()
            except Exception:
                pass

    def attach_winforms_tray(self) -> bool:
        """Create WinForms NotifyIcon + ContextMenuStrip on the active WinForms UI thread."""
        if self.force_exit:
            return False
        if self._notify_icon is not None:
            return True

        def _create():
            if self.force_exit or self._notify_icon is not None:
                return
            import clr

            clr.AddReference("System.Windows.Forms")
            clr.AddReference("System.Drawing")
            import System.Drawing as Drawing
            import System.Windows.Forms as WinForms

            menu = WinForms.ContextMenuStrip()

            open_item = WinForms.ToolStripMenuItem("Mở Auto Korea VPN")
            open_item.Font = Drawing.Font(open_item.Font, Drawing.FontStyle.Bold)
            open_item.Click += lambda s, e: self.restore_from_tray()

            status_item = WinForms.ToolStripMenuItem("Trạng thái: Chưa kết nối")
            status_item.Enabled = False

            disc_item = WinForms.ToolStripMenuItem("Ngắt kết nối VPN")
            disc_item.Enabled = False
            disc_item.Click += lambda s, e: threading.Thread(
                target=self._on_disconnect, daemon=True
            ).start()

            exit_item = WinForms.ToolStripMenuItem("Thoát hẳn")
            exit_item.Click += lambda s, e: threading.Thread(
                target=self.request_exit, daemon=True
            ).start()

            menu.Items.Add(open_item)
            menu.Items.Add(status_item)
            menu.Items.Add(disc_item)
            menu.Items.Add(WinForms.ToolStripSeparator())
            menu.Items.Add(exit_item)
            menu.Opening += lambda s, e: self._refresh_tray_labels()

            if self._icon_path and os.path.isfile(self._icon_path):
                icon_obj = Drawing.Icon(self._icon_path)
                self._owns_icon_handle = True
            else:
                icon_obj = Drawing.SystemIcons.Application
                self._owns_icon_handle = False

            tray = WinForms.NotifyIcon()
            tray.Icon = icon_obj
            tray.Text = "Auto Korea VPN"
            tray.ContextMenuStrip = menu
            tray.Visible = True

            def _on_mouse_click(sender, args):
                if args.Button == WinForms.MouseButtons.Left:
                    self.restore_from_tray()

            tray.MouseClick += _on_mouse_click
            tray.DoubleClick += lambda s, e: self.restore_from_tray()

            self._notify_icon = tray
            self._menu = menu
            self._status_item = status_item
            self._disconnect_item = disc_item
            self._icon_handle = icon_obj
            self._refresh_tray_labels()

        return self._invoke_on_ui_thread(_create, require_live_form=True) and self._notify_icon is not None

    def dispose(self) -> None:
        if (
            self._notify_icon is None
            and self._menu is None
            and self._icon_handle is None
        ):
            return

        def _cleanup():
            tray = self._notify_icon
            self._notify_icon = None
            if tray is not None:
                try:
                    tray.Visible = False
                    tray.Dispose()
                except Exception:
                    pass
            menu = self._menu
            self._menu = None
            self._status_item = None
            self._disconnect_item = None
            if menu is not None:
                try:
                    menu.Dispose()
                except Exception:
                    pass
            icon_obj = self._icon_handle
            owns_icon = self._owns_icon_handle
            self._icon_handle = None
            if icon_obj is not None and owns_icon:
                try:
                    icon_obj.Dispose()
                except Exception:
                    pass

        self._invoke_on_ui_thread(_cleanup)
