"""Comprehensive verification tests for PhoneDrop."""

from __future__ import annotations

import concurrent.futures
import io
import socket
import sys
from collections import namedtuple
from pathlib import Path

import cv2
import numpy as np
import pillow_heif
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phonedrop import clipboard_win
from phonedrop.config import AppConfig, get_data_dir, get_static_dir
from phonedrop.network import discover_lan_interfaces, filter_lan_interfaces
from phonedrop.qrcode_gen import generate_qr
from phonedrop.server import ServerState, create_app
from phonedrop.storage import StorageManager, sanitize_filename

FakeAddr = namedtuple("FakeAddr", ["family", "address", "netmask"])
FakeStat = namedtuple("FakeStat", ["isup"])


def test_qr_code_decodes_accurately_with_opencv() -> None:
    detector = cv2.QRCodeDetector()
    samples = [
        "http://192.168.1.10:8765/?t=AbCdEfGh1234",
        "http://192.168.1.105:8765/?t=very_long_token_xyz_0123456789_abcdef",
        "http://10.0.0.18:9000/?t=hello-world-qr-test-version-check-1234567890",
        "PhoneDrop 测试中文编码 UTF-8 URL 192.168.1.10",
    ]
    for text in samples:
        qr = generate_qr(text)
        png_bytes = qr.to_png_bytes(box_size=8, quiet_zone=4)
        arr = np.frombuffer(png_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        decoded, points, _ = detector.detectAndDecode(img)
        assert points is not None
        assert decoded == text
        svg = qr.to_svg()
        assert svg.startswith("<svg ") and "<rect " in svg


def test_network_filtering_excludes_virtual_and_link_local() -> None:
    if_addrs = {
        "xray_tun": [FakeAddr(socket.AF_INET, "172.18.0.1", "255.255.255.252")],
        "蓝牙网络连接": [FakeAddr(socket.AF_INET, "169.254.187.31", "255.255.0.0")],
        "本地连接* 12": [FakeAddr(socket.AF_INET, "169.254.192.164", "255.255.0.0")],
        "vEthernet (WSL)": [FakeAddr(socket.AF_INET, "172.24.0.1", "255.255.240.0")],
        "以太网": [FakeAddr(socket.AF_INET, "192.168.1.20", "255.255.255.0")],
        "WLAN": [FakeAddr(socket.AF_INET, "192.168.1.99", "255.255.255.0")],
    }
    if_stats = {name: FakeStat(True) for name in if_addrs}
    filtered = filter_lan_interfaces(if_addrs, if_stats)
    names = [item.name for item in filtered]
    assert names == ["WLAN", "以太网"]

    live = discover_lan_interfaces()
    live_names = {item.name for item in live}
    assert "xray_tun" not in live_names
    assert all(not item.ip.startswith("169.254.") for item in live)


def test_storage_lossless_dedup_exif_and_chunked_merge(tmp_path: Path) -> None:
    save_dir = tmp_path / "saved"
    thumbs_dir = tmp_path / "thumbs"
    staging_dir = tmp_path / "staging"
    history_path = tmp_path / "history.json"
    mgr = StorageManager(save_dir, history_path=history_path, thumbs_dir=thumbs_dir, staging_dir=staging_dir)

    assert sanitize_filename("../../secret.jpg") == "secret.jpg"
    assert sanitize_filename("CON.png") == "_CON.png"
    assert sanitize_filename('a<b>c:d"e|f*g?.mp4') == "a_b_c_d_e_f_g_.mp4"

    # Build JPEG 100x50 with EXIF orientation=6 (90 deg rotated -> thumbnail should be portrait 50x100)
    img = Image.new("RGB", (100, 50), (30, 144, 255))
    exif = img.getexif()
    exif[274] = 6  # Orientation: Rotate 90 CW
    raw_buf = io.BytesIO()
    img.save(raw_buf, format="JPEG", exif=exif, quality=95)
    raw_bytes = raw_buf.getvalue()

    item1 = mgr.save_stream("photo.jpg", io.BytesIO(raw_bytes), "image/jpeg")
    item2 = mgr.save_stream("photo.jpg", io.BytesIO(raw_bytes), "image/jpeg")
    assert item1.saved_path is not None and item2.saved_path is not None
    assert Path(item1.saved_path).name == "photo.jpg"
    assert Path(item2.saved_path).name == "photo (1).jpg"
    assert Path(item1.saved_path).read_bytes() == raw_bytes
    assert item1.width == 50 and item1.height == 100
    assert (thumbs_dir / item1.thumb_filename).exists()

    # Chunked upload verification
    big_payload = b"PHONEDROP_CHUNK_" * 60000  # ~960 KB
    part_size = 300000
    parts = [big_payload[i : i + part_size] for i in range(0, len(big_payload), part_size)]
    upload_id = mgr.init_chunked_upload("clip.mp4", len(big_payload), len(parts), "video/mp4")
    for idx, chunk in enumerate(parts):
        progress = mgr.write_chunk(upload_id, idx, io.BytesIO(chunk))
        assert progress["done_chunks"] == idx + 1
        assert progress["total_chunks"] == len(parts)
    video_item = mgr.complete_chunked_upload(upload_id)
    assert video_item.saved_path is not None
    assert Path(video_item.saved_path).read_bytes() == big_payload
    assert not (staging_dir / upload_id).exists()


def test_concurrent_same_filename_uploads_never_overwrite(tmp_path: Path) -> None:
    mgr = StorageManager(
        tmp_path / "saved",
        history_path=tmp_path / "history.json",
        thumbs_dir=tmp_path / "thumbs",
        staging_dir=tmp_path / "staging",
    )

    def _upload_one(idx: int) -> tuple[str, bytes]:
        payload = f"unique-photo-payload-{idx}-".encode("utf-8") * 64
        item = mgr.save_stream("image.jpg", io.BytesIO(payload), "image/jpeg")
        assert item.saved_path is not None
        return item.saved_path, payload

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_upload_one, range(12)))

    saved_paths = [p for p, _ in results]
    assert len(set(saved_paths)) == 12
    for path_str, expected in results:
        assert Path(path_str).read_bytes() == expected


