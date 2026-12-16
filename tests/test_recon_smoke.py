"""Smoke-тест инструмента разведки на поддельной странице (без сети, headless)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.async_api import Error as PlaywrightError, async_playwright  # noqa: E402

from pufferbot.recon import Recon  # noqa: E402

FAKE_URL = "https://krillion.io/room/TEST"
FAKE_HTML = """<!doctype html><html><body>
<div id="game"><p class="prompt">waiting</p>
<form id="login"><input name="u"><input type="password" name="pw"></form>
<input class="answer" type="text"></div></body></html>"""


async def _scenario(tmp: Path) -> list[dict]:
    recon = Recon(tmp / "log.jsonl", tmp / "snaps", ["krillion.io"])
    recon.open()
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch()
        except PlaywrightError as exc:
            pytest.skip(f"Chromium не установлен: {exc}")
        context = await browser.new_context()
        await context.route("**/*", lambda route: route.fulfill(
            status=200, content_type="text/html", body=FAKE_HTML))
        await recon.attach(context)
        page = await context.new_page()
        await page.goto(FAKE_URL)

        await page.evaluate("document.querySelector('.prompt').textContent = 'Name a country ending in -ia'")
        await page.fill("input[type=password]", "hunter2")
        await page.focus("input[type=password]")
        await page.keyboard.press("Enter")
        await page.fill(".answer", "Bolivia")
        await page.focus(".answer")
        await page.keyboard.press("Enter")
        await page.keyboard.press("F8")
        for _ in range(50):
            if recon.snapshots:
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.5)  # дождаться сброса склеенных событий
        await browser.close()
    recon.close()
    return [json.loads(line) for line in (tmp / "log.jsonl").read_text().splitlines()]


def test_recon_logs_dom_and_snapshots(tmp_path: Path) -> None:
    events = asyncio.run(_scenario(tmp_path))
    raw = json.dumps(events, ensure_ascii=False)

    assert "Name a country ending in -ia" in raw, "смена текста вопроса не записана"
    enters = [e for e in events if e["k"] == "enter"]
    assert any(e.get("value") == "Bolivia" for e in enters), "Enter в поле ответа не записан"
    assert "hunter2" not in raw, "пароль попал в лог"

    snaps = [e for e in events if e["k"] == "snapshot"]
    assert snaps, "снапшот по F8 не сделан"
    snap_dir = Path(snaps[0]["dir"])
    assert (snap_dir / "page.html").exists()
    assert (snap_dir / "screen.png").exists()
    meta = (snap_dir / "meta.json").read_text()
    assert "hunter2" not in meta, "пароль попал в снапшот"
