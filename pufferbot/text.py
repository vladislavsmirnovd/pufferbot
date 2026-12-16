"""Нормализация текста вопросов и ответов (SPEC п. 7.2, п. 8)."""

from __future__ import annotations

import re
import unicodedata

_ARTICLES = re.compile(r"^(the|a|an)\s+")
_NON_WORD = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")


def _strip_diacritics(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def normalize_answer(s: str) -> str:
    """Для сравнения ответов: регистр, диакритика, пунктуация, артикль в начале, пробелы."""
    s = _strip_diacritics(s).lower().replace("&", " and ")
    s = _NON_WORD.sub(" ", s)
    s = _SPACES.sub(" ", s).strip()
    return _ARTICLES.sub("", s)


_STOP = frozenset({"and", "of", "the", "a", "an"})


def _stem(word: str) -> str:
    # Лёгкое приведение множественного числа; одинаково для обеих сторон сравнения.
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def answer_tokens(s: str) -> frozenset[str]:
    """Значимые слова ответа: для сравнения с учётом того, что игра дописывает ответ
    до канонического вида («tennis» → «doubles tennis», docs/GAME_NOTES.md)."""
    return frozenset(_stem(w) for w in normalize_answer(s).split() if w not in _STOP)


def same_answer_likely(a: frozenset[str], b: frozenset[str]) -> bool:
    """Слова одного ответа целиком входят в другой — скорее всего игра считает их одним ответом."""
    return bool(a) and bool(b) and (a <= b or b <= a)


def normalize_prompt(s: str) -> str:
    """Для ключа памяти: lower, без пунктуации и лишних пробелов (SPEC п. 8)."""
    s = _strip_diacritics(s).lower()
    s = _NON_WORD.sub(" ", s)
    return _SPACES.sub(" ", s).strip()
