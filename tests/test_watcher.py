"""GameWatcher + content script на HTML-снапшотах разведки (SPEC п. 10).

Снапшоты не в git (Конституция, ст. V.3): без recon_snapshots/ тест пропускается.
"""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("playwright")
from playwright.async_api import Error as PlaywrightError, async_playwright  # noqa: E402

from conftest import CHROME_STUB, CONTENT_JS, SNAPSHOTS, strip_scripts  # noqa: E402
from pufferbot import selectors  # noqa: E402
from pufferbot.watcher import GameState, GameWatcher, Rejected, parse_reject  # noqa: E402

# снапшот → ожидания (docs/GAME_NOTES.md, сессии S2 и S3)
EXPECTED = {
    "20261217-014406": dict(in_round=False, private=False, my_turn=False),
    "20261217-014415": dict(in_round=True, private=False, my_turn=False, holder="crab",
                            prompt="Name a job with median annual pay over $100,000 in the US"),
    "20261217-014444": dict(in_round=True, my_turn=True),   # ход мой, но .hold ещё нет
    "20261217-014454": dict(in_round=True, my_turn=True, holder="ed"),
    "20261217-014513": dict(in_round=True, my_turn=False, prompt="Name a term used in tennis"),
    "20261217-014545": dict(in_round=False, my_turn=False),
    "20261217-015214": dict(in_round=False, private=True),
    "20261217-015239": dict(in_round=True, private=True, my_turn=False, holder="crab",
                            prompt="Name a team sport (no esports, board games or card games)"),
    "20261217-015249": dict(in_round=True, private=True, my_turn=True, holder="ed"),
    "20261217-015254": dict(my_turn=True, reject=("tennis", "duplicate")),
    "20261217-015314": dict(my_turn=True, reject=("cs", "not_found"),
                            prompt="Name an African country with more than 20 million people"),
    "20261217-015319": dict(in_round=False, private=True, my_turn=False),
}


async def _states() -> dict[str, GameState]:
    out: dict[str, GameState] = {}
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch()
        except PlaywrightError as exc:
            pytest.skip(f"Chromium недоступен: {exc}")
        for prefix in EXPECTED:
            dirs = sorted(SNAPSHOTS.glob(prefix + "*"))
            if not dirs:
                continue
            # новая вкладка на каждый снапшот: set_content сохраняет window, а с ним и
            # защиту content script от повторного запуска
            page = await browser.new_page()
            await page.route("**/*", lambda r: r.abort())
            await page.set_content(strip_scripts((dirs[0] / "page.html").read_text()))
            await page.evaluate(CHROME_STUB)
            await page.add_script_tag(content=CONTENT_JS)
            await page.evaluate("(s) => window.__deliver({type: 'config', mode: 'game', selectors: s})",
                                selectors.as_dict())
            await page.wait_for_function("window.__sent.some((m) => m.type === 'state')")
            msg = await page.evaluate("window.__sent.filter((m) => m.type === 'state').pop()")
            out[prefix] = GameState.from_message(msg)
            await page.close()
        await browser.close()
    return out


@pytest.fixture(scope="module")
def states() -> dict[str, GameState]:
    if not SNAPSHOTS.exists():
        pytest.skip("нет recon_snapshots/ — снапшоты разведки не в git")
    found = asyncio.run(_states())
    if not found:
        pytest.skip("нужных снапшотов нет")
    return found


@pytest.mark.parametrize("prefix", list(EXPECTED))
def test_snapshot_state(states: dict[str, GameState], prefix: str) -> None:
    if prefix not in states:
        pytest.skip("снапшота нет")
    st, exp = states[prefix], EXPECTED[prefix]
    if "in_round" in exp:
        assert st.in_round is exp["in_round"]
    if "private" in exp:
        assert st.private is exp["private"]
    if "my_turn" in exp:
        assert st.my_turn is exp["my_turn"]
    if "holder" in exp:
        assert [s.name for s in st.seats if s.hold] == [exp["holder"]]
    if "prompt" in exp:
        assert st.prompt == exp["prompt"]
    if "reject" in exp:
        assert parse_reject(st.reject) == exp["reject"]
        events = GameWatcher().update(st)
        assert any(isinstance(e, Rejected) and e.reason == exp["reject"][1] for e in events)


def test_watcher_sequence() -> None:
    """Последовательность событий на синтетических состояниях."""
    from pufferbot.watcher import Accepted, NewQuestion, OtherAccepted, Seat, TurnEnded, TurnStarted

    base = dict(mode="round", phase="answering", privacy="Room AB: private. Make room public")
    w = GameWatcher()
    ev = w.update(GameState(t=1, prompt="Q1", placeholder="crab is up…",
                            seats=(Seat("ed", me=True), Seat("crab", hold=True)), **base))
    assert [type(e).__name__ for e in ev] == ["PrivacyChanged", "NewQuestion"]
    ev = w.update(GameState(t=2, prompt="Q1", placeholder=selectors.MY_TURN_PLACEHOLDER,
                            seats=(Seat("ed", me=True, hold=True), Seat("crab", say="tennis", cls="pf-say on ok")), **base))
    assert [type(e) for e in ev] == [OtherAccepted, TurnStarted]
    # принят мой ответ и сразу новая категория (как в S3) — Accepted раньше NewQuestion
    ev = w.update(GameState(t=3, prompt="Q2", placeholder="crab is up…",
                            seats=(Seat("ed", me=True, say="Mars", cls="pf-say on ok"), Seat("crab", hold=True)), **base))
    assert [type(e) for e in ev] == [Accepted, NewQuestion, TurnEnded]


def test_canonical_text_replaces_typed() -> None:
    """Если игра сначала покажет набранное «ball», а потом «tennis ball», запоминаются оба."""
    from pufferbot.watcher import OtherAccepted, Seat

    base = dict(mode="round", phase="answering", privacy="Room AB: private. Make room public", prompt="Q")
    w = GameWatcher()
    w.update(GameState(t=1, seats=(Seat("ed", me=True), Seat("crab", hold=True)), **base))
    ev1 = w.update(GameState(t=2, seats=(Seat("ed", me=True), Seat("crab", say="ball", cls="pf-say on ok")), **base))
    ev2 = w.update(GameState(t=3, seats=(Seat("ed", me=True), Seat("crab", say="tennis ball", cls="pf-say on ok")), **base))
    assert [e.answer for e in ev1 + ev2 if isinstance(e, OtherAccepted)] == ["ball", "tennis ball"]
