"""AnswerPicker: выбор ответа из кандидатов (SPEC п. 7.2, шаг 3).

- исключает уже названные в категории (свои и чужие) и уже отправленные мной;
- откладывает «похоже, уже названные»: игра дописывает ответ до канонического вида
  («tennis» → «doubles tennis»), поэтому кандидат, чьи слова целиком входят в названный ответ
  (или наоборот), почти наверняка получит «already said». Такие берутся в последнюю очередь;
- проверяет простые буквенные условия вопроса («ending in -ia», «starts with M», «5 letters»);
  если не подошёл ни один кандидат — берёт кандидатов как есть (решение пользователя 2026-12-17);
- выбирает по слайдеру редкости: 0 — самый частый, 1 — самый редкий.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from pufferbot.text import answer_tokens, normalize_answer, same_answer_likely

Rule = Callable[[str], bool]

_NEGATION = re.compile(r"\b(not|n't|without|no|never|except)\W+(?:\w+\W+){0,2}$", re.I)
# Буквы после ключевых слов: "-ia", "the letter A", "the letters IA", кавычки, одна заглавная буква.
_TARGET = (
    r"(?:"
    r"-(?P<hyph>[A-Za-z]{1,8})\b"
    r"|the\s+letters?\s+[\"'“‘]?(?P<lett>[A-Za-z]{1,8})[\"'”’]?(?![A-Za-z])"
    r"|[\"'“‘](?P<quot>[A-Za-z]{1,8})[\"'”’]"
    r"|(?P<cap>[A-Z])(?![A-Za-z])"
    r")"
)
_ENDS = re.compile(r"\b(?:ending|ends|end)\s+(?:in|with)\s+" + _TARGET)
_STARTS = re.compile(r"\b(?:starting|starts|start|beginning|begins|begin)\s+with\s+" + _TARGET)
_LENGTH = re.compile(
    r"\b(?:(?P<a>\d{1,2})[- ]letters?|with\s+(?P<b>\d{1,2})\s+letters)\b(?!\s+(?:symbol|abbreviation|acronym|code|initials))",
    re.I,
)


def _letters(s: str) -> str:
    return re.sub(r"[^a-z]", "", normalize_answer(s))


def _letters_raw(s: str) -> str:
    """Без отбрасывания артикля: «The Gambia» → thegambia."""
    return re.sub(r"[^a-z]", "", s.lower())


def _target(m: re.Match[str]) -> str:
    return next(v for k in ("hyph", "lett", "quot", "cap") if (v := m.group(k))).lower()


def letter_rules(prompt: str) -> list[Rule]:
    """Правила из текста вопроса. Отрицания («not ending in») пропускаем — не уверены."""
    rules: list[Rule] = []
    for regex, make in (
        (_ENDS, lambda t: lambda a: _letters(a).endswith(t) or _letters_raw(a).endswith(t)),
        (_STARTS, lambda t: lambda a: _letters(a).startswith(t) or _letters_raw(a).startswith(t)),
    ):
        for m in regex.finditer(prompt):
            if _NEGATION.search(prompt[: m.start()]):
                continue
            rules.append(make(_target(m)))
    for m in _LENGTH.finditer(prompt):
        if _NEGATION.search(prompt[: m.start()]):
            continue
        n = int(m.group("a") or m.group("b"))
        rules.append(lambda a, n=n: len(_letters(a)) == n or len(_letters_raw(a)) == n)
    return rules


@dataclass
class AnswerPicker:
    prompt: str
    rarity: float = 0.3

    def __post_init__(self) -> None:
        self.rules = letter_rules(self.prompt)
        self.candidates: list[str] = []
        self._cand_keys: set[str] = set()
        self.used: dict[str, str] = {}   # нормализованный → как назвали (кем угодно)
        self.sent: dict[str, str] = {}   # нормализованный → как отправил я
        self._used_tokens: list[frozenset[str]] = []

    # ---------- учёт ----------
    def add_candidates(self, items: Iterable[str]) -> int:
        added = 0
        for item in items:
            key = normalize_answer(item)
            if key and key not in self._cand_keys:
                self._cand_keys.add(key)
                self.candidates.append(item)
                added += 1
        return added

    def mark_used(self, answer: str) -> None:
        key = normalize_answer(answer)
        if key and key not in self.used:
            self.used[key] = answer
            self._used_tokens.append(answer_tokens(answer))

    def mark_sent(self, answer: str) -> None:
        key = normalize_answer(answer)
        if key:
            self.sent.setdefault(key, answer)

    def exclusions(self) -> list[str]:
        """Для «Do not use»: названные в категории + все мои попытки."""
        return list({**self.used, **self.sent}.values())

    # ---------- выбор ----------
    def passes(self, answer: str) -> bool:
        return all(rule(answer) for rule in self.rules)

    def likely_used(self, answer: str) -> bool:
        """Похоже на уже названный ответ (с учётом канонизации игры), но не совпадает точно.
        Отказ «no echo» сюда не относится: если нет «ball», «tennis ball» может быть."""
        tokens = answer_tokens(answer)
        return any(same_answer_likely(tokens, used) for used in self._used_tokens)

    def split(self) -> tuple[list[str], list[str]]:
        """(чистые, похоже_названные) среди не названных и не отправленных, с буквенным фильтром."""
        fresh = [
            c for c in self.candidates
            if (k := normalize_answer(c)) not in self.used and k not in self.sent
        ]
        if self.rules:
            fresh = [c for c in fresh if self.passes(c)] or fresh  # не подошёл никто — как есть
        clean = [c for c in fresh if not self.likely_used(c)]
        return clean, [c for c in fresh if c not in clean]

    def remaining(self) -> list[str]:
        clean, likely = self.split()
        return clean + likely

    def next(self, include_likely: bool = False) -> str | None:
        """Кандидат по слайдеру редкости среди чистых; похоже_названные — только если разрешено."""
        clean, likely = self.split()
        if clean:
            return clean[round(self.rarity * (len(clean) - 1))]
        return likely[0] if include_likely and likely else None
