"""Фаза 0: разведка DOM игры через расширение браузера.

Запуск:  uv run python -m pufferbot.recon

Поднимает локальный сервер (127.0.0.1, порт из [panel]). Расширение из папки
extension/, установленное в обычный Chrome, присылает изменения DOM страницы игры
(пишутся в recon_log.jsonl) и снапшоты по F8 (HTML фреймов, состояние полей и кнопок,
скриншот) в recon_snapshots/.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

import uvicorn
from fastapi import FastAPI

from pufferbot import selectors
from pufferbot.bridge import Connection, ExtensionBridge, Message, extension_origin
from pufferbot.config import load_settings

log = logging.getLogger("pufferbot.recon")

SNAP_ID = re.compile(r"^\d{10,16}-\d{1,10}$")
PNG_PREFIX = "data:image/png;base64,"


def _now_ms() -> int:
    return int(time.time() * 1000)


class Recon:
    """Принимает сообщения расширения и пишет лог и снапшоты на диск."""

    def __init__(self, log_path: Path, snapshots_dir: Path) -> None:
        self.log_path = log_path
        self.snapshots_dir = snapshots_dir
        self._fh: TextIO | None = None
        self._snaps: dict[str, dict[str, Any]] = {}
        self.events = 0
        self.snapshots = 0

    def open(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self._fh = self.log_path.open("a", encoding="utf-8", buffering=1)
        self.write({"k": "session", "t": _now_ms()})

    def close(self) -> None:
        if self._fh:
            self.write({"k": "session_end", "t": _now_ms()})
            self._fh.close()
            self._fh = None

    def write(self, event: dict[str, Any]) -> None:
        if self._fh is None:
            return
        event.setdefault("rt", _now_ms())
        self._fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.events += 1

    async def handle(self, msg: Message, conn: Connection | None = None) -> None:
        kind = msg.get("type")
        if kind == "events":
            rt = _now_ms()
            for ev in msg.get("events", []):
                if isinstance(ev, dict):
                    ev.update(rt=rt, frame=msg.get("frame"), tab=msg.get("tab"))
                    self.write(ev)
        elif kind == "snap-start":
            snap = self._snap(msg.get("snap"))
            if snap:
                snap["meta"].update(url=msg.get("url"), tab=msg.get("tab"))
                self._save_meta(snap)
                self.write({"k": "snapshot", "t": _now_ms(), "dir": str(snap["dir"])})
                self.snapshots += 1
                log.info("Снапшот: %s", snap["dir"])
        elif kind == "snapshot":
            snap = self._snap(msg.get("snap"))
            if snap:
                name = "page.html" if msg.get("top") else f"frame_{len(snap['meta']['frames'])}.html"
                (snap["dir"] / name).write_text(str(msg.get("html", "")), encoding="utf-8")
                snap["meta"]["frames"].append(
                    {"html": name, "url": msg.get("frame"), "top": bool(msg.get("top")),
                     "state": msg.get("state")}
                )
                self._save_meta(snap)
        elif kind == "screenshot":
            snap = self._snap(msg.get("snap"))
            if snap:
                png = msg.get("png")
                if isinstance(png, str) and png.startswith(PNG_PREFIX):
                    (snap["dir"] / "screen.png").write_bytes(base64.b64decode(png[len(PNG_PREFIX):]))
                    snap["meta"]["screenshot"] = "screen.png"
                else:
                    snap["meta"]["screenshot_error"] = msg.get("error")
                    log.warning("Без скриншота: %s (кликните по значку расширения на вкладке игры)",
                                msg.get("error"))
                self._save_meta(snap)
        elif kind == "hello":
            self.write({"k": "ext_hello", "t": _now_ms(), "version": msg.get("version")})
        elif kind == "ping":
            pass
        else:
            self.write({"k": "unknown", "t": _now_ms(), "type": kind})

    def _snap(self, snap_id: Any) -> dict[str, Any] | None:
        if not isinstance(snap_id, str) or not SNAP_ID.match(snap_id):
            log.warning("Некорректный id снапшота: %r", snap_id)
            return None
        if snap_id not in self._snaps:
            ms, tab = snap_id.split("-")
            stamp = datetime.fromtimestamp(int(ms) / 1000).strftime("%Y%m%d-%H%M%S-%f")[:-3]
            out = self.snapshots_dir / f"{stamp}_tab{tab}"
            out.mkdir(parents=True, exist_ok=True)
            self._snaps[snap_id] = {"dir": out, "meta": {"t": int(ms), "frames": []}}
        return self._snaps[snap_id]

    @staticmethod
    def _save_meta(snap: dict[str, Any]) -> None:
        (snap["dir"] / "meta.json").write_text(
            json.dumps(snap["meta"], ensure_ascii=False, indent=2), encoding="utf-8"
        )


def build_app(recon: Recon, allowed_origin: str) -> FastAPI:
    def greeting() -> list[Message]:
        return [{"type": "config", "mode": "recon", "selectors": selectors.as_dict()}]

    bridge = ExtensionBridge(allowed_origin, recon.handle, greeting)
    app = FastAPI(title="PufferBot recon")
    app.add_api_websocket_route("/ws/ext", bridge.endpoint)
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = load_settings()
    argparse.ArgumentParser(description="Фаза 0: разведка DOM игры через расширение").parse_args()

    recon = Recon(settings.recon.log_file, settings.recon.snapshots_dir)
    recon.open()
    app = build_app(recon, extension_origin())
    log.info(
        "Сервер разведки: ws://%s:%d/ws/ext\n"
        "  1. В Chrome с установленным расширением PufferBot откройте krillion.io/party,\n"
        "     пройдите капчу и войдите в приватную комнату по коду.\n"
        "  2. Кликните по значку расширения: должно быть «подключён» (это же разрешит скриншоты).\n"
        "  3. Играйте; F8 в окне игры — снапшот. Ctrl+C здесь — завершить.",
        settings.panel.host, settings.panel.port,
    )
    try:
        uvicorn.run(app, host=settings.panel.host, port=settings.panel.port,
                    log_level="warning", ws_max_size=32 * 1024 * 1024)
    finally:
        recon.close()
        log.info("Готово: событий %d, снапшотов %d. Лог: %s, снапшоты: %s",
                 recon.events, recon.snapshots, recon.log_path, recon.snapshots_dir)


if __name__ == "__main__":
    main()
