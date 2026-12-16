"""Typer: команда расширению «введи и отправь ответ» и ожидание подтверждения."""

from __future__ import annotations

import asyncio
import itertools
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

Send = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class TypeAck:
    ok: bool
    how: str          # "button" | "enter" | причина отказа: "off", "not_private", "not_my_turn", …, "timeout"
    t_cmd: float      # время отправки команды (time.time())
    t_page: int | None = None  # время ввода на странице, мс


class Typer:
    def __init__(self, send: Send, ack_timeout_s: float = 1.5) -> None:
        self._send = send
        self._ack_timeout_s = ack_timeout_s
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}

    async def type(self, answer: str) -> TypeAck:
        cmd_id = next(self._ids)
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[cmd_id] = fut
        t_cmd = time.time()
        try:
            await self._send({"type": "type", "id": cmd_id, "answer": answer})
            msg = await asyncio.wait_for(fut, self._ack_timeout_s)
        except TimeoutError:
            return TypeAck(False, "timeout", t_cmd)
        finally:
            self._pending.pop(cmd_id, None)
        return TypeAck(bool(msg.get("ok")), str(msg.get("how") or ""), t_cmd, msg.get("t"))

    def on_ack(self, msg: dict[str, Any]) -> None:
        fut = self._pending.get(msg.get("id"))  # type: ignore[arg-type]
        if fut and not fut.done():
            fut.set_result(msg)
