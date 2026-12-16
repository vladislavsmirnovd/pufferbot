"""Разбор кандидатов из «грязного» вывода модели (SPEC п. 10)."""

from __future__ import annotations

import pytest

from pufferbot.parser import parse_candidates
from pufferbot.text import normalize_answer, normalize_prompt


def test_clean_json_array() -> None:
    p = parse_candidates('["France", "Italy", "Peru"]')
    assert p.candidates == ["France", "Italy", "Peru"] and p.json_ok


def test_missing_bracket_after_stop() -> None:
    # stop="]" съедает закрывающую скобку
    p = parse_candidates('["Bolivia", "India", "Zambia"')
    assert p.candidates == ["Bolivia", "India", "Zambia"] and p.json_ok


def test_code_fence_and_preamble() -> None:
    p = parse_candidates('Sure! Here you go:\n```json\n["Neon", "Argon"]\n```')
    assert p.candidates == ["Neon", "Argon"]


def test_truncated_mid_string_final() -> None:
    p = parse_candidates('["Mercury", "Venus", "Ear')
    assert p.candidates == ["Mercury", "Venus"] and not p.json_ok


def test_streaming_only_complete_items() -> None:
    assert parse_candidates('["Mercury", "Ven', final=False).candidates == ["Mercury"]
    assert parse_candidates('["Mer', final=False).candidates == []
    assert parse_candidates("", final=False).candidates == []


def test_numbered_list() -> None:
    p = parse_candidates("1. Labrador Retriever\n2) Poodle\n- Beagle\n* Pug.")
    assert p.candidates == ["Labrador Retriever", "Poodle", "Beagle", "Pug"]


def test_comma_list_and_quotes() -> None:
    p = parse_candidates("“Hamlet”, 'Macbeth', Othello")
    assert p.candidates == ["Hamlet", "Macbeth", "Othello"]


def test_streaming_plain_list_drops_last_piece() -> None:
    assert parse_candidates("Hamlet, Macb", final=False).candidates == ["Hamlet"]


def test_dedupe_and_junk() -> None:
    p = parse_candidates('["The Beatles", "beatles", "", "Here are some answers", '
                         '"This one is a very long explanation that goes on and on and on"]')
    assert p.candidates == ["The Beatles"]


def test_escaped_quotes_and_unicode() -> None:
    p = parse_candidates(r'["Côte d\"Ivoire", "São Tomé"]')
    assert p.candidates == ['Côte d"Ivoire', "São Tomé"]


def test_non_string_items_fall_back() -> None:
    p = parse_candidates('["Mars", 3, "Venus"]')
    assert p.candidates == ["Mars", "Venus"] and not p.json_ok


@pytest.mark.parametrize("raw,norm", [
    ("The Gambia", "gambia"), ("  São  Tomé ", "sao tome"), ("Rock & Roll", "rock and roll"),
    ("A Bug's Life", "bug s life"), ("WALL·E", "wall e"),
])
def test_normalize_answer(raw: str, norm: str) -> None:
    assert normalize_answer(raw) == norm


def test_normalize_prompt() -> None:
    assert normalize_prompt("Name a country ending in -ia!") == "name a country ending in ia"
