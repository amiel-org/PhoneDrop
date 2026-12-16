"""Windows native system tray icon and programmatic .ico badge generator."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Optional

import win32api
import win32con
import win32gui
from PIL import Image, ImageDraw

from .config import DATA_DIR

WM_TRAY_ICON = win32con.WM_USER + 20
CMD_SHOW = 1001
CMD_OPEN_DIR = 1002
CMD_EXIT = 1003


def ensure_app_icon(icon_path: Optional[Path] = None) -> Path:
    """Create a crisp multi-size .ico icon for the window and system tray if missing."""
    path = icon_path or (DATA_DIR / "phonedrop.ico")
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Rounded dark-blue gradient-style badge with upward arrow & phone glyph
    draw.rounded_rectangle([16, 16, 240, 240], radius=54, fill=(14, 165, 233, 255))
    draw.rounded_rectangle([28, 28, 228, 228], radius=44, fill=(15, 23, 42, 255))
    # Phone outline
    draw.rounded_rectangle([68, 56, 152, 200], radius=18, outline=(56, 189, 248, 255), width=12)
    draw.line([(96, 178), (124, 178)], fill=(56, 189, 248, 255), width=8)
    # Transfer arrow pointing right-up onto PC screen feel
    draw.polygon([(130, 128), (186, 128), (168, 102), (212, 140), (168, 178), (186, 152), (130, 152)], fill=(34, 211, 238, 255))
    img.save(path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128)])
    return path


class WindowsTrayIcon:
    """Dedicated message-pump thread hosting a Windows Shell_NotifyIcon tray icon."""

    def __init__(
        self,
        tooltip: str,
        icon_path: Path,
        on_show: Callable[[], None],
        on_open_dir: Callable[[], None],
        on_exit: Callable[[], None],
    ) -> None:
        self.tooltip = tooltip[:120]
        self.icon_path = icon_path
        self.on_show = on_show
        self.on_open_dir = on_open_dir
        self.on_exit = on_exit
        self._hwnd: Optional[int] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._notify_added = False

    def start(self) -> None:
        """Start tray icon thread."""
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run_loop, name="PhoneDropTray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def stop(self) -> None:
        """Remove tray icon and stop message loop."""
        hwnd = self._hwnd
        if hwnd:
            try:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass

    def show_balloon(self, title: str, msg: str) -> None:
        """Show a tray balloon tip when the window minimizes to tray."""
        hwnd = self._hwnd
        if not hwnd or not self._notify_added:
            return
        try:
            nid = (
                hwnd,
                0,
                win32gui.NIF_INFO,
                0,
                0,
                "",
                msg[:240],
                200,
                title[:60],
                win32gui.NIIF_INFO,
            )
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
        except Exception:
            pass

    def _run_loop(self) -> None:
        class_name = "PhoneDropTrayWindow"
        hinst = win32api.GetModuleHandle(None)
        wc = win32gui.WNDCLASS()
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        wc.lpfnWndProc = self._wnd_proc

        try:
            win32gui.RegisterClass(wc)
        except Exception:
            pass

        self._hwnd = win32gui.CreateWindow(
            class_name,
            class_name,
            0,
            0,
            0,
            win32con.CW_USEDEFAULT,
            win32con.CW_USEDEFAULT,
            0,
            0,
            hinst,
            None,
        )

        flags = win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE
        try:
            hicon = win32gui.LoadImage(
                hinst,
                str(self.icon_path),
                win32con.IMAGE_ICON,
                0,
                0,
                flags,
            )
        except Exception:
            hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)

        nid = (
            self._hwnd,
            0,
            win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
            WM_TRAY_ICON,
            hicon,
            self.tooltip,
        )
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
            self._notify_added = True
        finally:
            self._ready.set()

        win32gui.PumpMessages()

    def _show_menu(self, hwnd: int) -> None:
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_SHOW, "显示 PhoneDrop 主窗口")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_OPEN_DIR, "打开素材保存文件夹")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_EXIT, "彻底退出")
        pos = win32gui.GetCursorPos()
        win32gui.SetForegroundWindow(hwnd)
        win32gui.TrackPopupMenu(
            menu,
            win32con.TPM_LEFTALIGN | win32con.TPM_BOTTOMALIGN,
            pos[0],
            pos[1],
            0,
            hwnd,
            None,
        )
        win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_TRAY_ICON:
            if lparam in (win32con.WM_LBUTTONDBLCLK, win32con.WM_LBUTTONUP):
                threading.Thread(target=self.on_show, daemon=True).start()
            elif lparam == win32con.WM_RBUTTONUP:
                self._show_menu(hwnd)
            return 0
        if msg == win32con.WM_COMMAND:
            cmd = win32api.LOWORD(wparam)
            if cmd == CMD_SHOW:
                threading.Thread(target=self.on_show, daemon=True).start()
            elif cmd == CMD_OPEN_DIR:
                threading.Thread(target=self.on_open_dir, daemon=True).start()
            elif cmd == CMD_EXIT:
                threading.Thread(target=self.on_exit, daemon=True).start()
            return 0
        if msg == win32con.WM_CLOSE:
            if self._notify_added:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (hwnd, 0))
                except Exception:
                    pass
                self._notify_added = False
            win32gui.DestroyWindow(hwnd)
            return 0
        if msg == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
