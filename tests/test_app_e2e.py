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
from pufferbot.app import App, Session  # noqa: E402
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
 window.giveTurn = () => {
   $("#crab").classList.remove("hold"); $("#me").classList.add("hold");
   $(".ds-input").placeholder = "your puffer — type!";
 };
 window.startRound = (prompt, mine = true) => {
   const root = $(".pf-root");
   root.dataset.mode = "round"; root.dataset.phase = "answering";
   $(".pf-hud-label").textContent = "CATEGORY 1";
   $(".prompt").textContent = prompt;
   if (mine) giveTurn();
   else { $("#crab").classList.add("hold"); $(".ds-input").placeholder = "crab is up…"; }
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


def _one(app: App) -> Session:
    """Единственная сессия (одна вкладка игры)."""
    assert len(app.sessions) == 1, f"ожидалась одна вкладка, сессий: {len(app.sessions)}"
    return next(iter(app.sessions.values()))


def _privacy_known(app: App) -> bool:
    return any(s.watcher.state.privacy for s in app.sessions.values())


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run(tmp: Path, privacy: str, pause: bool = False) -> tuple[list[str], Session]:
    """Сценарий на одной вкладке; возвращает отправленное и сессию вкладки (снятую до закрытия
    браузера: при закрытии вкладки сессия удаляется)."""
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

    sessions: list[Session] = []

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
                    if _privacy_known(app):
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
                sessions.append(_one(app))
                return await page.evaluate("game.sent")
            finally:
                await ctx.close()

    try:
        return asyncio.run(scenario()), sessions[0]
    finally:
        server.should_exit = True
        thread.join(5)


def test_auto_retries_until_accepted(tmp_path: Path) -> None:
    sent, session = _run(tmp_path, "private. Make room public")
    assert sent == ["Russia", "Bolivia"], "China/Kenya не проходят условие, Russia — «no echo», затем Bolivia"
    turns = [json.loads(line) for line in (tmp_path / "turns.jsonl").read_text().splitlines()]
    assert len(turns) == 1 and turns[0]["accepted"] is True
    assert [(a["answer"], a["result"], a.get("reason")) for a in turns[0]["attempts"]] == [
        ("Russia", "rejected", "not_found"), ("Bolivia", "accepted", None)]
    assert turns[0]["turn_to_send_ms"] < 2000


def test_public_room_stays_off(tmp_path: Path) -> None:
    sent, session = _run(tmp_path, "public")
    assert sent == [] and session.effective_mode == "off"


def test_pause_hotkey(tmp_path: Path) -> None:
    sent, session = _run(tmp_path, "private. Make room public", pause=True)
    assert sent == [] and session.requested_mode == "off"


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
                    if _privacy_known(app):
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
                out["session"] = _one(app)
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
    assert any(e["text"] == "Отказ: «Russia» — not_found" for e in out["session"].events)
    assert out["sent"] == ["Russia", "Bolivia"]
    assert "on" in str(out["mode_on"]) and out["session"].requested_mode == "auto"
    assert out["session"].rarity == pytest.approx(0.7)
    assert out["models"] == ["qwen2.5:7b", "qwen3:4b-instruct"]


async def _browser(pw, profile: Path, port: int, me: str):  # noqa: ANN001, ANN202
    """Отдельный профиль Chromium с расширением — как второй браузер со своим аккаунтом."""
    ctx = await pw.chromium.launch_persistent_context(
        str(profile), channel="chromium", headless=True,
        args=[f"--disable-extensions-except={EXTENSION_DIR}", f"--load-extension={EXTENSION_DIR}"],
    )
    sw = ctx.service_workers[0] if ctx.service_workers else await ctx.wait_for_event("serviceworker")
    await sw.evaluate(f"chrome.storage.local.set({{serverUrl: 'ws://127.0.0.1:{port}/ws/ext'}})")
    body = FAKE_GAME.replace("__PRIVACY__", "private. Make room public").replace(">ed<", f">{me}<")
    await ctx.route("https://krillion.io/**", lambda r: r.fulfill(
        status=200, content_type="text/html; charset=utf-8", body=body))
    return ctx


async def _wait(cond, timeout: float = 8.0) -> bool:  # noqa: ANN001
    for _ in range(int(timeout / 0.05)):
        if await cond():
            return True
        await asyncio.sleep(0.05)
    return False


def test_two_browsers_one_program(tmp_path: Path) -> None:
    """Одна программа, два браузера (разные аккаунты): у каждой вкладки свой ход, вопрос и перебор."""
    settings = Settings(bot={"mode": "auto", "rarity": 0.0, "turns_log": tmp_path / "turns.jsonl"})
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
                a = await _browser(pw, tmp_path / "A", port, "ann")
                b = await _browser(pw, tmp_path / "B", port, "bob")
            except PlaywrightError as exc:
                pytest.skip(f"Chromium недоступен: {exc}")
            try:
                ga, gb = await a.new_page(), await b.new_page()
                await ga.goto("https://krillion.io/party/TEST")
                await gb.goto("https://krillion.io/party/TEST")
                assert await _wait(lambda: asyncio.sleep(0, len(app.sessions) == 2 and all(
                    s.private for s in app.sessions.values())))
                out: dict[str, object] = {
                    "clients": len({c for c, _ in app.sessions}),
                    "players": sorted(s.player or "" for s in app.sessions.values()),
                }
                # У ann — её ход, у bob — чужой: вводит только ann.
                await ga.evaluate("(p) => startRound(p, true)", PROMPT)
                await gb.evaluate("(p) => startRound(p, false)", PROMPT)
                assert await _wait(lambda: ga.evaluate("game.sent.includes('Bolivia')"))
                await asyncio.sleep(0.5)
                out["a_sent"], out["b_sent_before"] = await ga.evaluate("game.sent"), await gb.evaluate("game.sent")
                # Ход переходит к bob — его вкладка отвечает сама, по своему перебору.
                await gb.evaluate("giveTurn()")
                assert await _wait(lambda: gb.evaluate("document.querySelector('#me .pf-say.ok') !== null"))
                out["b_sent"] = await gb.evaluate("game.sent")
                # Панель каждого браузера показывает своего игрока.
                pa = await a.new_page()
                await pa.goto(f"chrome-extension://{ext_id}/sidepanel.html")
                await pa.wait_for_selector("#sRoom.ok", timeout=5000)
                out["panel_a"] = await pa.text_content("#sPlayer")
                # Закрытая вкладка закрывает свою сессию.
                await gb.close()
                await _wait(lambda: asyncio.sleep(0, len(app.sessions) == 1))
                out["left"] = [s.player for s in app.sessions.values()]
                return out
            finally:
                await a.close()
                await b.close()

    try:
        out = asyncio.run(scenario())
    finally:
        server.should_exit = True
        thread.join(5)
    assert out["clients"] == 2 and out["players"] == ["ann", "bob"]
    assert out["a_sent"] == ["Russia", "Bolivia"] and out["b_sent_before"] == []
    assert out["b_sent"] == ["Russia", "Bolivia"]
    assert out["panel_a"] == "ann"
    assert out["left"] == ["ann"]
    turns = [json.loads(line) for line in (tmp_path / "turns.jsonl").read_text().splitlines()]
    assert sorted(t["player"] for t in turns if t["attempts"]) == ["ann", "bob"], turns


def test_two_tabs_one_browser_panel_switcher(tmp_path: Path) -> None:
    """Две вкладки игры в одном браузере: две сессии, в панели — переключатель вкладок."""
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
                ctx = await _browser(pw, tmp_path / "A", port, "ann")
            except PlaywrightError as exc:
                pytest.skip(f"Chromium недоступен: {exc}")
            try:
                g1, g2 = await ctx.new_page(), await ctx.new_page()
                await g1.goto("https://krillion.io/party/ONE")
                await g2.goto("https://krillion.io/party/TWO")
                assert await _wait(lambda: asyncio.sleep(0, len(app.sessions) == 2))
                await g1.evaluate("(p) => startRound(p, false)", PROMPT)
                await g2.evaluate("(p) => startRound(p, false)", "Name a planet")
                panel = await ctx.new_page()
                await panel.goto(f"chrome-extension://{ext_id}/sidepanel.html")
                await panel.wait_for_selector("#sessRow:not([hidden])", timeout=5000)
                out: dict[str, object] = {"options": await panel.locator("#sess option").count()}
                questions = set()
                for i in range(2):
                    await panel.select_option("#sess", index=i)
                    await asyncio.sleep(0.4)
                    questions.add(await panel.text_content("#question"))
                out["questions"] = questions
                out["tabs_counter"] = await panel.evaluate("chrome.runtime.sendMessage({type: 'status'})")
                return out
            finally:
                await ctx.close()

    try:
        out = asyncio.run(scenario())
    finally:
        server.should_exit = True
        thread.join(5)
    assert out["options"] == 2
    assert out["questions"] == {PROMPT, "Name a planet"}
    assert out["tabs_counter"]["tabs"] == 2  # type: ignore[index]
