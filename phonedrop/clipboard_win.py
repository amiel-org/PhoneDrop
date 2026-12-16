"""Windows native clipboard (image DIB, file HDROP, Unicode text) and Explorer integration."""

from __future__ import annotations

import io
import struct
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional, TypeVar

from PIL import Image, ImageOps

try:
    import win32clipboard
    import win32con
except ImportError:  # pragma: no cover - allows non-Windows test runs
    win32clipboard = None  # type: ignore[assignment]
    win32con = None  # type: ignore[assignment]

from .storage import register_heif_support

T = TypeVar("T")


def _require_win32() -> None:
    if win32clipboard is None or win32con is None:
        raise RuntimeError("Windows clipboard APIs are only available on Windows")


def _with_clipboard(fn: Callable[[], T], retries: int = 5, delay_s: float = 0.04) -> T:
    """Open Windows clipboard with brief retry backoff against transient clipboard locks."""
    _require_win32()
    last_err: Optional[Exception] = None
    for attempt in range(retries):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                return fn()
            finally:
                win32clipboard.CloseClipboard()
        except Exception as err:
            last_err = err
            if attempt < retries - 1:
                time.sleep(delay_s)
    assert last_err is not None
    raise last_err


def copy_text_to_clipboard(text: str) -> None:
    """Copy plain UTF-16 text into Windows clipboard."""
    _with_clipboard(lambda: win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text))


def copy_image_to_clipboard(file_path: str | Path) -> None:
    """Copy image as CF_DIB (orientation-corrected, HEIC-capable) for Ctrl+V pasting."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    register_heif_support()
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            rgba = im.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[3])
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, format="BMP")
        dib_bytes = buf.getvalue()[14:]  # Strip 14-byte BITMAPFILEHEADER

    _with_clipboard(lambda: win32clipboard.SetClipboardData(win32con.CF_DIB, dib_bytes))


def copy_files_to_clipboard(paths: list[str | Path]) -> None:
    """Copy file path(s) as CF_HDROP so Ctrl+V pastes the actual file in Explorer or WeChat."""
    resolved = [str(Path(p).resolve()) for p in paths if Path(p).exists()]
    if not resolved:
        raise FileNotFoundError("No existing files to copy")

    # DROPFILES struct: pFiles(20), pt.x(0), pt.y(0), fNC(0), fWide(1 = Unicode)
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    file_block = ("\0".join(resolved) + "\0\0").encode("utf-16le")
    payload = header + file_block

    _with_clipboard(lambda: win32clipboard.SetClipboardData(win32con.CF_HDROP, payload))


def open_in_explorer(target_path: str | Path, select_file: bool = True) -> None:
    """Open Windows Explorer at folder or highlight a specific file."""
    path = Path(target_path).resolve()
    if select_file and path.is_file():
        subprocess.Popen(["explorer", "/select,", str(path)])
    else:
        folder = path if path.is_dir() else path.parent
        folder.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["explorer", str(folder)])
