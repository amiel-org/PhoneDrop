"""FastAPI HTTP + WebSocket server for PhoneDrop (strict desktop/mobile privilege split)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hmac
import secrets
import socket
from pathlib import Path
from typing import Any, Callable, Optional

import anyio
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import clipboard_win
from .config import AppConfig, CONFIG_PATH, get_static_dir, save_config
from .network import discover_lan_interfaces, pick_default_interface
from .qrcode_gen import generate_qr
from .storage import BROWSER_UNSUPPORTED_IMAGE_EXTS, DropItem, StorageManager, render_preview_jpeg, sanitize_filename

STATIC_DIR = get_static_dir()
MOBILE_DIR = STATIC_DIR / "mobile"
DESKTOP_DIR = STATIC_DIR / "desktop"
CHUNK_SIZE_BYTES = 4 * 1024 * 1024  # 4 MiB chunks for reliable large video transfers


class ChunkInitRequest(BaseModel):
    filename: str
    size: int
    total_chunks: int
    content_type: str = ""


class ChunkCompleteRequest(BaseModel):
    upload_id: str


class ChunkAbortRequest(BaseModel):
    upload_id: str


class MobileTextRequest(BaseModel):
    text: str


class SelectNicRequest(BaseModel):
    name: str


class UpdateSettingsRequest(BaseModel):
    save_dir: Optional[str] = None
    auto_copy_text: Optional[bool] = None
    auto_copy_image: Optional[bool] = None


class BatchItemsRequest(BaseModel):
    item_ids: list[str]


class ServerState:
    """Shared mutable server state bridged between FastAPI, WebSockets, and Desktop UI."""

    def __init__(
        self,
        config: AppConfig,
        storage: StorageManager,
        port: int,
        desktop_secret: Optional[str] = None,
        allow_testclient: bool = False,
        folder_picker: Optional[Callable[[], Optional[str]]] = None,
        on_item_received: Optional[Callable[[DropItem], None]] = None,
        on_show_window: Optional[Callable[[], None]] = None,
        config_path: Path = CONFIG_PATH,
    ) -> None:
        self.config = config
        self.storage = storage
        self.port = port
        self.config_path = config_path
        self.desktop_secret = desktop_secret or secrets.token_urlsafe(18)
        self.allow_testclient = allow_testclient
        self.folder_picker = folder_picker
        self.on_item_received = on_item_received
        self.on_show_window = on_show_window
        self.ws_clients: set[WebSocket] = set()
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    def get_network_snapshot(self) -> dict[str, Any]:
        interfaces = discover_lan_interfaces()
        selected = pick_default_interface(interfaces, self.config.preferred_nic)
        if selected and selected.name != self.config.preferred_nic:
            # Keep user preference if still missing temporarily, otherwise reflect active choice
            pass
        qr_url = f"http://{selected.ip}:{self.port}/?t={self.config.token}" if selected else ""
        qr_svg = generate_qr(qr_url).to_svg() if qr_url else ""
        return {
            "interfaces": [item.to_dict() for item in interfaces],
            "selected_nic": selected.name if selected else None,
            "selected_ip": selected.ip if selected else None,
            "port": self.port,
            "qr_url": qr_url,
            "qr_svg": qr_svg,
        }

    def get_desktop_state(self) -> dict[str, Any]:
        net = self.get_network_snapshot()
        return {
            **net,
            "token": self.config.token,
            "save_dir": str(self.storage.save_dir),
            "auto_copy_text": self.config.auto_copy_text,
            "auto_copy_image": self.config.auto_copy_image,
            "pc_name": socket.gethostname(),
            "items": self.storage.list_items(),
        }

    async def broadcast(self, event: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.ws_clients):
            try:
                await ws.send_json(event)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)


def _is_loopback_host(host: Optional[str], allow_testclient: bool) -> bool:
    if host in ("127.0.0.1", "::1", "localhost"):
        return True
    if allow_testclient and host == "testclient":
        return True
    return False


def _verify_desktop(request: Request, state: ServerState, secret_param: Optional[str] = None) -> None:
    client_host = request.client.host if request.client else None
    if not _is_loopback_host(client_host, state.allow_testclient):
        raise HTTPException(status_code=403, detail="Desktop API restricted to localhost")
    provided = request.headers.get("x-desktop-secret") or secret_param or ""
    if not hmac.compare_digest(provided, state.desktop_secret):
        raise HTTPException(status_code=403, detail="Invalid desktop secret")


def _verify_mobile(request: Request, state: ServerState, token_param: Optional[str] = None) -> None:
    provided = request.headers.get("x-phonedrop-token") or token_param or ""
    if not provided or not hmac.compare_digest(provided, state.config.token):
        raise HTTPException(status_code=403, detail="Invalid or expired pairing token")


def _invalid_token_html() -> HTMLResponse:
    html = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>口令已失效 - PhoneDrop</title>
<style>body{font-family:system-ui,-apple-system,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:24px;}
.card{max-width:380px;background:#1e293b;border:1px solid #334155;border-radius:18px;padding:28px;text-align:center;}
h1{font-size:20px;margin:0 0 10px;color:#f87171;}p{font-size:14px;line-height:1.6;color:#94a3b8;margin:0;}</style>
</head><body><div class="card"><h1>访问口令无效或已刷新</h1>
<p>请打开电脑端 PhoneDrop，用手机系统相机或浏览器重新扫描屏幕上的最新二维码。</p></div></body></html>"""
    return HTMLResponse(content=html, status_code=403)


