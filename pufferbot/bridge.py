"""Мост с расширением браузера: WebSocket /ws/ext на локальном сервере.

Подключение принимается только от нашего расширения: Origin должен быть
chrome-extension://<ID>, где ID вычисляется из поля "key" в extension/manifest.json.
Обычные сайты, открытые в браузере, подключиться к локальному серверу не могут.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

log = logging.getLogger("pufferbot.bridge")

EXTENSION_DIR = Path(__file__).resolve().parent.parent / "extension"

Message = dict[str, Any]
MessageHandler = Callable[[Message], Awaitable[None]]


def extension_id_from_key(key_b64: str) -> str:
    """ID расширения Chrome по публичному ключу из manifest.json."""
    digest = hashlib.sha256(base64.b64decode(key_b64)).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def extension_origin(manifest_path: Path = EXTENSION_DIR / "manifest.json") -> str:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    return f"chrome-extension://{extension_id_from_key(manifest['key'])}"


class ExtensionBridge:
    def __init__(
        self,
        allowed_origin: str,
        handler: MessageHandler,
        greeting: Callable[[], list[Message]] = list,
    ) -> None:
        self.allowed_origin = allowed_origin
        self.handler = handler
        self.greeting = greeting
        self.connections: set[WebSocket] = set()

    async def endpoint(self, ws: WebSocket) -> None:
        origin = ws.headers.get("origin")
        if origin != self.allowed_origin:
            log.warning("Отклонено подключение с Origin %r", origin)
            await ws.close(code=1008)
            return
        await ws.accept()
        self.connections.add(ws)
        log.info("Расширение подключено")
        try:
            for msg in self.greeting():
                await ws.send_json(msg)
            while True:
                msg = await ws.receive_json()
                if not isinstance(msg, dict):
                    continue
                try:
                    await self.handler(msg)
                except Exception:
                    log.exception("Ошибка обработки сообщения %r", msg.get("type"))
        except WebSocketDisconnect:
            pass
        finally:
            self.connections.discard(ws)
            log.info("Расширение отключилось")

    async def broadcast(self, msg: Message) -> None:
        for ws in list(self.connections):
            try:
                await ws.send_json(msg)
            except Exception:
                self.connections.discard(ws)
