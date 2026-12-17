"""Мост с расширением браузера: WebSocket /ws/ext на локальном сервере.

Подключение принимается только от нашего расширения: Origin должен быть
chrome-extension://<ID>, где ID вычисляется из поля "key" в extension/manifest.json.
Обычные сайты, открытые в браузере, подключиться к локальному серверу не могут.
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

log = logging.getLogger("pufferbot.bridge")

EXTENSION_DIR = Path(__file__).resolve().parent.parent / "extension"

Message = dict[str, Any]
_conn_ids = itertools.count(1)


@dataclass(eq=False)
class Connection:
    """Одно подключение расширения. client — постоянный ID экземпляра расширения (профиля
    браузера) из hello; до hello и у старых версий расширения — ID этого подключения."""

    ws: WebSocket
    client: str = field(default_factory=lambda: f"conn-{next(_conn_ids)}")


MessageHandler = Callable[[Message, Connection], Awaitable[None]]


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
        on_hello: Callable[[Connection], Awaitable[None]] | None = None,
    ) -> None:
        self.allowed_origin = allowed_origin
        self.handler = handler
        self.greeting = greeting
        self.on_hello = on_hello
        self.connections: set[Connection] = set()

    async def endpoint(self, ws: WebSocket) -> None:
        origin = ws.headers.get("origin")
        if origin != self.allowed_origin:
            log.warning("Отклонено подключение с Origin %r", origin)
            await ws.close(code=1008)
            return
        await ws.accept()
        conn = Connection(ws)
        self.connections.add(conn)
        log.info("Расширение подключено")
        try:
            for msg in self.greeting():
                await ws.send_json(msg)
            while True:
                msg = await ws.receive_json()
                if not isinstance(msg, dict):
                    continue
                try:
                    if msg.get("type") == "hello":
                        if isinstance(msg.get("client"), str) and msg["client"]:
                            conn.client = msg["client"][:64]
                        log.info("Расширение %s, клиент %s", msg.get("version"), conn.client)
                        if self.on_hello:
                            await self.on_hello(conn)
                    await self.handler(msg, conn)
                except Exception:
                    log.exception("Ошибка обработки сообщения %r", msg.get("type"))
        except WebSocketDisconnect:
            pass
        finally:
            self.connections.discard(conn)
            log.info("Расширение отключилось (клиент %s)", conn.client)

    async def _send(self, conn: Connection, msg: Message) -> None:
        try:
            await conn.ws.send_json(msg)
        except Exception:
            self.connections.discard(conn)

    async def broadcast(self, msg: Message) -> None:
        for conn in list(self.connections):
            await self._send(conn, msg)

    async def send_to(self, client: str, msg: Message) -> bool:
        """Отправить всем подключениям одного клиента (обычно одно). False — клиента нет."""
        targets = [c for c in self.connections if c.client == client]
        for conn in targets:
            await self._send(conn, msg)
        return bool(targets)
