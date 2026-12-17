"""App и Session: расширение ↔ GameWatcher → Solver → AnswerPicker → Typer (SPEC п. 7).

Одна программа ведёт несколько вкладок игры, в том числе из разных браузеров: на каждую пару
(клиент — экземпляр расширения, вкладка) своя Session со своим состоянием игры, вопросом,
режимом и циклом хода. Общие — мост, модель и Ollama (App). Всё состояние живёт в App
(SPEC п. 12: без глобального состояния).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from pathlib import Path
from typing import Any, Literal

from pufferbot import selectors
from pufferbot.bridge import Connection, ExtensionBridge, Message, extension_origin
from pufferbot.config import Settings
from pufferbot.picker import AnswerPicker
from pufferbot.solver import Solver
from pufferbot.text import normalize_answer
from pufferbot.typer import Typer
from pufferbot.watcher import (
    Accepted, Event, GameState, GameWatcher, NewQuestion, OtherAccepted, PrivacyChanged,
    Rejected, RoundEnded, TurnEnded, TurnStarted,
)

log = logging.getLogger("pufferbot")

Mode = Literal["off", "suggest", "auto"]
MODES: tuple[Mode, ...] = ("off", "suggest", "auto")
OUTCOME_TIMEOUT_S = 3.0  # сколько ждать вердикта игры после отправки (проверка ≈ 0,5 с)
PANEL_DEBOUNCE_S = 0.1   # состояние панели шлём не чаще 10 раз в секунду
LEVELS = {logging.INFO: "info", logging.WARNING: "warn", logging.ERROR: "error"}


class Session:
    """Одна вкладка игры: своё состояние, вопрос, режим, редкость, цикл хода и лог панели."""

    def __init__(self, app: App, client: str, tab: int) -> None:
        self.app = app
        self.client, self.tab = client, tab
        self.settings = app.settings
        self.solver = app.solver
        self.requested_mode: Mode = app.default_mode
        self.rarity = app.settings.bot.rarity
        self.watcher = GameWatcher()
        self.typer = Typer(self._send)
        self.picker: AnswerPicker | None = None
        self.events: deque[dict[str, str]] = deque(maxlen=50)  # лог панели (SPEC п. 6)
        self._last: dict[str, Any] | None = None  # последняя попытка — для панели
        self._last_meta: dict[str, Any] = {}
        self._q_rt = 0.0                          # когда сервер увидел вопрос
        self._first_cand_s: float | None = None   # вопрос → первый кандидат, с
        self._panel_sent = ""
        self._panel_handle: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

        self._question_t: int | None = None
        self._question_llm: dict[str, Any] = {}
        self._llm_tasks: set[asyncio.Task[None]] = set()
        self._cand_version = 0
        self._cand_event = asyncio.Event()
        self._turn_task: asyncio.Task[None] | None = None
        self._outcome: asyncio.Future[tuple[str, Event | None]] | None = None
        self._extra_requests = 0
        self._turn: dict[str, Any] | None = None
        self._busy = False  # идёт попытка (Suggest/Auto)
        self._record: dict[str, Any] | None = None  # запись текущей попытки для лога хода

    # ---------- режим ----------
    @property
    def private(self) -> bool:
        return self.watcher.state.private

    @property
    def effective_mode(self) -> Mode:
        return self.requested_mode if self.private else "off"

    @property
    def player(self) -> str | None:
        """Мой ник в игре (место с классом me)."""
        return next((s.name for s in self.watcher.state.seats if s.me), None)

    @property
    def label(self) -> str:
        return self.player or f"вкладка {self.tab}"

    def _note(self, text: str, level: int = logging.INFO, echo: bool = True) -> None:
        if echo:
            log.log(level, "[%s] %s", self.label, text)
        self.events.append({"t": time.strftime("%H:%M:%S"), "level": LEVELS.get(level, "info"), "text": text})
        self._touch()

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _send(self, msg: Message) -> None:
        """Сообщение только своей вкладке: background.js доставляет по полю tab."""
        await self.app.bridge.send_to(self.client, {**msg, "tab": self.tab})

    async def send_bot(self) -> None:
        await self._send({"type": "bot", "mode": self.effective_mode})

    def resend_panel(self) -> None:
        self._panel_sent = ""
        self._touch()

    def close(self) -> None:
        """Вкладка закрыта или перезагружена: остановить всё своё; незаконченный ход — в лог."""
        self._cancel_llm()
        self._finish_turn(int(time.time() * 1000), "tab_closed")
        if self._panel_handle:
            self._panel_handle.cancel()
            self._panel_handle = None
        for task in list(self._tasks):
            task.cancel()

    # ---------- панель (боковая панель расширения, SPEC п. 6) ----------
    def panel_state(self) -> Message:
        st = self.watcher.state
        if st.mode is None:
            game = "unknown"
        elif st.mode != "round":
            game = "lobby"
        elif st.my_turn:
            game = "my_turn"
        elif st.in_round:
            game = "their_turn"
        else:
            game = "round"
        last = None
        if self._last is not None:
            last = {**self._last_meta, **{k: self._last.get(k) for k in
                    ("answer", "result", "reason", "type_ms", "turn_to_send_ms")}}
        app = self.app
        return {
            "type": "panel", "tab": self.tab, "player": self.player,
            "mode": self.requested_mode, "effective": self.effective_mode,
            "private": self.private, "privacy": st.privacy,
            "game": game, "holder": next((s.name for s in st.seats if s.hold), None),
            "llm": {"model": self.settings.llm.model, "ready": app.llm_ready,
                    "status": app.llm_status, "models": app.models, "busy": self._llm_running()},
            "rarity": self.rarity,
            "question": self.picker.prompt if self.picker else None,
            "category": st.category if self.picker else "",
            "candidates": self._candidates_view(),
            "can_send": self.effective_mode != "off" and st.my_turn and self.picker is not None and not self._busy,
            "last": last,
            "log": list(self.events),
        }

    def _candidates_view(self) -> list[dict[str, Any]]:
        p = self.picker
        if p is None:
            return []
        nxt = p.next()
        out = []
        for c in p.candidates:
            key = normalize_answer(c)
            if key in p.sent:
                status = "sent"
            elif key in p.used:
                status = "used"
            elif p.rules and not p.passes(c):
                status = "skip"  # не подходит по буквенному условию вопроса
            else:
                status = "ok"
            out.append({"text": c, "status": status, "next": c == nxt})
        return out

    def _touch(self) -> None:
        """Отметить, что состояние панели могло измениться (отправка — с задержкой и без дублей)."""
        if self._panel_handle is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._panel_handle = loop.call_later(PANEL_DEBOUNCE_S, self._flush_panel)

    def _flush_panel(self) -> None:
        self._panel_handle = None
        msg = self.panel_state()
        key = json.dumps(msg, ensure_ascii=False, sort_keys=True)
        if key != self._panel_sent:
            self._panel_sent = key
            self._spawn(self._send(msg))

    async def command(self, msg: Message) -> None:
        """Команда из боковой панели расширения."""
        cmd, value = msg.get("cmd"), msg.get("value")
        try:
            if cmd == "mode" and value in MODES:
                await self.set_mode(value, "панель")
            elif cmd == "send" and isinstance(value, str):
                await self.send_answer(value)
            elif cmd == "rarity" and isinstance(value, int | float):
                self.set_rarity(float(value))
            else:
                log.warning("Неизвестная команда панели: %r", msg)
        except Exception:
            log.exception("Ошибка команды панели %r", cmd)
            self._note(f"Ошибка команды «{cmd}» — см. терминал", logging.ERROR)
            await self._fail_safe()

    def set_rarity(self, value: float) -> None:
        self.rarity = min(1.0, max(0.0, value))
        if self.picker:
            self.picker.rarity = self.rarity
        self._note(f"Редкость: {round(self.rarity * 100)} %")

    async def set_mode(self, mode: Mode, reason: str = "") -> None:
        self.requested_mode = mode
        self._note(f"Режим: {mode}" + (f" ({reason})" if reason else ""))
        if not self.private and mode != "off":
            self._note("Бот работает только в приватных комнатах — сейчас Off", logging.WARNING)
        await self.send_bot()
        if self.effective_mode != "auto" and self._turn_task:
            self._turn_task.cancel()
        elif self.effective_mode == "auto" and self.watcher.state.my_turn:
            self._start_turn_loop()

    # ---------- состояние страницы ----------
    async def on_state(self, state: GameState) -> None:
        try:
            for ev in self.watcher.update(state):
                await self._handle(ev, state)
        except Exception:
            log.exception("Ошибка в игровом цикле")
            self._note("Ошибка в игровом цикле — см. терминал", logging.ERROR)
            await self._fail_safe()
        self._touch()

    async def _fail_safe(self) -> None:
        """SPEC п. 7.3: при исключении — в Suggest и сообщение, а не падение."""
        if self.requested_mode == "auto":
            await self.set_mode("suggest", "ошибка — см. лог")

    async def _handle(self, ev: Event, state: GameState) -> None:
        if isinstance(ev, PrivacyChanged):
            self._note(f"Комната: {'приватная' if ev.private else 'не приватная'} ({ev.label})")
            if not ev.private and self.requested_mode != "off":
                self._note("Бот работает только в приватных комнатах — сейчас Off", logging.WARNING)
            await self.send_bot()
            if not ev.private and self._turn_task:
                self._turn_task.cancel()
        elif isinstance(ev, NewQuestion):
            self._new_question(ev)
        elif isinstance(ev, OtherAccepted):
            if self.picker:
                self.picker.mark_used(ev.answer)
            self._note(f"{ev.name}: «{ev.answer}» принят")
        elif isinstance(ev, Accepted):
            if self.picker:
                self.picker.mark_used(ev.answer)
            self._note(f"Мой ответ принят: «{ev.answer}»")
            self._resolve("accepted", ev)
        elif isinstance(ev, Rejected):
            self._note(f"Отказ: «{ev.answer}» — {ev.reason}")
            self._resolve("rejected", ev)
        elif isinstance(ev, TurnStarted):
            self._turn_started(ev, state)
        elif isinstance(ev, TurnEnded):
            self._resolve("turn_ended", ev)
            self._turn_ended(ev)
        elif isinstance(ev, RoundEnded):
            self._note("Раунд окончен")
            self._cancel_llm()
            self.picker = None

    # ---------- вопрос и LLM ----------
    def _new_question(self, ev: NewQuestion) -> None:
        self._cancel_llm()
        self.picker = AnswerPicker(ev.prompt, self.rarity)
        self._question_t = ev.t
        self._question_llm = {}
        self._q_rt = time.time()
        self._first_cand_s = None
        self._note(f"Вопрос: {ev.prompt}")
        self._request()  # сразу, даже если ход не мой (SPEC п. 7.2, шаг 1)
        self._bump()

    def _request(self) -> None:
        picker = self.picker
        if picker is None:
            return
        task = asyncio.create_task(self._run_llm(picker))
        self._llm_tasks.add(task)
        task.add_done_callback(self._llm_tasks.discard)

    async def _run_llm(self, picker: AnswerPicker) -> None:
        t_req = time.time()
        try:
            res = await self.solver.solve(picker.prompt, used=picker.exclusions(),
                                          on_candidates=lambda c: self._got(picker, c))
            self._got(picker, res.candidates)
            if picker is self.picker and not self._question_llm:
                self._question_llm = {
                    "t_request": t_req, "first_candidate_s": res.t_first_candidate,
                    "done_s": res.t_done, "timed_out": res.timed_out, "error": res.error,
                }
            if res.error:
                self._note(f"LLM: ошибка {res.error}", logging.WARNING)
            elif picker is self.picker:
                self._note(f"Кандидаты ({res.t_done or 0:.2f} с): " + ", ".join(
                    f"{i}) {c}" for i, c in enumerate(picker.remaining(), 1)))
        finally:
            self._bump()

    def _got(self, picker: AnswerPicker, candidates: list[str]) -> None:
        if picker is self.picker and picker.add_candidates(candidates):
            if self._first_cand_s is None:
                self._first_cand_s = time.time() - self._q_rt
            self._bump()

    def _bump(self) -> None:
        self._cand_version += 1
        self._cand_event.set()
        self._touch()

    def _llm_running(self) -> bool:
        return any(not t.done() for t in self._llm_tasks)

    def _cancel_llm(self) -> None:
        for t in list(self._llm_tasks):
            t.cancel()

    async def _wait_change(self, version: int, timeout: float) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while self._cand_version == version:
            self._cand_event.clear()
            left = deadline - loop.time()
            if left <= 0:
                return
            try:
                await asyncio.wait_for(self._cand_event.wait(), left)
            except TimeoutError:
                return

    # ---------- ход ----------
    def _turn_started(self, ev: TurnStarted, state: GameState) -> None:
        self._extra_requests = 0
        self._turn = {
            "prompt": self.picker.prompt if self.picker else None,
            "t_question": self._question_t, "t_turn": ev.t, "detect_ms": state.rt - ev.t,
            "mode": self.effective_mode, "player": self.player, "attempts": [],
        }
        self._note(f"Мой ход ({self.effective_mode})")
        if self.effective_mode == "auto":
            self._start_turn_loop()
        elif self.effective_mode == "suggest" and self.picker:
            options = self.picker.remaining()
            self._note("Suggest: выберите кандидата в панели" + (": " + ", ".join(
                f"{i}) {c}" for i, c in enumerate(options, 1)) if options else " (модель ещё думает)"))

    def _turn_ended(self, ev: TurnEnded) -> None:
        self._finish_turn(ev.t)

    def _finish_turn(self, t_end: int, ended: str = "turn_ended") -> None:
        if self._turn_task:
            self._turn_task.cancel()
        turn, self._turn = self._turn, None
        if not turn:
            return
        turn["t_end"] = t_end
        turn["ended"] = ended
        turn["llm"] = self._question_llm
        sent = [a for a in turn["attempts"] if a.get("t_typed")]
        if sent:
            turn["turn_to_send_ms"] = sent[0]["t_typed"] - turn["t_turn"]
            if turn["t_question"]:
                turn["question_to_send_ms"] = sent[0]["t_typed"] - turn["t_question"]
        turn["accepted"] = any(a.get("result") == "accepted" for a in turn["attempts"])
        path = Path(self.settings.bot.turns_log)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(turn, ensure_ascii=False) + "\n")

    def _start_turn_loop(self) -> None:
        if self._turn_task and not self._turn_task.done():
            return
        self._turn_task = asyncio.create_task(self._turn_loop())

    async def _turn_loop(self) -> None:
        try:
            await self._turn_loop_inner()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Ошибка в цикле хода")
            await self._fail_safe()

    async def _turn_loop_inner(self) -> None:
        max_extra = self.settings.game.max_retries
        while self.watcher.state.my_turn and self.effective_mode == "auto":
            picker = self.picker
            version = self._cand_version
            if picker is None:  # вопрос не распознан — не отвечаем (SPEC п. 7.3)
                await self._wait_change(version, 1.0)
                continue
            answer = picker.next()
            if answer is None:
                if self._llm_running():
                    await self._wait_change(version, self.settings.llm.timeout_s)
                elif self._extra_requests < max_extra:
                    self._extra_requests += 1
                    self._note(f"Кандидаты кончились — новый запрос к LLM ({self._extra_requests}/{max_extra})")
                    self._request()
                else:
                    self._note("Кандидаты и запросы к LLM кончились", logging.WARNING)
                    return
                continue
            if len(picker.remaining()) <= 1 and not self._llm_running() and self._extra_requests < max_extra:
                self._extra_requests += 1
                self._request()  # заранее, пока идёт попытка
            kind, _ = await self._attempt(picker, answer)
            if kind in ("accepted", "turn_ended", "refused"):
                return

    async def _attempt(self, picker: AnswerPicker, answer: str) -> tuple[str, Event | None]:
        """Одна попытка: ввести, отправить, дождаться вердикта игры."""
        if self._busy:
            return "busy", None
        self._busy = True
        picker.mark_sent(answer)  # SPEC п. 7.3: один ответ — не больше одного раза
        record: dict[str, Any] = {"answer": answer}  # "result" появится с вердиктом игры
        if self._turn is not None:
            self._turn["attempts"].append(record)
        self._record = record
        self._last = record
        self._last_meta = {
            "detect_ms": self._turn.get("detect_ms") if self._turn else None,
            "llm_s": round(self._first_cand_s, 3) if self._first_cand_s is not None else None,
        }
        self._touch()
        self._outcome = asyncio.get_running_loop().create_future()
        try:
            ack = await self.typer.type(answer)
            record.update(t_cmd=int(ack.t_cmd * 1000), t_typed=ack.t_page, how=ack.how)
            if ack.t_page:
                record["type_ms"] = ack.t_page - record["t_cmd"]
                if self._turn is not None:
                    record["turn_to_send_ms"] = ack.t_page - self._turn["t_turn"]
            if not ack.ok:
                self._note(f"Ввод «{answer}» не выполнен: {ack.how}", logging.WARNING)
                record["result"] = "refused"
                return "refused", None
            self._note(f"Отправлено: «{answer}»")
            try:
                kind, ev = await asyncio.wait_for(asyncio.shield(self._outcome), OUTCOME_TIMEOUT_S)
            except TimeoutError:
                kind, ev = "timeout", None
                record.update(result=kind, t_result=int(time.time() * 1000))
            if isinstance(ev, Rejected) and ev.reason == "duplicate":
                picker.mark_used(answer)
            return kind, ev
        finally:
            self._outcome = None
            self._record = None
            self._busy = False
            self._touch()

    def _resolve(self, kind: str, ev: Event) -> None:
        if self._outcome and not self._outcome.done():
            self._outcome.set_result((kind, ev))
            # Результат пишем сразу: следом может прийти конец хода и отменить цикл.
            if self._record is not None and "result" not in self._record:
                self._record.update(result=kind, t_result=ev.t)
                if isinstance(ev, Rejected):
                    self._record["reason"] = ev.reason

    def _can_send(self) -> bool:
        if self.effective_mode == "off" or not self.watcher.state.my_turn or not self.picker:
            self._note("Сейчас отправить нельзя (не мой ход, Off или нет вопроса)", logging.WARNING)
            return False
        return True

    async def send_candidate(self, index: int) -> None:
        """Отправить кандидата по номеру (1…) из оставшихся, только в свой ход."""
        if not self._can_send():
            return
        assert self.picker is not None
        options = self.picker.remaining()
        if not 1 <= index <= len(options):
            self._note(f"Нет кандидата №{index}", logging.WARNING)
            return
        await self._attempt(self.picker, options[index - 1])

    async def send_answer(self, answer: str) -> None:
        """Отправить выбранного в панели кандидата: только из списка модели и не повтор."""
        if not self._can_send():
            return
        picker = self.picker
        assert picker is not None
        key = normalize_answer(answer)
        if not any(normalize_answer(c) == key for c in picker.candidates):
            self._note(f"«{answer}» нет среди кандидатов текущего вопроса", logging.WARNING)
            return
        if key in picker.sent or key in picker.used:
            self._note(f"«{answer}» уже называли — повтор не отправляем", logging.WARNING)
            return
        if self._busy:
            self._note("Идёт отправка предыдущего ответа", logging.WARNING)
            return
        await self._attempt(picker, answer)


class App:
    """Общая часть: мост с расширением, модель, сессии вкладок, команды терминала."""

    def __init__(self, settings: Settings, solver: Solver | None = None, origin: str | None = None) -> None:
        self.settings = settings
        self.solver = solver or Solver(settings.llm)
        self.default_mode: Mode = settings.bot.mode  # режим новых вкладок
        self.bridge = ExtensionBridge(origin or extension_origin(), self.on_message, self.greeting, self.on_hello)
        self.sessions: dict[tuple[str, int], Session] = {}
        self.llm_ready = False
        self.llm_status = "прогревается…"
        self.models: list[str] = []
        self._tasks: set[asyncio.Task[Any]] = set()

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def greeting(self) -> list[Message]:
        return [{"type": "config", "mode": "game", "selectors": selectors.as_dict()}]

    async def on_hello(self, conn: Connection) -> None:
        """Расширение (пере)подключилось: вернуть его вкладкам режим и панель."""
        for session in self.sessions.values():
            if session.client == conn.client:
                await session.send_bot()
                session.resend_panel()

    def note_all(self, text: str, level: int = logging.INFO) -> None:
        log.log(level, text)
        for session in self.sessions.values():
            session._note(text, level, echo=False)

    def touch_all(self) -> None:
        for session in self.sessions.values():
            session._touch()

    # ---------- сообщения расширения ----------
    async def on_message(self, msg: Message, conn: Connection) -> None:
        kind, tab = msg.get("type"), msg.get("tab")
        key = (conn.client, tab) if isinstance(tab, int) else None
        session = self.sessions.get(key) if key else None
        if kind == "cmd":
            # Отдельной задачей: команда может ждать подтверждения ввода, которое придёт
            # этим же каналом — внутри обработчика это была бы взаимная блокировка.
            if msg.get("cmd") in ("model", "models"):
                self._spawn(self.command(msg))
            elif session:
                self._spawn(session.command(msg))
            else:
                log.warning("Команда для неизвестной вкладки %r: %r", tab, msg.get("cmd"))
        elif kind == "state" and key:
            state = GameState.from_message(msg)
            if session is None:
                if state.mode is None:
                    return  # не страница игры (главная krillion.io и т. п.)
                session = self.sessions[key] = Session(self, *key)
                log.info("Новая вкладка игры: клиент %s, вкладка %s (всего %d)", key[0], key[1], len(self.sessions))
            await session.on_state(state)
        elif kind == "typed" and session:
            session.typer.on_ack(msg)
        elif kind == "pause" and session:
            await session.set_mode("off", "пауза Ctrl+Shift+P")
        elif kind == "tab-closed" and key:
            gone = self.sessions.pop(key, None)
            if gone:
                gone.close()
                log.info("Вкладка закрыта: %s (осталось %d)", gone.label, len(self.sessions))
                await self.bridge.send_to(conn.client, {"type": "panel-close", "tab": tab})

    # ---------- модель (общая для всех вкладок) ----------
    async def command(self, msg: Message) -> None:
        cmd, value = msg.get("cmd"), msg.get("value")
        try:
            if cmd == "model" and isinstance(value, str):
                await self.set_model(value)
            elif cmd == "models":
                await self.refresh_models()
        except Exception:
            log.exception("Ошибка команды панели %r", cmd)
            self.note_all(f"Ошибка команды «{cmd}» — см. терминал", logging.ERROR)

    async def refresh_models(self) -> None:
        try:
            self.models = sorted(await self.solver.list_models())
        except Exception as exc:
            self.note_all(f"Список моделей недоступен: {exc}", logging.WARNING)
        self.touch_all()

    async def set_model(self, model: str) -> None:
        old = self.settings.llm.model
        if model == old:
            return
        if self.models and model not in self.models:
            self.note_all(f"Модели {model} нет в Ollama", logging.WARNING)
            return
        self.settings.llm.model = model  # Solver читает модель из тех же настроек
        self.note_all(f"Модель: {model} (была {old}) — для всех вкладок")
        await self.warmup()
        if self.llm_ready and self.settings.llm.api == "ollama":
            await self.solver.unload(old)  # освободить память под новую модель

    async def warmup(self) -> None:
        model = self.settings.llm.model
        self.llm_ready = False
        self.llm_status = "прогревается…"
        self.touch_all()
        if not self.models:
            await self.refresh_models()
        try:
            took = await self.solver.warmup(model)
            self.llm_ready = True
            self.llm_status = f"прогрета за {took:.1f} с"
            self.note_all(f"Модель {model} прогрета за {took:.1f} с")
        except Exception as exc:
            self.llm_status = f"ошибка: {exc}"
            self.note_all(f"Модель {model} не прогрета: {exc}", logging.ERROR)

    # ---------- терминал ----------
    async def set_mode_all(self, mode: Mode, reason: str = "терминал") -> None:
        self.default_mode = mode
        log.info("Режим всех вкладок: %s", mode)
        for session in list(self.sessions.values()):
            await session.set_mode(mode, reason)

    async def send_candidate(self, index: int) -> None:
        """Номер из терминала — во вкладку, где сейчас мой ход."""
        mine = [s for s in self.sessions.values() if s.watcher.state.my_turn]
        if len(mine) != 1:
            log.warning("Не отправлено: мой ход сейчас в %d вкладках — выберите в панели", len(mine))
            return
        await mine[0].send_candidate(index)
