"""Lossless media storage, filename sanitization, chunked merging, thumbnails, and history."""

from __future__ import annotations

import io
import json
import mimetypes
import os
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
BROWSER_UNSUPPORTED_IMAGE_EXTS = {".heic", ".heif", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".3gp", ".avi", ".m4v"}
MAX_CHUNK_BYTES = 16 * 1024 * 1024  # 16 MiB safety cap per uploaded chunk
STAGING_CLEANUP_INTERVAL_S = 3600

_INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_heif_registered = False


def register_heif_support() -> bool:
    """Register pillow-heif opener once so HEIC/HEIF photos decode natively in Pillow."""
    global _heif_registered
    if _heif_registered:
        return True
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        _heif_registered = True
        return True
    except ImportError:
        return False


register_heif_support()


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


def _to_rgb_image(im: Image.Image) -> Image.Image:
    """Apply EXIF orientation and convert image to RGB (compositing alpha onto white)."""
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        rgba = im.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def render_preview_jpeg(file_path: Path, max_dim: int = 2400, quality: int = 90) -> bytes:
    """Decode an image (including HEIC/HEIF/TIFF) into an EXIF-corrected JPEG preview."""
    register_heif_support()
    with Image.open(file_path) as im:
        rgb = _to_rgb_image(im)
        if max_dim > 0 and (rgb.width > max_dim or rgb.height > max_dim):
            rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=quality)
        return buf.getvalue()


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
            register_heif_support()
            with Image.open(file_path) as im:
                rgb = _to_rgb_image(im)
                w, h = rgb.size
                rgb.thumbnail((420, 420), Image.Resampling.LANCZOS)
                rgb.save(thumb_path, format="JPEG", quality=84)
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
        self._last_staging_cleanup = 0.0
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

    def _prepare_day_dir(self, now: Optional[datetime] = None) -> tuple[Path, Path]:
        dt = now or datetime.now()
        with self._lock:
            root = self.save_dir
        day_dir = root / dt.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        return root, day_dir

    def _commit_temp_file(self, day_dir: Path, raw_filename: str, tmp_path: Path) -> Path:
        """Atomically move tmp_path into a unique non-existing path inside day_dir."""
        safe_name = sanitize_filename(raw_filename)
        stem = Path(safe_name).stem
        suffix = Path(safe_name).suffix

        with self._lock:
            idx = 0
            while True:
                name = safe_name if idx == 0 else f"{stem} ({idx}){suffix}"
                candidate = day_dir / name
                if not candidate.exists():
                    try:
                        os.link(tmp_path, candidate)
                        tmp_path.unlink(missing_ok=True)
                        return candidate
                    except FileExistsError:
                        # Another process created candidate concurrently; keep probing
                        pass
                    except OSError:
                        # Fallback for filesystems without hardlink support (e.g. FAT32/exFAT)
                        if not candidate.exists():
                            tmp_path.replace(candidate)
                            return candidate
                idx += 1

    def save_stream(
        self,
        raw_filename: str,
        stream: BinaryIO,
        content_type: str = "",
    ) -> DropItem:
        """Stream an incoming upload directly to disk without buffering the whole file in RAM."""
        item_id = uuid.uuid4().hex[:12]
        _, day_dir = self._prepare_day_dir()
        tmp_path = day_dir / f".phonedrop_{item_id}.part"
        try:
            with open(tmp_path, "wb") as dst:
                shutil.copyfileobj(stream, dst, length=1024 * 1024)
            target = self._commit_temp_file(day_dir, raw_filename, tmp_path)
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
        if total_size < 0:
            raise ValueError("Invalid total_size")
        if total_chunks <= 0 or total_chunks > 10000:
            raise ValueError("Invalid total_chunks")
        self._maybe_cleanup_old_staging()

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

    def write_chunk(
        self,
        upload_id: str,
        index: int,
        data_stream: BinaryIO,
        max_chunk_bytes: int = MAX_CHUNK_BYTES,
    ) -> dict:
        """Persist a single validated chunk atomically inside staging and return progress info."""
        work_dir = self._resolve_staging_dir(upload_id)
        meta_path = work_dir / "meta.json"
        if not meta_path.exists():
            raise FileNotFoundError("Upload session expired or missing")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        total_chunks = int(meta["total_chunks"])
        if index < 0 or index >= total_chunks:
            raise ValueError(f"Chunk index out of bounds: {index} (expected 0..{total_chunks - 1})")

        part_path = work_dir / f"part_{index:06d}"
        tmp_path = work_dir / f"part_{index:06d}.{uuid.uuid4().hex[:6]}.tmp"
        written = 0
        try:
            with open(tmp_path, "wb") as dst:
                while True:
                    buf = data_stream.read(512 * 1024)
                    if not buf:
                        break
                    written += len(buf)
                    if written > max_chunk_bytes:
                        raise ValueError(f"Chunk size exceeds limit ({max_chunk_bytes} bytes)")
                    dst.write(buf)
            tmp_path.replace(part_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        done_chunks = sum(1 for entry in work_dir.iterdir() if entry.name.startswith("part_") and not entry.name.endswith(".tmp"))
        return {
            "filename": meta["filename"],
            "total_size": int(meta["total_size"]),
            "done_chunks": done_chunks,
            "total_chunks": total_chunks,
        }

    def abort_chunked_upload(self, upload_id: str) -> bool:
        """Delete staging files for a cancelled or failed chunked upload."""
        work_dir = self._resolve_staging_dir(upload_id)
        if not work_dir.exists():
            return False
        shutil.rmtree(work_dir, ignore_errors=True)
        return True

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
        _, day_dir = self._prepare_day_dir()
        tmp_merged = day_dir / f".phonedrop_{item_id}.part"
        try:
            with open(tmp_merged, "wb") as dst:
                for idx in range(total_chunks):
                    with open(work_dir / f"part_{idx:06d}", "rb") as src:
                        shutil.copyfileobj(src, dst, length=1024 * 1024)
            target = self._commit_temp_file(day_dir, meta["filename"], tmp_merged)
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
        (self.thumbs_dir / f"{removed.id}.preview.jpg").unlink(missing_ok=True)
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
                    (self.thumbs_dir / f"{old.id}.preview.jpg").unlink(missing_ok=True)
            self._save_history_locked()

    def _resolve_staging_dir(self, upload_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
            raise ValueError("Invalid upload_id")
        return self.staging_dir / upload_id

    def _maybe_cleanup_old_staging(self, max_age_seconds: int = 86400) -> None:
        now = time.time()
        if now - self._last_staging_cleanup >= STAGING_CLEANUP_INTERVAL_S:
            self._cleanup_old_staging(max_age_seconds=max_age_seconds)

    def _cleanup_old_staging(self, max_age_seconds: int = 86400) -> None:
        now = time.time()
        self._last_staging_cleanup = now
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
