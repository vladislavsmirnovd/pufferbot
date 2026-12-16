"""Команды боковой панели: проверки на стороне сервера (Конституция, ст. III)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from pufferbot import selectors
from pufferbot.app import App
from pufferbot.config import Settings
from pufferbot.picker import AnswerPicker
from pufferbot.watcher import GameState, Seat

PRIVATE = "Room AB: private. Make room public"


def _app(tmp_path: Path, mode: str = "suggest") -> App:
    app = App(Settings(bot={"mode": mode, "turns_log": tmp_path / "t.jsonl"}), origin="chrome-extension://x")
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


def _with_question(app: App, my_turn: bool, privacy: str = PRIVATE) -> None:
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


def test_auto_skips_likely_used_until_last(tmp_path: Path) -> None:
    """Auto: похожий на названный («Tennis» при «doubles tennis») — только после всех остальных."""
    app = App(Settings(bot={"mode": "auto", "turns_log": tmp_path / "t.jsonl"}, game={"max_retries": 0}),
              origin="chrome-extension://x")
    app.watcher.state = _state(my_turn=True)
    app.picker = AnswerPicker("Name a team sport", 0.0)
    app.picker.add_candidates(["Tennis", "Volleyball"])
    app.picker.mark_used("doubles tennis")
    tried: list[str] = []

    async def fake_attempt(picker: AnswerPicker, answer: str) -> tuple[str, None]:
        picker.mark_sent(answer)
        tried.append(answer)
        return ("accepted" if answer == "Tennis" else "rejected"), None

    app._attempt = fake_attempt  # type: ignore[method-assign]
    asyncio.run(app._turn_loop_inner())
    assert tried == ["Volleyball", "Tennis"]
    st = app.panel_state()
    assert {c["text"]: c["status"] for c in st["candidates"]} == {"Tennis": "sent", "Volleyball": "sent"}