def test_chunk_bounds_size_limit_and_abort(tmp_path: Path) -> None:
    mgr = StorageManager(
        tmp_path / "saved",
        history_path=tmp_path / "history.json",
        thumbs_dir=tmp_path / "thumbs",
        staging_dir=tmp_path / "staging",
    )

    upload_id = mgr.init_chunked_upload("video.mp4", 1024, 2, "video/mp4")

    # Out-of-bounds indices must raise ValueError
    for bad_idx in (-1, 2, 99):
        try:
            mgr.write_chunk(upload_id, bad_idx, io.BytesIO(b"abc"))
            assert False, f"Expected ValueError for bad index {bad_idx}"
        except ValueError:
            pass

    # Oversized chunk must be rejected and leave no temp file behind
    try:
        mgr.write_chunk(upload_id, 0, io.BytesIO(b"x" * 2048), max_chunk_bytes=1024)
        assert False, "Expected ValueError for oversized chunk"
    except ValueError:
        pass

    assert mgr.abort_chunked_upload(upload_id) is True
    assert not (tmp_path / "staging" / upload_id).exists()


def test_config_frozen_and_env_data_dir(tmp_path: Path, monkeypatch) -> None:
    custom = tmp_path / "custom-data"
    monkeypatch.setenv("PHONEDROP_DATA_DIR", str(custom))
    assert get_data_dir() == custom

    monkeypatch.delenv("PHONEDROP_DATA_DIR", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    assert get_data_dir() == tmp_path / "LocalAppData" / "PhoneDrop"
    assert get_static_dir() == tmp_path / "bundle" / "phonedrop" / "static"


def test_server_auth_isolation_heic_preview_progress_and_auto_copy(tmp_path: Path, monkeypatch) -> None:
    cfg = AppConfig(
        port=8765,
        token="mobile-secret-123",
        save_dir=str(tmp_path / "drops"),
        auto_copy_text=False,
        auto_copy_image=False,
    )
    mgr = StorageManager(
        cfg.save_dir,
        history_path=tmp_path / "history.json",
        thumbs_dir=tmp_path / "thumbs",
        staging_dir=tmp_path / "staging",
    )
    shown = {"called": False}
    copied_images: list[str] = []
    copied_file_batches: list[list[str]] = []
    monkeypatch.setattr(clipboard_win, "copy_image_to_clipboard", lambda path: copied_images.append(str(path)))
    monkeypatch.setattr(clipboard_win, "copy_files_to_clipboard", lambda paths: copied_file_batches.append([str(p) for p in paths]))

    state = ServerState(
        config=cfg,
        storage=mgr,
        port=8765,
        desktop_secret="desktop-secret-xyz",
        allow_testclient=True,
        on_show_window=lambda: shown.__setitem__("called", True),
        config_path=tmp_path / "config.json",
    )
    app = create_app(state)
    client = TestClient(app)

    assert client.get("/api/ping").json()["ok"] is True

    # Mobile unauthorized rejected
    assert client.get("/m").status_code == 403
    assert client.get("/m?t=wrong").status_code == 403
    assert client.get("/api/mobile/session?t=wrong").status_code == 403

    # Mobile valid token works
    assert client.get("/m?t=mobile-secret-123").status_code == 200
    assert client.get("/api/mobile/session?t=mobile-secret-123").status_code == 200

    # Mobile token CANNOT access desktop endpoints or history
    assert client.get("/api/desktop/state?s=mobile-secret-123").status_code == 403
    assert client.get("/api/desktop/state").status_code == 403

    # Desktop valid secret works
    st = client.get("/api/desktop/state?s=desktop-secret-xyz")
    assert st.status_code == 200
    assert st.json()["token"] == "mobile-secret-123"
    assert st.json()["auto_copy_image"] is False
    assert client.post("/api/desktop/show?s=wrong").status_code == 403
    assert client.post("/api/desktop/show?s=desktop-secret-xyz").status_code == 200
    assert shown["called"] is True

    # Enable auto_copy_image setting via desktop API
    upd = client.post(
        "/api/desktop/settings?s=desktop-secret-xyz",
        json={"auto_copy_image": True},
    )
    assert upd.status_code == 200 and upd.json()["auto_copy_image"] is True

    # Simulated LAN IP cannot hit desktop endpoint even with desktop secret
    state.allow_testclient = False
    assert client.get("/api/desktop/state?s=desktop-secret-xyz").status_code == 403
    state.allow_testclient = True

    # Mobile upload + WebSocket realtime broadcast + auto_copy_image + ping/pong heartbeat
    img = Image.new("RGB", (64, 64), (10, 200, 120))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    with client.websocket_connect("/ws/desktop?s=desktop-secret-xyz") as ws:
        ws.send_text("ping")
        assert ws.receive_json() == {"type": "pong"}

        up = client.post(
            "/api/mobile/upload?t=mobile-secret-123",
            files={"file": ("shot.png", png_bytes, "image/png")},
        )
        assert up.status_code == 200
        assert up.json()["auto_copied"] is True
        assert len(copied_images) == 1
        item_id = up.json()["item_id"]
        event = ws.receive_json()
        assert event["type"] == "item_added"
        assert event["auto_copied"] is True
        assert event["item"]["id"] == item_id

        # Chunked upload progress broadcast via WebSocket
        payload = b"ABCDEF" * 100
        init_r = client.post(
            "/api/mobile/chunk/init?t=mobile-secret-123",
            json={"filename": "vid.mp4", "size": len(payload), "total_chunks": 2, "content_type": "video/mp4"},
        )
        uid = init_r.json()["upload_id"]
        ev_start = ws.receive_json()
        assert ev_start["type"] == "upload_progress" and ev_start["status"] == "started"

        assert client.post(
            "/api/mobile/chunk/part?t=mobile-secret-123",
            data={"upload_id": uid, "index": "5"},
            files={"chunk": ("bad", b"123", "application/octet-stream")},
        ).status_code == 400
        assert client.post(
            "/api/mobile/chunk/part?t=mobile-secret-123",
            data={"upload_id": uid, "index": "0"},
            files={"chunk": ("p0", payload[:300], "application/octet-stream")},
        ).status_code == 200
        ev_p0 = ws.receive_json()
        assert ev_p0["type"] == "upload_progress" and ev_p0["done_chunks"] == 1

        assert client.post(
            "/api/mobile/chunk/part?t=mobile-secret-123",
            data={"upload_id": uid, "index": "1"},
            files={"chunk": ("p1", payload[300:], "application/octet-stream")},
        ).status_code == 200
        ev_p1 = ws.receive_json()
        assert ev_p1["type"] == "upload_progress" and ev_p1["done_chunks"] == 2

        comp_r = client.post(
            "/api/mobile/chunk/complete?t=mobile-secret-123",
            json={"upload_id": uid},
        )
        assert comp_r.status_code == 200
        vid_id = comp_r.json()["item_id"]
        ev_done = ws.receive_json()
        assert ev_done["type"] == "upload_progress" and ev_done["status"] == "completed"
        ev_vid = ws.receive_json()
        assert ev_vid["type"] == "item_added" and ev_vid["item"]["id"] == vid_id

    # Thumb & file served only to desktop secret
    assert client.get(f"/media/thumb/{item_id}?s=desktop-secret-xyz").status_code == 200
    assert client.get(f"/media/thumb/{item_id}?s=wrong").status_code == 403
    assert client.get(f"/media/file/{item_id}?s=desktop-secret-xyz").content == png_bytes
    assert client.get(f"/media/file/{vid_id}?s=desktop-secret-xyz").content == payload

    # HEIC upload: lossless .heic saved on disk, thumbnail decoded, /media/preview transcoded to JPEG
    heif_file = pillow_heif.from_pillow(Image.new("RGB", (80, 60), (220, 80, 40)))
    heic_buf = io.BytesIO()
    heif_file.save(heic_buf)
    heic_bytes = heic_buf.getvalue()

    heic_up = client.post(
        "/api/mobile/upload?t=mobile-secret-123",
        files={"file": ("IMG_0001.HEIC", heic_bytes, "image/heic")},
    )
    assert heic_up.status_code == 200
    heic_id = heic_up.json()["item_id"]
    heic_item = mgr.get_item(heic_id)
    assert heic_item is not None
    assert heic_item.width == 80 and heic_item.height == 60
    assert Path(heic_item.saved_path).read_bytes() == heic_bytes

    prev_resp = client.get(f"/media/preview/{heic_id}?s=desktop-secret-xyz")
    assert prev_resp.status_code == 200
    assert prev_resp.headers["content-type"].startswith("image/jpeg")
    assert "max-age=3600" in prev_resp.headers.get("cache-control", "")
    cache_file = tmp_path / "thumbs" / f"{heic_id}.preview.jpg"
    assert cache_file.exists()
    with Image.open(io.BytesIO(prev_resp.content)) as decoded_prev:
        assert decoded_prev.size == (80, 60)
    # Second request hits cached preview JPEG
    prev_resp2 = client.get(f"/media/preview/{heic_id}?s=desktop-secret-xyz")
    assert prev_resp2.status_code == 200 and prev_resp2.content == cache_file.read_bytes()

    # Batch copy & batch delete
    batch_cp = client.post(
        "/api/desktop/items/batch-copy?s=desktop-secret-xyz",
        json={"item_ids": [item_id, heic_id]},
    )
    assert batch_cp.status_code == 200
    assert batch_cp.json()["mode"] == "files" and batch_cp.json()["count"] == 2
    assert len(copied_file_batches) == 1 and len(copied_file_batches[0]) == 2

    batch_del = client.post(
        "/api/desktop/items/batch-delete?s=desktop-secret-xyz",
        json={"item_ids": [heic_id]},
    )
    assert batch_del.status_code == 200 and batch_del.json()["deleted"] == 1
    assert not cache_file.exists()

    # Chunk abort test
    abort_init = client.post(
        "/api/mobile/chunk/init?t=mobile-secret-123",
        json={"filename": "cancel.mp4", "size": 100, "total_chunks": 1, "content_type": "video/mp4"},
    )
    abort_uid = abort_init.json()["upload_id"]
    abort_r = client.post(
        "/api/mobile/chunk/abort?t=mobile-secret-123",
        json={"upload_id": abort_uid},
    )
    assert abort_r.status_code == 200 and abort_r.json()["removed"] is True

    # Rotate token invalidates old mobile token
    rot = client.post("/api/desktop/rotate-token?s=desktop-secret-xyz").json()
    assert rot["token"] != "mobile-secret-123"
    assert client.get("/api/mobile/session?t=mobile-secret-123").status_code == 403
    assert client.get(f"/api/mobile/session?t={rot['token']}").status_code == 200
