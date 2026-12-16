"""AnswerPicker: повторы, нормализация, редкость, буквенные условия (SPEC п. 10)."""

from __future__ import annotations

import pytest

from pufferbot.picker import AnswerPicker, letter_rules


def _passes(prompt: str, answer: str) -> bool:
    return all(rule(answer) for rule in letter_rules(prompt))


@pytest.mark.parametrize("prompt,good,bad", [
    ("Name a country ending in -ia", ["Bolivia", "Saint Lucia", "The Gambia"], ["China", "Nepal"]),
    ("Name a US state that starts with M", ["Maine", "Montana"], ["Texas"]),
    ("Name an animal starting with the letter Z", ["Zebra"], ["Lion"]),
    ("Name a word ending with the letters 'ing'", ["Running"], ["Runner"]),
    ("Name a word that ends in \"ox\"", ["Fox"], ["Cat"]),
    ("Name a 5-letter word for a fruit", ["Apple", "Mango"], ["Banana", "Fig"]),
    ("Name a city with 6 letters", ["London", "Madrid"], ["Paris"]),
])
def test_letter_rules(prompt: str, good: list[str], bad: list[str]) -> None:
    assert letter_rules(prompt), "правило не распознано"
    assert all(_passes(prompt, a) for a in good)
    assert not any(_passes(prompt, a) for a in bad)


@pytest.mark.parametrize("prompt", [
    "Name a chemical element with a one-letter symbol",  # про символ, не про ответ
    "Name an element with a 2-letter symbol",
    "Name a country not ending in -ia",                  # отрицание — не уверены
    "Name a word ending in a vowel",
    "Name a team sport (no esports, board games or card games)",
    "Name a job with median annual pay over $100,000 in the US",
])
def test_no_rule_when_unsure(prompt: str) -> None:
    assert letter_rules(prompt) == []


def test_filter_and_fallback() -> None:
    p = AnswerPicker("Name a country ending in -ia", rarity=0.0)
    p.add_candidates(["China", "Russia", "Nepal", "Bolivia"])
    assert p.remaining() == ["Russia", "Bolivia"]
    p.mark_sent("Russia")
    p.mark_used("bolivia")
    # подходящих не осталось — берём остальных как есть
    assert p.remaining() == ["China", "Nepal"]


def test_used_sent_and_normalization() -> None:
    p = AnswerPicker("Name a planet", rarity=0.0)
    p.add_candidates(["Mars", "the mars", "Venus", "Earth"])
    assert p.candidates == ["Mars", "Venus", "Earth"]
    p.mark_used("MARS")
    assert p.next() == "Venus"
    p.mark_sent("Venus")
    assert p.next() == "Earth"
    assert set(p.exclusions()) == {"MARS", "Venus"}


@pytest.mark.parametrize("rarity,expected", [(0.0, "A"), (0.3, "B"), (0.5, "C"), (1.0, "E")])
def test_rarity_slider(rarity: float, expected: str) -> None:
    p = AnswerPicker("Name a letter", rarity=rarity)
    p.add_candidates(["A", "B", "C", "D", "E"])
    assert p.next() == expected


def test_empty() -> None:
    assert AnswerPicker("Name a fish").next() is None


@pytest.mark.parametrize("used,candidate", [
    ("doubles tennis", "Tennis"),            # S3: игра дописала «tennis» → «doubles tennis»
    ("tennis ball", "Ball"),                 # S2: «ball» → «tennis ball»
    ("deer", "White-tailed deer"),           # обратное: назван короткий, у модели длинный
    ("Bosnia and Herzegovina", "Bosnia"),
    ("tennis balls", "ball"),                # множественное число
])
def test_likely_used_after_canonicalization(used: str, candidate: str) -> None:
    p = AnswerPicker("Name something", rarity=0.0)
    p.add_candidates([candidate, "Badminton"])
    p.mark_used(used)
    assert p.likely_used(candidate)
    assert p.next() == "Badminton"
    assert p.remaining() == ["Badminton", candidate]  # похожий — в конце


@pytest.mark.parametrize("used,candidate", [
    ("United States", "United Kingdom"),
    ("malt vinegar", "wine vinegar"),
    ("cat", "Catfish"),                      # сравниваем слова, а не подстроки
])
def test_not_likely_used(used: str, candidate: str) -> None:
    p = AnswerPicker("Name something", rarity=0.0)
    p.mark_used(used)
    assert not p.likely_used(candidate)


def test_likely_used_only_as_last_resort() -> None:
    p = AnswerPicker("Name a team sport", rarity=0.0)
    p.add_candidates(["Tennis"])
    p.mark_used("doubles tennis")
    assert p.next() is None
    assert p.next(include_likely=True) == "Tennis"


def test_not_found_does_not_block_longer_variant() -> None:
    """«no echo» на «ball» не значит, что «tennis ball» назван."""
    p = AnswerPicker("Name a type of ball", rarity=0.0)
    p.add_candidates(["ball", "tennis ball"])
    p.mark_sent("ball")
    assert p.next() == "tennis ball"
