"""GameWatcher: из снимков состояния страницы (их шлёт расширение) — события игры.

Расширение читает DOM по селекторам из selectors.py и присылает «сырые» факты;
вся интерпретация (мой ли ход, приватна ли комната, чем кончилась попытка) — здесь.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from pufferbot import selectors as S

_REJECT = re.compile(r"^\s*[“\"](?P<answer>.*)[”\"]\s*:\s*(?P<reason>.*)$")


@dataclass(frozen=True)
class Seat:
    name: str
    me: bool = False
    hold: bool = False
    say: str = ""
    cls: str = ""

    @property
    def classes(self) -> set[str]:
        return set(self.cls.split())


@dataclass(frozen=True)
class GameState:
    t: int = 0            # время на странице, мс (Date.now)
    rt: int = 0           # время получения сервером, мс
    mode: str | None = None
    phase: str | None = None
    prompt: str = ""
    category: str = ""
    placeholder: str | None = None
    busy: bool = False
    privacy: str | None = None
    reject: str = ""
    seats: tuple[Seat, ...] = ()

    @classmethod
    def from_message(cls, msg: dict[str, Any]) -> GameState:
        st = msg.get("state") or {}
        seats = tuple(
            Seat(str(s.get("name", "")), bool(s.get("me")), bool(s.get("hold")),
                 str(s.get("say", "")), str(s.get("cls", "")))
            for s in st.get("seats") or [] if isinstance(s, dict)
        )
        return cls(
            t=int(msg.get("t") or 0), rt=int(time.time() * 1000),
            mode=st.get("mode"), phase=st.get("phase"),
            prompt=str(st.get("prompt") or "").strip(), category=str(st.get("category") or ""),
            placeholder=st.get("placeholder"), busy=bool(st.get("busy")),
            privacy=st.get("privacy"), reject=str(st.get("reject") or "").strip(), seats=seats,
        )

    @property
    def in_round(self) -> bool:
        return self.mode == "round" and self.phase == "answering"

    @property
    def my_turn(self) -> bool:
        if not self.in_round:
            return False
        if S.MY_TURN_PLACEHOLDER and self.placeholder == S.MY_TURN_PLACEHOLDER:
            return True
        return any(s.me and s.hold for s in self.seats)

    @property
    def private(self) -> bool:
        """Приватна ли комната. Неизвестно → False (Конституция, ст. I.3)."""
        if not S.PRIVATE_ROOM_ARIA_RE or not self.privacy:
            return False
        return re.search(S.PRIVATE_ROOM_ARIA_RE, self.privacy) is not None


# ---------- события ----------
@dataclass(frozen=True)
class Event:
    t: int


@dataclass(frozen=True)
class NewQuestion(Event):
    prompt: str


@dataclass(frozen=True)
class TurnStarted(Event):
    pass


@dataclass(frozen=True)
class TurnEnded(Event):
    pass


@dataclass(frozen=True)
class Rejected(Event):
    answer: str
    reason: str   # "not_found" | "duplicate" | "other"
    text: str


@dataclass(frozen=True)
class Accepted(Event):
    answer: str   # в каноническом виде игры


@dataclass(frozen=True)
class OtherAccepted(Event):
    name: str
    answer: str


@dataclass(frozen=True)
class RoundEnded(Event):
    pass


@dataclass(frozen=True)
class PrivacyChanged(Event):
    private: bool
    label: str | None


def parse_reject(text: str) -> tuple[str, str]:
    m = _REJECT.match(text)
    answer, reason_text = (m.group("answer"), m.group("reason")) if m else ("", text)
    if S.REJECT_DUPLICATE_TEXT and S.REJECT_DUPLICATE_TEXT in reason_text:
        return answer, "duplicate"
    if S.REJECT_NOT_FOUND_TEXT and S.REJECT_NOT_FOUND_TEXT in reason_text:
        return answer, "not_found"
    return answer, "other"


@dataclass
class GameWatcher:
    state: GameState = field(default_factory=GameState)
    _prompt: str = ""
    _my_turn: bool = False
    _private: bool | None = None
    _reject: str = ""
    _ok: dict[str, str] = field(default_factory=dict)
    _in_round: bool = False

    def update(self, new: GameState) -> list[Event]:
        events: list[Event] = []
        t = new.t

        if new.private != self._private:
            self._private = new.private
            events.append(PrivacyChanged(t, new.private, new.privacy))

        # Принятые ответы — до смены вопроса: игра может принять ответ и сразу дать новую
        # категорию одним обновлением (S3, 72,4 с) — ответ относится к старому вопросу.
        # Событие — на переходе места в класс ok.
        for seat in new.seats:
            if "ok" in seat.classes and seat.say:
                if self._ok.get(seat.name) != seat.say:
                    self._ok[seat.name] = seat.say
                    events.append(Accepted(t, seat.say) if seat.me else OtherAccepted(t, seat.name, seat.say))
            else:
                self._ok.pop(seat.name, None)

        if new.reject != self._reject:
            if new.reject:
                answer, reason = parse_reject(new.reject)
                events.append(Rejected(t, answer, reason, new.reject))
            self._reject = new.reject

        if new.in_round and new.prompt and new.prompt != self._prompt:
            self._prompt = new.prompt
            events.append(NewQuestion(t, new.prompt))

        if new.my_turn != self._my_turn:
            self._my_turn = new.my_turn
            events.append(TurnStarted(t) if new.my_turn else TurnEnded(t))

        if self._in_round and not new.in_round:
            events.append(RoundEnded(t))
            self._prompt = ""
        self._in_round = new.in_round

        self.state = new
        return events
