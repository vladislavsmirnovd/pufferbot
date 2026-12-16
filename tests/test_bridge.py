"""Мост с расширением и запись разведки — без браузера."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pufferbot.bridge import extension_id_from_key, extension_origin
from pufferbot.recon import Recon, build_app

ORIGIN = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
PNG_1PX = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)).decode()


@pytest.fixture
def recon(tmp_path: Path) -> Recon:
    r = Recon(tmp_path / "log.jsonl", tmp_path / "snaps")
    r.open()
    yield r
    r.close()


def _events(recon: Recon) -> list[dict]:
    return [json.loads(line) for line in recon.log_path.read_text().splitlines()]


def test_extension_id_matches_manifest_key() -> None:
    origin = extension_origin()
    assert origin.startswith("chrome-extension://")
    ext_id = origin.removeprefix("chrome-extension://")
    assert len(ext_id) == 32 and set(ext_id) <= set("abcdefghijklmnop")
    assert extension_id_from_key(base64.b64encode(b"x").decode()) != ext_id


def test_foreign_origin_rejected(recon: Recon) -> None:
    client = TestClient(build_app(recon, ORIGIN))
    for headers in ({"origin": "https://evil.example"}, {}):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/ext", headers=headers) as ws:
                ws.receive_json()


def test_events_and_snapshot_written(recon: Recon) -> None:
    client = TestClient(build_app(recon, ORIGIN))
    with client.websocket_connect("/ws/ext", headers={"origin": ORIGIN}) as ws:
        greeting = ws.receive_json()
        assert greeting["type"] == "config" and greeting["mode"] == "recon"
        assert "QUESTION" in greeting["selectors"]

        ws.send_json({"type": "events", "frame": "https://krillion.io/party", "tab": 7,
                      "events": [{"k": "text", "t": 1, "p": "div.q", "new": "Name a fish"}]})
        snap = "1797460000000-7"
        ws.send_json({"type": "snap-start", "snap": snap, "tab": 7, "url": "https://krillion.io/party"})
        ws.send_json({"type": "snapshot", "snap": snap, "top": True, "frame": "https://krillion.io/party",
                      "html": "<html>q</html>", "state": {"inputs": []}})
        ws.send_json({"type": "screenshot", "snap": snap, "png": "data:image/png;base64," + PNG_1PX})
        ws.send_json({"type": "snapshot", "snap": "../../etc-1", "top": True, "html": "x"})
        ws.send_json({"type": "ping"})

    events = _events(recon)
    assert any(e.get("new") == "Name a fish" and e["tab"] == 7 for e in events)
    snap_events = [e for e in events if e["k"] == "snapshot"]
    assert len(snap_events) == 1
    snap_dir = Path(snap_events[0]["dir"])
    assert snap_dir.parent == recon.snapshots_dir
    assert (snap_dir / "page.html").read_text() == "<html>q</html>"
    assert (snap_dir / "screen.png").read_bytes().startswith(b"\x89PNG")
    meta = json.loads((snap_dir / "meta.json").read_text())
    assert meta["screenshot"] == "screen.png" and meta["frames"][0]["top"] is True
