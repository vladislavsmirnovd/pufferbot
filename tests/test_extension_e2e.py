"""Сквозной тест: настоящее расширение в Chromium → локальный сервер разведки.

Страница krillion.io подменяется поддельной через route — в сеть ничего не уходит.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("playwright")
import uvicorn  # noqa: E402
from playwright.async_api import Error as PlaywrightError, async_playwright  # noqa: E402

from pufferbot.bridge import EXTENSION_DIR, extension_origin  # noqa: E402
from pufferbot.recon import Recon, build_app  # noqa: E402

FAKE_HTML = """<!doctype html><html><body>
<div class="pf-root"><p class="prompt">waiting</p>
<form id="login"><input name="u"><input type="password" name="pw"></form>
<input class="answer" type="text"></div></body></html>"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _scenario(port: int, profile: Path, recon: Recon) -> None:
    async with async_playwright() as pw:
        try:
            ctx = await pw.chromium.launch_persistent_context(
                str(profile), channel="chromium", headless=True,
                args=[f"--disable-extensions-except={EXTENSION_DIR}", f"--load-extension={EXTENSION_DIR}"],
            )
        except PlaywrightError as exc:
            pytest.skip(f"Chromium недоступен: {exc}")
        try:
            sw = ctx.service_workers[0] if ctx.service_workers else await ctx.wait_for_event("serviceworker")
            assert sw.url.startswith(extension_origin()), "ID расширения не совпал с ключом"
            # Событие, «записанное» минуту назад, пока сервер не был запущен: не должно дойти.
            await sw.evaluate(
                "forward({type: 'events', frame: 'x', events: [{k: 'stale-marker'}]});"
                "queue[queue.length - 1].at -= 60000;"
            )
            await sw.evaluate(f"chrome.storage.local.set({{serverUrl: 'ws://127.0.0.1:{port}/ws/ext'}})")

            await ctx.route("https://krillion.io/**", lambda r: r.fulfill(
                status=200, content_type="text/html", body=FAKE_HTML))
            page = await ctx.new_page()
            await page.goto("https://krillion.io/party")

            for _ in range(100):
                if any('"ext_hello"' in l for l in recon.log_path.read_text().splitlines()):
                    break
                await asyncio.sleep(0.1)

            await page.evaluate("document.querySelector('.prompt').textContent = 'Name a country ending in -ia'")
            await page.fill("input[type=password]", "hunter2")
            await page.focus("input[type=password]")
            await page.keyboard.press("Enter")
            await page.fill(".answer", "Bolivia")
            await page.focus(".answer")
            await page.keyboard.press("Enter")
            await page.keyboard.press("F8")

            for _ in range(100):
                if recon.snapshots and list(recon.snapshots_dir.glob("*/page.html")):
                    break
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.5)
        finally:
            await ctx.close()


def test_extension_to_server(tmp_path: Path) -> None:
    recon = Recon(tmp_path / "log.jsonl", tmp_path / "snaps")
    recon.open()
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_app(recon, extension_origin()),
                                           host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        if server.started:
            break
        time.sleep(0.1)
    try:
        asyncio.run(_scenario(port, tmp_path / "profile", recon))
    finally:
        server.should_exit = True
        thread.join(5)
        recon.close()

    events = [json.loads(l) for l in recon.log_path.read_text().splitlines()]
    raw = json.dumps(events, ensure_ascii=False)
    assert any(e["k"] == "ext_hello" for e in events), "расширение не подключилось к серверу"
    assert "Name a country ending in -ia" in raw, "смена текста вопроса не записана"
    assert any(e["k"] == "enter" and e.get("value") == "Bolivia" for e in events)
    assert "hunter2" not in raw, "пароль попал в лог"
    assert "stale-marker" not in raw, "устаревшее событие из очереди дошло до сервера"

    snaps = [e for e in events if e["k"] == "snapshot"]
    assert snaps, "снапшот по F8 не сделан"
    snap_dir = Path(snaps[0]["dir"])
    assert (snap_dir / "page.html").exists()
    meta = (snap_dir / "meta.json").read_text()
    assert "hunter2" not in meta and "hunter2" not in (snap_dir / "page.html").read_text()
