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


def normalize_prompt(s: str) -> str:
    """Для ключа памяти: lower, без пунктуации и лишних пробелов (SPEC п. 8)."""
    s = _strip_diacritics(s).lower()
    s = _NON_WORD.sub(" ", s)
    return _SPACES.sub(" ", s).strip()
