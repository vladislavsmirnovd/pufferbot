"""Точка входа: uv run python -m pufferbot [--mode off|suggest|auto]

Поднимает локальный сервер для расширения и прогревает модель. Одна программа ведёт сколько
угодно вкладок игры, в том числе из разных браузеров. Управление — в боковой панели расширения
(значок PufferBot); запасной вариант — команды в терминале: a — Auto, s — Suggest, o — Off
(для всех вкладок), 1…9 — отправить кандидата во вкладке, где сейчас мой ход.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from pufferbot.app import App
from pufferbot.config import load_settings

log = logging.getLogger("pufferbot")

HELP = "Команды: a — Auto, s — Suggest, o — Off, 1…9 — отправить кандидата, ? — помощь"


def build_server(app: App, read_stdin: bool) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        warm = asyncio.create_task(app.warmup())
        if read_stdin:
            loop.add_reader(sys.stdin, lambda: _on_line(app, sys.stdin.readline()))
            log.info(HELP)
        try:
            yield
        finally:
            if read_stdin:
                loop.remove_reader(sys.stdin)
            warm.cancel()
            await app.solver.aclose()

    server = FastAPI(title="PufferBot", lifespan=lifespan)
    server.add_api_websocket_route("/ws/ext", app.bridge.endpoint)
    return server


def _on_line(app: App, line: str) -> None:
    cmd = line.strip().lower()
    if cmd in ("a", "auto"):
        asyncio.ensure_future(app.set_mode_all("auto"))
    elif cmd in ("s", "suggest"):
        asyncio.ensure_future(app.set_mode_all("suggest"))
    elif cmd in ("o", "off"):
        asyncio.ensure_future(app.set_mode_all("off"))
    elif cmd.isdigit():
        asyncio.ensure_future(app.send_candidate(int(cmd)))
    elif cmd:
        log.info(HELP)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load_settings()
    parser = argparse.ArgumentParser(description="PufferBot")
    parser.add_argument("--mode", choices=["off", "suggest", "auto"], default=settings.bot.mode)
    args = parser.parse_args()

    app = App(settings)
    app.default_mode = args.mode
    log.info("PufferBot: режим %s, модель %s, сервер ws://%s:%d/ws/ext",
             args.mode, settings.llm.model, settings.panel.host, settings.panel.port)
    log.info("Откройте krillion.io/party в Chrome с расширением PufferBot; панель — по клику на значок "
             "расширения. Бот работает только в приватной комнате. Пауза в окне игры: Ctrl+Shift+P.")
    uvicorn.run(build_server(app, sys.stdin.isatty()), host=settings.panel.host,
                port=settings.panel.port, log_level="warning", ws_max_size=32 * 1024 * 1024)


if __name__ == "__main__":
    main()
