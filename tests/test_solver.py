"""Solver против подменённого Ollama (без сети и без модели)."""

from __future__ import annotations

import asyncio
import json

import httpx

from pufferbot.config import LLMSettings
from pufferbot.solver import Solver, user_message


def _ollama(chunks: list[str], reject_think: bool = False, delay: float = 0.0):
    seen: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if reject_think and "think" in body:
            return httpx.Response(400, json={"error": f'"{body["model"]}" does not support thinking'})

        async def stream():
            for c in chunks:
                if delay:
                    await asyncio.sleep(delay)
                yield (json.dumps({"message": {"content": c}, "done": False}) + "\n").encode()
            yield (json.dumps({"message": {"content": ""}, "done": True,
                               "eval_count": 20, "eval_duration": 400_000_000}) + "\n").encode()

        return httpx.Response(200, content=stream())

    return handler, seen


def _solver(handler, **kw) -> Solver:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://llm")
    return Solver(LLMSettings(**kw), client=client)


def test_streaming_candidates_and_stats() -> None:
    handler, seen = _ollama(['["Bol', 'ivia", "In', 'dia", "Zambia"'])
    solver = _solver(handler)
    updates: list[list[str]] = []
    res = asyncio.run(solver.solve("Name a country ending in -ia", used=["Russia"], on_candidates=updates.append))
    assert res.candidates == ["Bolivia", "India", "Zambia"] and res.json_ok
    # «India» и «Zambia» закрылись в одном фрагменте — одно обновление на оба
    assert updates == [["Bolivia"], ["Bolivia", "India", "Zambia"]]
    assert res.tok_per_s == 50.0 and res.t_first_candidate is not None
    body = seen[0]
    assert body["think"] is False and body["keep_alive"] == -1
    assert body["options"]["stop"] == ["]"] and body["options"]["num_predict"] == 80
    assert 'Do not use: Russia' in body["messages"][1]["content"]


def test_structured_mode_uses_schema_without_stop() -> None:
    handler, seen = _ollama(['["Neon"]'])
    res = asyncio.run(_solver(handler, structured=True).solve("Name a noble gas"))
    assert res.candidates == ["Neon"]
    assert seen[0]["format"]["type"] == "array" and "stop" not in seen[0]["options"]


def test_model_without_think_is_retried() -> None:
    handler, seen = _ollama(['["Red"'], reject_think=True)
    solver = _solver(handler)
    res = asyncio.run(solver.solve("Name a color", model="gemma3:4b"))
    assert res.candidates == ["Red"] and res.error is None
    assert "think" in seen[0] and "think" not in seen[1]
    asyncio.run(solver.solve("Name a color", model="gemma3:4b"))
    assert "think" not in seen[2]  # запомнили


def test_timeout_keeps_partial_candidates() -> None:
    handler, _ = _ollama(['["Mars", ', '"Venus", ', '"Ear', 'th"'], delay=0.15)
    res = asyncio.run(_solver(handler).solve("Name a planet", timeout_s=0.5))
    assert res.timed_out and res.candidates == ["Mars", "Venus"]


def test_user_message_without_used() -> None:
    assert user_message("Name a fish") == 'Prompt: "Name a fish"\nDo not use: none'