async def _maybe_auto_copy_image(state: ServerState, item: DropItem) -> bool:
    if not state.config.auto_copy_image or item.kind != "image" or not item.saved_path:
        return False
    try:
        await anyio.to_thread.run_sync(clipboard_win.copy_image_to_clipboard, item.saved_path)
        return True
    except Exception:
        return False


def create_app(state: ServerState) -> FastAPI:
    """Create configured FastAPI application."""

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        state.loop = asyncio.get_running_loop()
        yield

    app = FastAPI(title="PhoneDrop", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.pd = state

    app.mount("/static/mobile", StaticFiles(directory=str(MOBILE_DIR)), name="mobile_static")
    app.mount("/static/desktop", StaticFiles(directory=str(DESKTOP_DIR)), name="desktop_static")

    @app.get("/api/ping")
    async def ping() -> dict[str, Any]:
        return {"ok": True, "app": "PhoneDrop"}

    @app.get("/", response_model=None)
    async def root_entry(
        request: Request,
        t: Optional[str] = Query(default=None),
        s: Optional[str] = Query(default=None),
    ) -> Response:
        if t is not None:
            if not hmac.compare_digest(t, state.config.token):
                return _invalid_token_html()
            return FileResponse(MOBILE_DIR / "index.html")
        client_host = request.client.host if request.client else None
        if _is_loopback_host(client_host, state.allow_testclient) and s and hmac.compare_digest(s, state.desktop_secret):
            return FileResponse(DESKTOP_DIR / "index.html")
        return _invalid_token_html()

    @app.get("/m", response_model=None)
    async def mobile_page(t: Optional[str] = Query(default=None)) -> Response:
        if not t or not hmac.compare_digest(t, state.config.token):
            return _invalid_token_html()
        return FileResponse(MOBILE_DIR / "index.html")

    @app.get("/desktop/", response_model=None)
    async def desktop_page(request: Request, s: Optional[str] = Query(default=None)) -> Response:
        _verify_desktop(request, state, s)
        return FileResponse(DESKTOP_DIR / "index.html")

    # ---------------- Mobile Write-Only APIs ----------------

    @app.get("/api/mobile/session")
    async def mobile_session(request: Request, t: Optional[str] = Query(default=None)) -> dict[str, Any]:
        _verify_mobile(request, state, t)
        return {
            "ok": True,
            "chunk_size": CHUNK_SIZE_BYTES,
            "pc_name": socket.gethostname(),
        }

    @app.post("/api/mobile/upload")
    async def mobile_upload(
        request: Request,
        file: UploadFile = File(...),
        t: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_mobile(request, state, t)
        filename = file.filename or "capture.jpg"
        content_type = file.content_type or ""
        try:
            item = await anyio.to_thread.run_sync(
                state.storage.save_stream,
                filename,
                file.file,
                content_type,
            )
        finally:
            await file.close()
        copied = await _maybe_auto_copy_image(state, item)
        await state.broadcast({"type": "item_added", "item": item.to_dict(), "auto_copied": copied})
        if state.on_item_received:
            state.on_item_received(item)
        return {
            "ok": True,
            "item_id": item.id,
            "filename": item.filename,
            "size": item.size,
            "auto_copied": copied,
        }

    @app.post("/api/mobile/chunk/init")
    async def mobile_chunk_init(
        body: ChunkInitRequest,
        request: Request,
        t: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_mobile(request, state, t)
        try:
            upload_id = await anyio.to_thread.run_sync(
                state.storage.init_chunked_upload,
                body.filename,
                body.size,
                body.total_chunks,
                body.content_type,
            )
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err))
        await state.broadcast(
            {
                "type": "upload_progress",
                "upload_id": upload_id,
                "filename": sanitize_filename(body.filename),
                "size": body.size,
                "done_chunks": 0,
                "total_chunks": body.total_chunks,
                "status": "started",
            }
        )
        return {"ok": True, "upload_id": upload_id}

    @app.post("/api/mobile/chunk/part")
    async def mobile_chunk_part(
        request: Request,
        upload_id: str = Form(...),
        index: int = Form(...),
        chunk: UploadFile = File(...),
        t: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_mobile(request, state, t)
        try:
            progress = await anyio.to_thread.run_sync(state.storage.write_chunk, upload_id, index, chunk.file)
        except (ValueError, FileNotFoundError) as err:
            raise HTTPException(status_code=400, detail=str(err))
        finally:
            await chunk.close()
        await state.broadcast(
            {
                "type": "upload_progress",
                "upload_id": upload_id,
                "filename": progress["filename"],
                "size": progress["total_size"],
                "done_chunks": progress["done_chunks"],
                "total_chunks": progress["total_chunks"],
                "status": "uploading",
            }
        )
        return {"ok": True, "index": index}

    @app.post("/api/mobile/chunk/abort")
    async def mobile_chunk_abort(
        body: ChunkAbortRequest,
        request: Request,
        t: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_mobile(request, state, t)
        try:
            removed = await anyio.to_thread.run_sync(state.storage.abort_chunked_upload, body.upload_id)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err))
        await state.broadcast(
            {
                "type": "upload_progress",
                "upload_id": body.upload_id,
                "status": "aborted",
            }
        )
        return {"ok": True, "removed": removed}

    @app.post("/api/mobile/chunk/complete")
    async def mobile_chunk_complete(
        body: ChunkCompleteRequest,
        request: Request,
        t: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_mobile(request, state, t)
        try:
            item = await anyio.to_thread.run_sync(state.storage.complete_chunked_upload, body.upload_id)
        except (ValueError, FileNotFoundError) as err:
            raise HTTPException(status_code=400, detail=str(err))
        copied = await _maybe_auto_copy_image(state, item)
        await state.broadcast(
            {
                "type": "upload_progress",
                "upload_id": body.upload_id,
                "status": "completed",
            }
        )
        await state.broadcast({"type": "item_added", "item": item.to_dict(), "auto_copied": copied})
        if state.on_item_received:
            state.on_item_received(item)
        return {
            "ok": True,
            "item_id": item.id,
            "filename": item.filename,
            "size": item.size,
            "auto_copied": copied,
        }

    @app.post("/api/mobile/text")
    async def mobile_text(
        body: MobileTextRequest,
        request: Request,
        t: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_mobile(request, state, t)
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Text cannot be empty")
        item = await anyio.to_thread.run_sync(state.storage.add_text_item, text)
        copied = False
        if state.config.auto_copy_text:
            try:
                await anyio.to_thread.run_sync(clipboard_win.copy_text_to_clipboard, text)
                copied = True
            except Exception:
                copied = False
        await state.broadcast({"type": "item_added", "item": item.to_dict(), "auto_copied": copied})
        if state.on_item_received:
            state.on_item_received(item)
        return {"ok": True, "item_id": item.id, "auto_copied": copied}

    # ---------------- Desktop Localhost-Only APIs ----------------

    @app.get("/api/desktop/state")
    async def desktop_state(request: Request, s: Optional[str] = Query(default=None)) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        return state.get_desktop_state()

    @app.post("/api/desktop/show")
    async def desktop_show_window(request: Request, s: Optional[str] = Query(default=None)) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        if state.on_show_window:
            await anyio.to_thread.run_sync(state.on_show_window)
        return {"ok": True}

    @app.post("/api/desktop/select-nic")
    async def desktop_select_nic(
        body: SelectNicRequest,
        request: Request,
        s: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        state.config.preferred_nic = body.name
        save_config(state.config, state.config_path)
        snapshot = state.get_network_snapshot()
        await state.broadcast({"type": "network_changed", **snapshot})
        return snapshot

    @app.post("/api/desktop/refresh-nics")
    async def desktop_refresh_nics(request: Request, s: Optional[str] = Query(default=None)) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        snapshot = state.get_network_snapshot()
        await state.broadcast({"type": "network_changed", **snapshot})
        return snapshot

    @app.post("/api/desktop/rotate-token")
    async def desktop_rotate_token(request: Request, s: Optional[str] = Query(default=None)) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        state.config.token = secrets.token_urlsafe(12)
        save_config(state.config, state.config_path)
        snapshot = state.get_network_snapshot()
        payload = {"token": state.config.token, **snapshot}
        await state.broadcast({"type": "token_rotated", **payload})
        return payload

    @app.post("/api/desktop/settings")
    async def desktop_update_settings(
        body: UpdateSettingsRequest,
        request: Request,
        s: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        if body.save_dir is not None:
            resolved = state.storage.set_save_dir(body.save_dir)
            state.config.save_dir = str(resolved)
        if body.auto_copy_text is not None:
            state.config.auto_copy_text = bool(body.auto_copy_text)
        if body.auto_copy_image is not None:
            state.config.auto_copy_image = bool(body.auto_copy_image)
        save_config(state.config, state.config_path)
        return {
            "ok": True,
            "save_dir": str(state.storage.save_dir),
            "auto_copy_text": state.config.auto_copy_text,
            "auto_copy_image": state.config.auto_copy_image,
        }

    @app.post("/api/desktop/pick-folder")
    async def desktop_pick_folder(request: Request, s: Optional[str] = Query(default=None)) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        if not state.folder_picker:
            return {"ok": False, "save_dir": str(state.storage.save_dir)}
        picked = await anyio.to_thread.run_sync(state.folder_picker)
        if picked:
            resolved = state.storage.set_save_dir(picked)
            state.config.save_dir = str(resolved)
            save_config(state.config, state.config_path)
            await state.broadcast({"type": "settings_changed", "save_dir": str(resolved)})
            return {"ok": True, "changed": True, "save_dir": str(resolved)}
        return {"ok": True, "changed": False, "save_dir": str(state.storage.save_dir)}

    @app.post("/api/desktop/open-save-dir")
    async def desktop_open_save_dir(request: Request, s: Optional[str] = Query(default=None)) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        await anyio.to_thread.run_sync(clipboard_win.open_in_explorer, state.storage.save_dir, False)
        return {"ok": True}

    @app.post("/api/desktop/items/batch-copy")
    async def desktop_batch_copy_items(
        body: BatchItemsRequest,
        request: Request,
        s: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        if not body.item_ids:
            raise HTTPException(status_code=400, detail="No items selected")
        file_paths: list[str] = []
        texts: list[str] = []
        for item_id in body.item_ids:
            item = state.storage.get_item(item_id)
            if not item:
                continue
            if item.kind == "text":
                if item.text_preview:
                    texts.append(item.text_preview)
            elif item.saved_path and Path(item.saved_path).exists():
                file_paths.append(item.saved_path)
        if file_paths:
            await anyio.to_thread.run_sync(clipboard_win.copy_files_to_clipboard, file_paths)
            return {"ok": True, "mode": "files", "count": len(file_paths)}
        if texts:
            await anyio.to_thread.run_sync(clipboard_win.copy_text_to_clipboard, "\n\n".join(texts))
            return {"ok": True, "mode": "text", "count": len(texts)}
        raise HTTPException(status_code=404, detail="Selected files not found")

    @app.post("/api/desktop/items/batch-delete")
    async def desktop_batch_delete_items(
        body: BatchItemsRequest,
        request: Request,
        delete_file: bool = Query(default=False),
        s: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        if not body.item_ids:
            return {"ok": True, "deleted": 0, "ids": []}
        removed_ids: list[str] = []
        for item_id in body.item_ids:
            ok = await anyio.to_thread.run_sync(state.storage.delete_item, item_id, delete_file)
            if ok:
                removed_ids.append(item_id)
        if removed_ids:
            await state.broadcast({"type": "items_deleted", "ids": removed_ids})
        return {"ok": True, "deleted": len(removed_ids), "ids": removed_ids}

    @app.post("/api/desktop/items/{item_id}/copy")
    async def desktop_copy_item(
        item_id: str,
        request: Request,
        mode: str = Query(default="auto"),
        s: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        item = state.storage.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        if item.kind == "text":
            await anyio.to_thread.run_sync(clipboard_win.copy_text_to_clipboard, item.text_preview or "")
            return {"ok": True, "mode": "text"}
        if not item.saved_path or not Path(item.saved_path).exists():
            raise HTTPException(status_code=404, detail="Local file missing")
        if mode == "file" or item.kind != "image":
            await anyio.to_thread.run_sync(clipboard_win.copy_files_to_clipboard, [item.saved_path])
            return {"ok": True, "mode": "file"}
        await anyio.to_thread.run_sync(clipboard_win.copy_image_to_clipboard, item.saved_path)
        return {"ok": True, "mode": "image"}

    @app.post("/api/desktop/items/{item_id}/open-location")
    async def desktop_open_item_location(
        item_id: str,
        request: Request,
        s: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        item = state.storage.get_item(item_id)
        if not item or not item.saved_path:
            raise HTTPException(status_code=404, detail="Item file not found")
        path = Path(item.saved_path)
        if not path.exists():
            await anyio.to_thread.run_sync(clipboard_win.open_in_explorer, state.storage.save_dir, False)
            return {"ok": True, "fallback": True}
        await anyio.to_thread.run_sync(clipboard_win.open_in_explorer, path, True)
        return {"ok": True}

    @app.delete("/api/desktop/items/{item_id}")
    async def desktop_delete_item(
        item_id: str,
        request: Request,
        delete_file: bool = Query(default=False),
        s: Optional[str] = Query(default=None),
    ) -> dict[str, Any]:
        _verify_desktop(request, state, s)
        ok = await anyio.to_thread.run_sync(state.storage.delete_item, item_id, delete_file)
        if not ok:
            raise HTTPException(status_code=404, detail="Item not found")
        await state.broadcast({"type": "item_deleted", "id": item_id})
        return {"ok": True}

    @app.get("/media/thumb/{item_id}", response_model=None)
    async def media_thumb(
        item_id: str,
        request: Request,
        s: Optional[str] = Query(default=None),
    ) -> Response:
        _verify_desktop(request, state, s)
        item = state.storage.get_item(item_id)
        if not item or not item.thumb_filename:
            raise HTTPException(status_code=404, detail="Thumbnail not found")
        thumb_path = state.storage.thumbs_dir / item.thumb_filename
        if not thumb_path.exists():
            raise HTTPException(status_code=404, detail="Thumbnail file missing")
        return FileResponse(thumb_path, media_type="image/jpeg")

    @app.get("/media/preview/{item_id}", response_model=None)
    async def media_preview(
        item_id: str,
        request: Request,
        s: Optional[str] = Query(default=None),
    ) -> Response:
        """Serve browser-viewable image preview (transcoding HEIC/HEIF/TIFF to JPEG on the fly)."""
        _verify_desktop(request, state, s)
        item = state.storage.get_item(item_id)
        if not item or not item.saved_path:
            raise HTTPException(status_code=404, detail="File not found")
        file_path = Path(item.saved_path)
        if not file_path.exists():
            raise HTTPException(status_code=404, detail="File missing on disk")
        cache_headers = {"Cache-Control": "private, max-age=3600"}
        if item.kind == "image" and file_path.suffix.lower() in BROWSER_UNSUPPORTED_IMAGE_EXTS:
            cache_path = state.storage.thumbs_dir / f"{item.id}.preview.jpg"
            try:
                if cache_path.exists() and cache_path.stat().st_mtime >= file_path.stat().st_mtime:
                    return FileResponse(cache_path, media_type="image/jpeg", headers=cache_headers)
                jpeg_bytes = await anyio.to_thread.run_sync(render_preview_jpeg, file_path)
                tmp_cache = state.storage.thumbs_dir / f"{item.id}.preview.{secrets.token_hex(4)}.tmp"
                tmp_cache.write_bytes(jpeg_bytes)
                tmp_cache.replace(cache_path)
            except Exception as err:
                raise HTTPException(status_code=500, detail=f"Preview transcode failed: {err}")
            return Response(content=jpeg_bytes, media_type="image/jpeg", headers=cache_headers)
        return FileResponse(file_path, media_type=item.mime_type, headers=cache_headers)

    @app.get("/media/file/{item_id}", response_model=None)
    async def media_file(
        item_id: str,
        request: Request,
        s: Optional[str] = Query(default=None),
    ) -> Response:
        _verify_desktop(request, state, s)
        item = state.storage.get_item(item_id)
        if not item or not item.saved_path:
            raise HTTPException(status_code=404, detail="File not found")
        file_path = Path(item.saved_path)
        if not file_path.exists():
            raise HTTPException(status_code=404, detail="File missing on disk")
        return FileResponse(file_path, media_type=item.mime_type)

    @app.websocket("/ws/desktop")
    async def desktop_ws(websocket: WebSocket, s: Optional[str] = Query(default=None)) -> None:
        client_host = websocket.client.host if websocket.client else None
        if not _is_loopback_host(client_host, state.allow_testclient) or not s or not hmac.compare_digest(
            s, state.desktop_secret
        ):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        state.ws_clients.add(websocket)
        try:
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_json({"type": "pong"})
        except WebSocketDisconnect:
            state.ws_clients.discard(websocket)
        except Exception:
            state.ws_clients.discard(websocket)

    return app
