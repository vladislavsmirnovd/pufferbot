"""Сквозной тест Фазы 2: расширение в Chromium + App + поддельная игра + подменённая LLM.

Поддельная игра повторяет DOM Puffer Party (docs/GAME_NOTES.md) и принимает только «Bolivia».
LLM отвечает ["China", "Russia", "Bolivia", "Kenya"] на «country ending in -ia»:
бот должен отбросить China и Kenya (буквенное условие), получить «no echo» на Russia
и сразу попробовать Bolivia (SPEC п. 7.2). Сеть не используется.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest

pytest.importorskip("playwright")
import uvicorn  # noqa: E402
from playwright.async_api import Error as PlaywrightError, async_playwright  # noqa: E402

from pufferbot.__main__ import build_server  # noqa: E402
from pufferbot.app import App  # noqa: E402
from pufferbot.bridge import EXTENSION_DIR, extension_origin  # noqa: E402
from pufferbot.config import Settings  # noqa: E402
from pufferbot.solver import Solver  # noqa: E402

PROMPT = "Name a country ending in -ia"

FAKE_GAME = """<!doctype html><html><body>
<div class="ds-root pf-root" data-mode="lobby" data-phase="preview">
 <div class="ds-stage">
  <div class="ds-hud">
   <button class="ds-pod ds-px pf-room-privacy" aria-label="Room TEST: __PRIVACY__"><div class="label">X</div></button>
   <div class="ds-hud-mid"><div class="ds-prompt-count pf-hud-label">LOBBY</div></div>
  </div>
  <div class="ds-card ds-px"><div class="rnd">CATEGORY 1</div><div class="prompt"></div></div>
  <div class="pf-world"><div class="pf-ring">
   <div class="pf-seat me" id="me"><div class="pf-seat-in"><div class="pf-say ds-chip"></div><div class="pf-plate"><b class="pf-name">ed</b></div></div></div>
   <div class="pf-seat" id="crab"><div class="pf-seat-in"><div class="pf-say ds-chip"></div><div class="pf-plate"><b class="pf-name">crab</b></div></div></div>
  </div></div>
 </div>
 <div id="toast"></div>
 <div class="ds-dock"><div class="ds-dock-inner">
  <div class="ds-input-col"><input class="ds-input" placeholder="wait for the puffer…"></div>
  <button class="ds-dive-btn">SEND</button>
 </div></div>
</div>
<script>
 const $ = (s) => document.querySelector(s);
 window.game = { accept: ["bolivia"], sent: [] };
 window.startRound = (prompt) => {
   const root = $(".pf-root");
   root.dataset.mode = "round"; root.dataset.phase = "answering";
   $(".pf-hud-label").textContent = "CATEGORY 1";
   $(".prompt").textContent = prompt;
   $("#me").classList.add("hold");
   $(".ds-input").placeholder = "your puffer — type!";
 };
 const submit = () => {
   const input = $(".ds-input"), v = input.value.trim();
   if (!v) return;
   game.sent.push(v); input.value = "";
   setTimeout(() => {
     if (game.accept.includes(v.toLowerCase())) {
       const say = $("#me .pf-say"); say.textContent = v; say.className = "pf-say ds-chip on ok";
       $("#me").classList.remove("hold"); $("#crab").classList.add("hold");
       input.placeholder = "crab is up…";
     } else {
       $("#toast").innerHTML = '<div class="ds-reject">“' + v + '”: no echo. keep going</div>';
       setTimeout(() => { $("#toast").innerHTML = ""; }, 300);
     }
   }, 100);
 };
 $(".ds-dive-btn").addEventListener("click", submit);
