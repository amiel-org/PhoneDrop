"""Desktop application runner bridging Uvicorn, pywebview (Edge WebView2), and Windows Tray."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Optional

import uvicorn
import webview

from . import clipboard_win
from .config import DATA_DIR, load_config
from .network import pick_available_port
from .server import ServerState, create_app
from .storage import DropItem, StorageManager
from .tray_win import WindowsTrayIcon, ensure_app_icon


class _UvicornThread(threading.Thread):
    """Run Uvicorn HTTP/WebSocket server on a background daemon thread."""

    def __init__(self, app, host: str, port: int) -> None:
        super().__init__(name="PhoneDropServer", daemon=True)
        config = uvicorn.Config(
            app=app,
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
        )
        self.server = uvicorn.Server(config)

    def run(self) -> None:
        self.server.run()

    def stop(self) -> None:
        self.server.should_exit = True


def _wait_server_ready(port: int, timeout_s: float = 5.0) -> None:
    deadline = time.time() + timeout_s
    url = f"http://127.0.0.1:{port}/api/ping"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.5) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.08)


RUNTIME_PATH = DATA_DIR / "runtime.json"


def _try_activate_existing() -> bool:
    """Bring an already-running PhoneDrop desktop window to front if active."""
    if not RUNTIME_PATH.exists():
        return False
    try:
        info = json.loads(RUNTIME_PATH.read_text(encoding="utf-8"))
        port = int(info["port"])
        secret = str(info["secret"])
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/desktop/show?s={secret}",
            method="POST",
            data=b"",
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _write_runtime_info(port: int, secret: str) -> None:
    RUNTIME_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = RUNTIME_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"port": port, "secret": secret}), encoding="utf-8")
    tmp.replace(RUNTIME_PATH)


def _clear_runtime_info() -> None:
    RUNTIME_PATH.unlink(missing_ok=True)


def run_application(headless: bool = False) -> None:
    """Launch PhoneDrop server and either desktop WebView2 window or headless console."""
    if not headless and _try_activate_existing():
        return

    cfg = load_config()
    port = pick_available_port(cfg.port)
    storage = StorageManager(save_dir=cfg.save_dir, max_history=cfg.max_history)
    window_ref: dict[str, Optional[webview.Window]] = {"win": None}
    tray_ref: dict[str, Optional[WindowsTrayIcon]] = {"tray": None}
    window_hidden = {"flag": False}
    last_balloon_ts = {"ts": 0.0}
    quitting = {"flag": False}

    def show_window() -> None:
        window_hidden["flag"] = False
        if window_ref["win"]:
            try:
                window_ref["win"].show()
                window_ref["win"].restore()
            except Exception:
                pass

    def on_item_received(item: DropItem) -> None:
        tray_inst = tray_ref["tray"]
        if not tray_inst or not window_hidden["flag"]:
            return
        now = time.monotonic()
        if now - last_balloon_ts["ts"] < 1.5:
            return
        last_balloon_ts["ts"] = now
        if item.kind == "text":
            snippet = (item.text_preview or "").replace("\n", " ")[:48]
            tray_inst.show_balloon("PhoneDrop 收到手机文字", snippet or "已收到新文本")
        else:
            label = "照片" if item.kind == "image" else "视频" if item.kind == "video" else "文件"
            tray_inst.show_balloon(f"PhoneDrop 已收到{label}", f"{item.filename} 已无损保存，点击托盘可查看。")

    def pick_folder() -> Optional[str]:
        win = window_ref["win"]
        if not win:
            return None
        result = win.create_file_dialog(webview.FileDialog.FOLDER, directory=str(storage.save_dir))
        if result and len(result) > 0:
            return str(result[0])
        return None

    state = ServerState(
        config=cfg,
        storage=storage,
        port=port,
        folder_picker=pick_folder,
        on_item_received=on_item_received,
        on_show_window=show_window,
    )
    app = create_app(state)
    server_thread = _UvicornThread(app, host="0.0.0.0", port=port)
    server_thread.start()
    _wait_server_ready(port)
    _write_runtime_info(port, state.desktop_secret)

    if headless:
        snapshot = state.get_network_snapshot()
        print(f"PhoneDrop headless mode running on port {port}")
        print(f"Mobile URL: {snapshot['qr_url']}")
        print(f"Desktop URL: http://127.0.0.1:{port}/desktop/?s={state.desktop_secret}")
        try:
            while server_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            _clear_runtime_info()
            server_thread.stop()
        return

    icon_path = ensure_app_icon()
    desktop_url = f"http://127.0.0.1:{port}/desktop/?s={state.desktop_secret}"
    win = webview.create_window(
        title="PhoneDrop · 手机拍传桌面助手",
        url=desktop_url,
        width=1080,
        height=760,
        min_size=(840, 600),
        background_color="#0b1120",
    )
    window_ref["win"] = win

    def open_save_dir() -> None:
        clipboard_win.open_in_explorer(storage.save_dir, select_file=False)

    def exit_app() -> None:
        quitting["flag"] = True
        _clear_runtime_info()
        if tray_ref["tray"]:
            tray_ref["tray"].stop()
        server_thread.stop()
        if window_ref["win"]:
            try:
                window_ref["win"].destroy()
            except Exception:
                pass

    tray = WindowsTrayIcon(
        tooltip=f"PhoneDrop 正在运行 (端口 {port})",
        icon_path=icon_path,
        on_show=show_window,
        on_open_dir=open_save_dir,
        on_exit=exit_app,
    )
    tray_ref["tray"] = tray

    hide_notified = {"done": False}

    def on_closing() -> bool:
        if quitting["flag"]:
            return True
        window_hidden["flag"] = True
        win.hide()
        if not hide_notified["done"]:
            hide_notified["done"] = True
            tray.show_balloon("PhoneDrop 仍在后台运行", "已最小化到右下角系统托盘，点击图标可随时恢复窗口。")
        return False  # Minimize to system tray instead of exiting

    win.events.closing += on_closing

    def on_loaded() -> None:
        tray.start()

    win.events.loaded += on_loaded
    webview.start(gui="edgechromium", icon=str(icon_path))
    quitting["flag"] = True
    _clear_runtime_info()
    tray.stop()
    server_thread.stop()
