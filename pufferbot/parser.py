"""Устойчивый разбор кандидатов из вывода модели (SPEC п. 5.3).

Работает и на неполном (потоковом) тексте: возвращает только завершённых кандидатов,
поэтому первый ответ доступен задолго до конца генерации.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from pufferbot.text import normalize_answer

MAX_CANDIDATE_CHARS = 60
MAX_CANDIDATE_WORDS = 8

_FENCE = re.compile(r"```(?:json)?", re.I)
_JSON_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')
_LIST_PREFIX = re.compile(r"^\s*(?:[-*•]+|\d+[.)]|\(\d+\))\s*")
_JUNK = re.compile(r"^(here (are|is)|sure|answers?|candidates?|prompt|do not use)\b", re.I)


@dataclass(frozen=True)
class Parsed:
    candidates: list[str]
    json_ok: bool  # весь вывод — корректный JSON-массив строк


def _clean(item: str) -> str | None:
    s = item.strip().strip("\"'`“”‘’").strip()
    s = _LIST_PREFIX.sub("", s).strip().strip("\"'`“”‘’").rstrip(".,;:!").strip()
    if not s or len(s) > MAX_CANDIDATE_CHARS or len(s.split()) > MAX_CANDIDATE_WORDS:
        return None
    if _JUNK.match(s) or not normalize_answer(s):
        return None
    return s


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        cleaned = _clean(item)
        if cleaned is None:
            continue
        key = normalize_answer(cleaned)
        if key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def parse_candidates(text: str, final: bool = True) -> Parsed:
    """Кандидаты из текста модели.

    final=False — текст ещё дописывается: незавершённый последний элемент не берём.
    Модель останавливается на stop="]", поэтому закрывающую скобку дописываем сами.
    """
    body = _FENCE.sub("", text).strip()
    start = body.find("[")

    if start != -1:
        array = body[start:]
        if final:
            closed = array if array.rstrip().endswith("]") else array.rstrip().rstrip(",") + "]"
            try:
                value = json.loads(closed)
            except json.JSONDecodeError:
                value = None
            if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
                return Parsed(_dedupe(value), json_ok=True)
        # Неполный или «грязный» JSON: берём только завершённые строки в кавычках.
        strings = []
        for m in _JSON_STRING.finditer(array):
            try:
                strings.append(json.loads(f'"{m.group(1)}"'))
            except json.JSONDecodeError:
                strings.append(m.group(1))
        if strings:
            return Parsed(_dedupe(strings), json_ok=False)
        if not final:
            return Parsed([], json_ok=False)
        body = array.strip("[]")

    # Не JSON: список через переводы строк или запятые.
    parts = re.split(r"[\n,;]+", body)
    if not final and parts:
        parts = parts[:-1]  # последний кусок может быть недописан
    return Parsed(_dedupe(parts), json_ok=False)
