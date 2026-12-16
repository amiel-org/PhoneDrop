"""Lossless media storage, filename sanitization, chunked merging, thumbnails, and history."""

from __future__ import annotations

import json
import mimetypes
import re
import shutil
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Optional

import av
from PIL import Image, ImageDraw, ImageOps

from .config import HISTORY_PATH, STAGING_DIR, THUMBS_DIR

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".heic", ".heif"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".3gp", ".avi", ".m4v"}

_INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


@dataclass
class DropItem:
    """Metadata record for an uploaded photo, video, file, or text snippet."""

    id: str
    kind: str  # "image" | "video" | "text" | "file"
    filename: str
    saved_path: Optional[str]
    size: int
    mime_type: str
    created_at: str
    thumb_filename: Optional[str] = None
    text_preview: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None

    def to_dict(self) -> dict:
        return asdict(self)


def sanitize_filename(raw_name: str, fallback_ext: str = "") -> str:
    """Produce a safe Windows filename without path traversal or reserved device names."""
    base = Path(raw_name.replace("\\", "/")).name.strip()
    cleaned = _INVALID_WIN_CHARS.sub("_", base).strip(". ")
    if not cleaned:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        cleaned = f"capture_{stamp}{fallback_ext}"
    stem = Path(cleaned).stem
    suffix = Path(cleaned).suffix
    if stem.upper() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    if len(stem) > 120:
        stem = stem[:120]
    return f"{stem}{suffix}"


def detect_kind(filename: str, content_type: str = "") -> str:
    """Classify an uploaded file as image, video, or file."""
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXTS or content_type.startswith("image/"):
        return "image"
    if ext in VIDEO_EXTS or content_type.startswith("video/"):
        return "video"
    return "file"


def unique_target_path(save_root: Path, filename: str, now: Optional[datetime] = None) -> Path:
    """Resolve destination path under YYYY-MM-DD subfolder without overwriting existing files."""
    dt = now or datetime.now()
    day_dir = save_root / dt.strftime("%Y-%m-%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    safe_name = sanitize_filename(filename)
    candidate = day_dir / safe_name
    if not candidate.exists():
        return candidate

    stem = candidate.stem
    suffix = candidate.suffix
    idx = 1
    while True:
        numbered = day_dir / f"{stem} ({idx}){suffix}"
        if not numbered.exists():
            return numbered
        idx += 1


def _render_badge_thumbnail(label: str, accent: tuple[int, int, int], out_path: Path) -> None:
    """Create a clean placeholder thumbnail when native decoding is unavailable."""
    img = Image.new("RGB", (360, 240), (24, 28, 38))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([24, 24, 336, 216], radius=18, outline=accent, width=3)
    cx, cy = 180, 110
    if label == "VIDEO":
        draw.polygon([(cx - 18, cy - 22), (cx - 18, cy + 22), (cx + 26, cy)], fill=accent)
    else:
        draw.rectangle([cx - 28, cy - 20, cx + 28, cy + 20], outline=accent, width=3)
    draw.text((cx - len(label) * 3, cy + 40), label, fill=(229, 231, 235))
    img.save(out_path, format="JPEG", quality=85)


def generate_thumbnail(
    file_path: Path,
    kind: str,
    item_id: str,
    thumbs_dir: Path = THUMBS_DIR,
) -> tuple[Optional[str], Optional[int], Optional[int]]:
    """Generate a JPEG thumbnail and return (thumb_filename, width, height)."""
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    thumb_name = f"{item_id}.jpg"
    thumb_path = thumbs_dir / thumb_name

    if kind == "image":
        try:
            with Image.open(file_path) as im:
                im = ImageOps.exif_transpose(im)
                w, h = im.size
                if im.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", im.size, (255, 255, 255))
                    rgba = im.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[3])
                    im = bg
                elif im.mode != "RGB":
                    im = im.convert("RGB")
                im.thumbnail((420, 420), Image.Resampling.LANCZOS)
                im.save(thumb_path, format="JPEG", quality=84)
            return thumb_name, w, h
        except Exception:
            _render_badge_thumbnail("IMAGE", (56, 189, 248), thumb_path)
            return thumb_name, None, None

    if kind == "video":
        try:
            with av.open(str(file_path)) as container:
                stream = container.streams.video[0]
                w, h = stream.width, stream.height
                for frame in container.decode(video=0):
                    img = frame.to_image()
                    img.thumbnail((420, 420), Image.Resampling.LANCZOS)
                    img.save(thumb_path, format="JPEG", quality=84)
                    return thumb_name, w, h
        except Exception:
            pass
        _render_badge_thumbnail("VIDEO", (167, 139, 250), thumb_path)
        return thumb_name, None, None

    return None, None, None