</script></body></html>"""


def _fake_llm() -> httpx.AsyncClient:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:4b-instruct"}, {"name": "qwen2.5:7b"}]})
        lines = [{"message": {"content": '["China", "Russia", "Bolivia", "Kenya"'}, "done": False},
                 {"message": {"content": ""}, "done": True, "eval_count": 10, "eval_duration": 10**8}]
        return httpx.Response(200, content="".join(json.dumps(x) + "\n" for x in lines).encode())
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://llm")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run(tmp: Path, privacy: str, pause: bool = False) -> tuple[list[str], App]:
    settings = Settings(bot={"mode": "auto", "rarity": 0.0, "turns_log": tmp / "turns.jsonl"})
    app = App(settings, solver=Solver(settings.llm, client=_fake_llm()), origin=extension_origin())
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_server(app, read_stdin=False),
                                           host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        if server.started:
            break
        time.sleep(0.1)

    async def scenario() -> list[str]:
        async with async_playwright() as pw:
            try:
                ctx = await pw.chromium.launch_persistent_context(
                    str(tmp / "profile"), channel="chromium", headless=True,
                    args=[f"--disable-extensions-except={EXTENSION_DIR}", f"--load-extension={EXTENSION_DIR}"],
                )
            except PlaywrightError as exc:
                pytest.skip(f"Chromium недоступен: {exc}")
            try:
                sw = ctx.service_workers[0] if ctx.service_workers else await ctx.wait_for_event("serviceworker")
                await sw.evaluate(f"chrome.storage.local.set({{serverUrl: 'ws://127.0.0.1:{port}/ws/ext'}})")
                await ctx.route("https://krillion.io/**", lambda r: r.fulfill(
                    status=200, content_type="text/html; charset=utf-8", body=FAKE_GAME.replace("__PRIVACY__", privacy)))
                page = await ctx.new_page()
                await page.goto("https://krillion.io/party/TEST")
                for _ in range(100):  # расширение подключилось и прислало состояние
                    if app.watcher.state.privacy:
                        break
                    await asyncio.sleep(0.05)
                if pause:
                    await page.keyboard.press("Control+Shift+KeyP")
                    await asyncio.sleep(0.3)
                await page.evaluate("(p) => startRound(p)", PROMPT)
                for _ in range(80):
                    if await page.evaluate("game.sent.includes('Bolivia')"):
                        break
                    await asyncio.sleep(0.05)
                await asyncio.sleep(0.5)
                return await page.evaluate("game.sent")
            finally:
                await ctx.close()

    try:
        return asyncio.run(scenario()), app
    finally:
        server.should_exit = True
        thread.join(5)


def test_auto_retries_until_accepted(tmp_path: Path) -> None:
    sent, app = _run(tmp_path, "private. Make room public")
    assert sent == ["Russia", "Bolivia"], "China/Kenya не проходят условие, Russia — «no echo», затем Bolivia"
    turns = [json.loads(line) for line in (tmp_path / "turns.jsonl").read_text().splitlines()]
    assert len(turns) == 1 and turns[0]["accepted"] is True
    assert [(a["answer"], a["result"], a.get("reason")) for a in turns[0]["attempts"]] == [
        ("Russia", "rejected", "not_found"), ("Bolivia", "accepted", None)]
    assert turns[0]["turn_to_send_ms"] < 2000


def test_public_room_stays_off(tmp_path: Path) -> None:
    sent, app = _run(tmp_path, "public")
    assert sent == [] and app.effective_mode == "off"


def test_pause_hotkey(tmp_path: Path) -> None:
    sent, app = _run(tmp_path, "private. Make room public", pause=True)
    assert sent == [] and app.requested_mode == "off"


def test_server_started_after_page(tmp_path: Path) -> None:
    """Вкладка игры открыта раньше сервера: расширение должно подключиться само."""
    settings = Settings(bot={"mode": "suggest", "turns_log": tmp_path / "turns.jsonl"})
    app = App(settings, solver=Solver(settings.llm, client=_fake_llm()), origin=extension_origin())
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_server(app, read_stdin=False),
                                           host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)

    async def scenario() -> bool:
        async with async_playwright() as pw:
            try:
                ctx = await pw.chromium.launch_persistent_context(
                    str(tmp_path / "profile"), channel="chromium", headless=True,
                    args=[f"--disable-extensions-except={EXTENSION_DIR}", f"--load-extension={EXTENSION_DIR}"],
                )
            except PlaywrightError as exc:
                pytest.skip(f"Chromium недоступен: {exc}")
            try:
                sw = ctx.service_workers[0] if ctx.service_workers else await ctx.wait_for_event("serviceworker")
                await sw.evaluate(f"chrome.storage.local.set({{serverUrl: 'ws://127.0.0.1:{port}/ws/ext'}})")
                await ctx.route("https://krillion.io/**", lambda r: r.fulfill(
                    status=200, content_type="text/html; charset=utf-8",
                    body=FAKE_GAME.replace("__PRIVACY__", "private. Make room public")))
                page = await ctx.new_page()
                await page.goto("https://krillion.io/party/TEST")
                await asyncio.sleep(2.5)       # сервера ещё нет — попытки подключения падают
                assert not await sw.evaluate("state.connected")
                thread.start()                 # теперь сервер появился
                for _ in range(160):           # переподключение с паузой до 5 с
                    if app.watcher.state.privacy:
                        return True
                    await asyncio.sleep(0.05)
                return False
            finally:
                await ctx.close()

    try:
        assert asyncio.run(scenario()), "расширение не подключилось к серверу, запущенному позже вкладки"
    finally:
        server.should_exit = True
        if thread.is_alive():
            thread.join(5)


def test_side_panel(tmp_path: Path) -> None:
    """Боковая панель: показывает вопрос и кандидатов, отправляет по клику (Suggest), включает Auto."""
    settings = Settings(bot={"mode": "suggest", "rarity": 0.0, "turns_log": tmp_path / "turns.jsonl"})
    app = App(settings, solver=Solver(settings.llm, client=_fake_llm()), origin=extension_origin())
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_server(app, read_stdin=False),
                                           host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    ext_id = extension_origin().removeprefix("chrome-extension://")

    async def scenario() -> dict[str, object]:
        async with async_playwright() as pw:
            try:
                ctx = await pw.chromium.launch_persistent_context(
                    str(tmp_path / "profile"), channel="chromium", headless=True,
                    args=[f"--disable-extensions-except={EXTENSION_DIR}", f"--load-extension={EXTENSION_DIR}"],
                )
            except PlaywrightError as exc:
                pytest.skip(f"Chromium недоступен: {exc}")
            try:
                sw = ctx.service_workers[0] if ctx.service_workers else await ctx.wait_for_event("serviceworker")
                await sw.evaluate(f"chrome.storage.local.set({{serverUrl: 'ws://127.0.0.1:{port}/ws/ext'}})")
                await ctx.route("https://krillion.io/**", lambda r: r.fulfill(
                    status=200, content_type="text/html; charset=utf-8",
                    body=FAKE_GAME.replace("__PRIVACY__", "private. Make room public")))
                game = await ctx.new_page()
                await game.goto("https://krillion.io/party/TEST")
                panel = await ctx.new_page()
                await panel.goto(f"chrome-extension://{ext_id}/sidepanel.html")
                await panel.wait_for_selector("#sRoom.ok", timeout=10000)
                out: dict[str, object] = {"room": await panel.text_content("#sRoom")}

                await game.evaluate("(p) => startRound(p)", PROMPT)
                await panel.wait_for_selector(".cand:not([disabled]) >> text=Russia", timeout=10000)
                out["question"] = await panel.text_content("#question")
                out["skip"] = await panel.locator(".cand.skip .t").all_text_contents()

                await panel.click(".cand >> text=Russia")          # Suggest: отправка по клику
                await panel.wait_for_selector("#lastBody >> text=no echo", timeout=5000)
                out["last"] = await panel.text_content("#lastBody")
                out["sent_class"] = await panel.get_attribute(".cand:has-text('Russia')", "class")

                await panel.click("button[data-mode=auto]")        # Auto: бот сам добирает
                await panel.wait_for_selector("#lastBody >> text=принят", timeout=5000)
                out["sent"] = await game.evaluate("game.sent")
                out["mode_on"] = await panel.get_attribute("button[data-mode=auto]", "class")

                out["models"] = await panel.locator("#model option").all_text_contents()
                await panel.fill("#rarity", "70")
                await panel.dispatch_event("#rarity", "change")
                await asyncio.sleep(0.3)
                return out
            finally:
                await ctx.close()

    try:
        out = asyncio.run(scenario())
    finally:
        server.should_exit = True
        thread.join(5)
    assert out["room"] == "приватная"
    assert out["question"] == PROMPT
    assert set(out["skip"]) == {"China", "Kenya"}
    assert "no echo" in str(out["last"]) and "sent" in str(out["sent_class"])
    assert any(e["text"] == "Отказ: «Russia» — not_found" for e in app.events)
    assert out["sent"] == ["Russia", "Bolivia"]
    assert "on" in str(out["mode_on"]) and app.requested_mode == "auto"
    assert app.rarity == pytest.approx(0.7)
    assert out["models"] == ["qwen2.5:7b", "qwen3:4b-instruct"]
