"""Команды боковой панели: проверки на стороне сервера (Конституция, ст. III).

Проверяется одна сессия (вкладка игры); App — только как общий контейнер."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from pufferbot import selectors
from pufferbot.app import App, Session
from pufferbot.config import Settings
from pufferbot.picker import AnswerPicker
from pufferbot.watcher import GameState, Seat

PRIVATE = "Room AB: private. Make room public"


def _app(tmp_path: Path, mode: str = "suggest") -> Session:
    hub = App(Settings(bot={"mode": mode, "turns_log": tmp_path / "t.jsonl"}), origin="chrome-extension://x")
    app = hub.sessions[("c", 1)] = Session(hub, "c", 1)
    sent: list[str] = []

    async def fake_attempt(picker: AnswerPicker, answer: str) -> tuple[str, None]:
        picker.mark_sent(answer)
        sent.append(answer)
        return "accepted", None

    app._attempt = fake_attempt  # type: ignore[method-assign]
    app.sent = sent  # type: ignore[attr-defined]
    return app


def _state(my_turn: bool, privacy: str = PRIVATE) -> GameState:
    return GameState(mode="round", phase="answering", privacy=privacy, prompt="Name a planet",
                     placeholder=selectors.MY_TURN_PLACEHOLDER if my_turn else "crab is up…",
                     seats=(Seat("ed", me=True, hold=my_turn), Seat("crab", hold=not my_turn)))


def _with_question(app: Session, my_turn: bool, privacy: str = PRIVATE) -> None:
    app.watcher.state = _state(my_turn, privacy)
    app.picker = AnswerPicker("Name a planet", 0.0)
    app.picker.add_candidates(["Mars", "Venus", "Earth"])
    app.picker.mark_used("Earth")


def test_send_only_valid_candidates(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _with_question(app, my_turn=True)

    async def run() -> None:
        await app.command({"cmd": "send", "value": "Mars"})
        await app.command({"cmd": "send", "value": "mars"})    # повтор своего
        await app.command({"cmd": "send", "value": "Earth"})   # уже назван другим
        await app.command({"cmd": "send", "value": "Pluto"})   # не кандидат модели
    asyncio.run(run())
    assert app.sent == ["Mars"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("my_turn,privacy,mode", [
    (False, PRIVATE, "suggest"),     # не мой ход
    (True, "Room AB: public", "suggest"),  # не приватная комната
    (True, PRIVATE, "off"),          # пауза
])
def test_send_refused(tmp_path: Path, my_turn: bool, privacy: str, mode: str) -> None:
    app = _app(tmp_path, mode)
    _with_question(app, my_turn, privacy)
    asyncio.run(app.command({"cmd": "send", "value": "Mars"}))
    assert app.sent == []  # type: ignore[attr-defined]


def test_mode_rarity_and_junk(tmp_path: Path) -> None:
    app = _app(tmp_path)

    async def run() -> None:
        await app.command({"cmd": "mode", "value": "turbo"})
        await app.command({"cmd": "rarity", "value": 5})
        await app.command({"cmd": "drop_tables"})
    asyncio.run(run())
    assert app.requested_mode == "suggest"
    assert app.rarity == 1.0


def test_panel_state(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _with_question(app, my_turn=True)
    st = app.panel_state()
    assert st["game"] == "my_turn" and st["private"] and st["can_send"]
    assert [(c["text"], c["status"], c["next"]) for c in st["candidates"]] == [
        ("Mars", "ok", True), ("Venus", "ok", False), ("Earth", "used", False)]
    app.watcher.state = _state(True, "Room AB: public")
    st = app.panel_state()
    assert st["effective"] == "off" and not st["can_send"]


def test_sessions_keyed_by_client_and_tab(tmp_path: Path) -> None:
    from pufferbot.bridge import Connection

    hub = App(Settings(bot={"turns_log": tmp_path / "t.jsonl"}), origin="chrome-extension://x")
    a, b = Connection(None, client="A"), Connection(None, client="B")  # type: ignore[arg-type]
    game = {"mode": "round", "phase": "answering", "privacy": PRIVATE, "prompt": "", "seats": []}

    async def run() -> None:
        await hub.on_message({"type": "state", "tab": 1, "t": 1, "state": {"mode": None}}, a)
        assert not hub.sessions  # не страница игры — сессии нет
        for conn, tab in ((a, 1), (b, 1), (a, 2)):  # у разных браузеров номера вкладок совпадают
            await hub.on_message({"type": "state", "tab": tab, "t": 1, "state": game}, conn)
        assert set(hub.sessions) == {("A", 1), ("B", 1), ("A", 2)}
        await hub.on_message({"type": "pause", "tab": 2}, a)  # пауза — только своей вкладке
        assert hub.sessions[("A", 2)].requested_mode == "off"
        assert hub.sessions[("A", 1)].requested_mode == hub.sessions[("B", 1)].requested_mode == "suggest"
        await hub.on_message({"type": "tab-closed", "tab": 1}, a)
        assert set(hub.sessions) == {("B", 1), ("A", 2)}
    asyncio.run(run())