class StorageManager:
    """Thread-safe file persistence, chunked upload staging, and recent history log."""

    def __init__(
        self,
        save_dir: str | Path,
        history_path: Path = HISTORY_PATH,
        thumbs_dir: Path = THUMBS_DIR,
        staging_dir: Path = STAGING_DIR,
        max_history: int = 300,
    ) -> None:
        self.save_dir = Path(save_dir)
        self.history_path = history_path
        self.thumbs_dir = thumbs_dir
        self.staging_dir = staging_dir
        self.max_history = max_history
        self._lock = threading.Lock()
        self.save_dir.mkdir(parents=True, exist_ok=True)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self._items: list[DropItem] = self._load_history()
        self._cleanup_old_staging()

    def set_save_dir(self, new_dir: str | Path) -> Path:
        """Update active destination directory."""
        path = Path(new_dir)
        path.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.save_dir = path
        return path

    def list_items(self) -> list[dict]:
        """Return newest-first list of items as JSON-serializable dicts."""
        with self._lock:
            return [item.to_dict() for item in self._items]

    def get_item(self, item_id: str) -> Optional[DropItem]:
        """Look up a stored item by ID."""
        with self._lock:
            for item in self._items:
                if item.id == item_id:
                    return item
        return None

    def save_stream(
        self,
        raw_filename: str,
        stream: BinaryIO,
        content_type: str = "",
    ) -> DropItem:
        """Stream an incoming upload directly to disk without buffering the whole file in RAM."""
        item_id = uuid.uuid4().hex[:12]
        with self._lock:
            root = self.save_dir
        target = unique_target_path(root, raw_filename)
        tmp_path = target.with_name(f".{target.name}.{item_id}.part")
        try:
            with open(tmp_path, "wb") as dst:
                shutil.copyfileobj(stream, dst, length=1024 * 1024)
            tmp_path.replace(target)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

        return self._finalize_file_item(item_id, target, content_type)

    def init_chunked_upload(
        self,
        raw_filename: str,
        total_size: int,
        total_chunks: int,
        content_type: str = "",
    ) -> str:
        """Create staging workspace for a large chunked upload."""
        if total_chunks <= 0 or total_chunks > 10000:
            raise ValueError("Invalid total_chunks")
        upload_id = uuid.uuid4().hex
        work_dir = self.staging_dir / upload_id
        work_dir.mkdir(parents=True, exist_ok=True)
        meta = {
            "filename": sanitize_filename(raw_filename),
            "total_size": int(total_size),
            "total_chunks": int(total_chunks),
            "content_type": content_type,
            "created_ts": time.time(),
        }
        (work_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return upload_id

    def write_chunk(self, upload_id: str, index: int, data_stream: BinaryIO) -> None:
        """Persist a single chunk atomically inside staging."""
        work_dir = self._resolve_staging_dir(upload_id)
        if not work_dir.exists():
            raise FileNotFoundError("Upload session expired or missing")
        part_path = work_dir / f"part_{index:06d}"
        tmp_path = work_dir / f"part_{index:06d}.tmp"
        with open(tmp_path, "wb") as dst:
            shutil.copyfileobj(data_stream, dst, length=512 * 1024)
        tmp_path.replace(part_path)

    def complete_chunked_upload(self, upload_id: str) -> DropItem:
        """Merge verified chunks into the final date-organized destination file."""
        work_dir = self._resolve_staging_dir(upload_id)
        meta_path = work_dir / "meta.json"
        if not meta_path.exists():
            raise FileNotFoundError("Upload session missing")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        total_chunks = int(meta["total_chunks"])
        for idx in range(total_chunks):
            if not (work_dir / f"part_{idx:06d}").exists():
                raise ValueError(f"Missing chunk {idx}")

        item_id = uuid.uuid4().hex[:12]
        with self._lock:
            root = self.save_dir
        target = unique_target_path(root, meta["filename"])
        tmp_merged = target.with_name(f".{target.name}.{item_id}.part")
        try:
            with open(tmp_merged, "wb") as dst:
                for idx in range(total_chunks):
                    with open(work_dir / f"part_{idx:06d}", "rb") as src:
                        shutil.copyfileobj(src, dst, length=1024 * 1024)
            tmp_merged.replace(target)
        except Exception:
            if tmp_merged.exists():
                tmp_merged.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

        return self._finalize_file_item(item_id, target, meta.get("content_type", ""))

    def add_text_item(self, text: str) -> DropItem:
        """Record a mobile-to-PC text snippet in history."""
        item = DropItem(
            id=uuid.uuid4().hex[:12],
            kind="text",
            filename="文本消息",
            saved_path=None,
            size=len(text.encode("utf-8")),
            mime_type="text/plain; charset=utf-8",
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            text_preview=text,
        )
        self._prepend_item(item)
        return item

    def delete_item(self, item_id: str, remove_file: bool = False) -> bool:
        """Remove an item from history (and optionally delete the local file)."""
        removed: Optional[DropItem] = None
        with self._lock:
            for idx, item in enumerate(self._items):
                if item.id == item_id:
                    removed = self._items.pop(idx)
                    self._save_history_locked()
                    break
        if not removed:
            return False
        if removed.thumb_filename:
            (self.thumbs_dir / removed.thumb_filename).unlink(missing_ok=True)
        if remove_file and removed.saved_path:
            Path(removed.saved_path).unlink(missing_ok=True)
        return True

    def _finalize_file_item(self, item_id: str, target: Path, content_type: str) -> DropItem:
        guessed_mime, _ = mimetypes.guess_type(target.name)
        mime_type = content_type or guessed_mime or "application/octet-stream"
        kind = detect_kind(target.name, mime_type)
        thumb_name, width, height = generate_thumbnail(target, kind, item_id, self.thumbs_dir)
        item = DropItem(
            id=item_id,
            kind=kind,
            filename=target.name,
            saved_path=str(target),
            size=target.stat().st_size,
            mime_type=mime_type,
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            thumb_filename=thumb_name,
            width=width,
            height=height,
        )
        self._prepend_item(item)
        return item

    def _prepend_item(self, item: DropItem) -> None:
        with self._lock:
            self._items.insert(0, item)
            if len(self._items) > self.max_history:
                stale = self._items[self.max_history :]
                self._items = self._items[: self.max_history]
                for old in stale:
                    if old.thumb_filename:
                        (self.thumbs_dir / old.thumb_filename).unlink(missing_ok=True)
            self._save_history_locked()

    def _resolve_staging_dir(self, upload_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
            raise ValueError("Invalid upload_id")
        return self.staging_dir / upload_id

    def _cleanup_old_staging(self, max_age_seconds: int = 86400) -> None:
        now = time.time()
        for entry in self.staging_dir.iterdir():
            if not entry.is_dir():
                continue
            try:
                if now - entry.stat().st_mtime > max_age_seconds:
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                pass

    def _load_history(self) -> list[DropItem]:
        if not self.history_path.exists():
            return []
        try:
            raw = json.loads(self.history_path.read_text(encoding="utf-8"))
            return [DropItem(**entry) for entry in raw if isinstance(entry, dict)]
        except (OSError, ValueError, TypeError):
            return []

    def _save_history_locked(self) -> None:
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.history_path.with_suffix(".json.tmp")
        payload = [item.to_dict() for item in self._items]
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.history_path)
