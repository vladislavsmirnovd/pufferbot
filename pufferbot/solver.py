"""Solver: запрос к локальной LLM и потоковый разбор кандидатов (SPEC п. 5).

Поддерживаются Ollama (/api/chat) и любой OpenAI-совместимый сервер (/v1/chat/completions).
Кандидаты приходят по мере генерации (callback on_candidates), чтобы игровой цикл мог
ответить первым валидным, не дожидаясь конца (SPEC п. 5.2).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import httpx

from pufferbot.config import LLMSettings
from pufferbot.parser import parse_candidates

log = logging.getLogger("pufferbot.solver")

SYSTEM_PROMPT = (
    "You answer trivia prompts from a party game. Each prompt asks to name something\n"
    "that fits a category. Output ONLY a JSON array of 6 short candidate answers,\n"
    "ordered from most common to rarest. Every candidate MUST be factually correct\n"
    "and fit the prompt exactly. No explanations. Use the most standard spelling."
)

ANSWER_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {"type": "string"},
    "minItems": 1,
    "maxItems": 6,
}


def user_message(prompt: str, used: Iterable[str] = ()) -> str:
    used_list = ", ".join(u for u in used if u) or "none"
    return f'Prompt: "{prompt}"\nDo not use: {used_list}'


@dataclass
class SolveResult:
    model: str
    candidates: list[str] = field(default_factory=list)
    json_ok: bool = False
    raw: str = ""
    t_first_token: float | None = None      # с момента запроса, с
    t_first_candidate: float | None = None
    t_done: float | None = None
    tokens: int | None = None
    tok_per_s: float | None = None
    timed_out: bool = False
    error: str | None = None


class LLMError(RuntimeError):
    pass


class Solver:
    def __init__(self, settings: LLMSettings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client or httpx.AsyncClient(base_url=settings.base_url, timeout=None)
        self._own_client = client is None
        self._no_think: set[str] = set()  # модели, которые не принимают параметр think

    async def aclose(self) -> None:
        if self._own_client:
            await self._client.aclose()

    # ---------- служебное ----------
    async def list_models(self) -> list[str]:
        if self.settings.api == "ollama":
            r = await self._client.get("/api/tags")
            r.raise_for_status()
            return [m["name"] for m in r.json().get("models", [])]
        r = await self._client.get("/v1/models")
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", [])]

    async def warmup(self, model: str | None = None) -> float:
        """Загрузить модель в память (keep_alive=-1) коротким запросом. Возвращает время, с."""
        t0 = time.perf_counter()
        res = await self.solve("Name a color", model=model, timeout_s=180)
        if res.error:
            raise LLMError(res.error)
        return time.perf_counter() - t0

    async def unload(self, model: str) -> None:
        if self.settings.api == "ollama":
            await self._client.post("/api/generate", json={"model": model, "keep_alive": 0})

    # ---------- основной запрос ----------
    async def solve(
        self,
        prompt: str,
        used: Iterable[str] = (),
        model: str | None = None,
        on_candidates: Callable[[list[str]], None] | None = None,
        timeout_s: float | None = None,
    ) -> SolveResult:
        model = model or self.settings.model
        res = SolveResult(model=model)
        t0 = time.perf_counter()
        seen = 0

        async def consume() -> None:
            nonlocal seen
            async for piece, stats in self._stream(model, user_message(prompt, used)):
                if piece:
                    if res.t_first_token is None:
                        res.t_first_token = time.perf_counter() - t0
                    res.raw += piece
                    found = parse_candidates(res.raw, final=False).candidates
                    if len(found) > seen:
                        seen = len(found)
                        if res.t_first_candidate is None:
                            res.t_first_candidate = time.perf_counter() - t0
                        if on_candidates:
                            on_candidates(found)
                if stats:
                    res.tokens = stats.get("eval_count")
                    dur = stats.get("eval_duration")
                    if res.tokens and dur:
                        res.tok_per_s = res.tokens / (dur / 1e9)

        try:
            await asyncio.wait_for(consume(), timeout_s or self.settings.timeout_s)
        except TimeoutError:
            res.timed_out = True
        except (httpx.HTTPError, LLMError) as exc:
            res.error = str(exc)
            log.warning("LLM %s: %s", model, exc)

        parsed = parse_candidates(res.raw, final=not res.timed_out)
        res.candidates, res.json_ok = parsed.candidates, parsed.json_ok
        if res.candidates and res.t_first_candidate is None:
            res.t_first_candidate = time.perf_counter() - t0
        res.t_done = time.perf_counter() - t0
        return res

    async def _stream(self, model: str, user: str) -> AsyncIterator[tuple[str, dict[str, Any] | None]]:
        if self.settings.api == "ollama":
            async for item in self._stream_ollama(model, user):
                yield item
        else:
            async for item in self._stream_openai(model, user):
                yield item

    async def _stream_ollama(self, model: str, user: str) -> AsyncIterator[tuple[str, dict[str, Any] | None]]:
        s = self.settings
        options: dict[str, Any] = {"temperature": s.temperature, "top_p": s.top_p, "num_predict": s.num_predict}
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}],
            "stream": True,
            "keep_alive": -1,
            "options": options,
        }
        if s.structured:
            body["format"] = ANSWER_SCHEMA
        else:
            options["stop"] = ["]"]
        if model not in self._no_think:
            body["think"] = False  # SPEC п. 5.1: размышления выключены

        for _attempt in range(2):
            async with self._client.stream("POST", "/api/chat", json=body) as r:
                if r.status_code == 400 and "think" in body:
                    text = (await r.aread()).decode(errors="replace")
                    if "think" in text:
                        log.info("%s не поддерживает think — отправляем без него", model)
                        self._no_think.add(model)
                        body.pop("think")
                        continue
                    raise LLMError(f"HTTP 400: {text[:200]}")
                if r.status_code != 200:
                    raise LLMError(f"HTTP {r.status_code}: {(await r.aread())[:200]!r}")
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise LLMError(str(chunk["error"]))
                    piece = chunk.get("message", {}).get("content", "")
                    yield piece, chunk if chunk.get("done") else None
                return

    async def _stream_openai(self, model: str, user: str) -> AsyncIterator[tuple[str, dict[str, Any] | None]]:
        s = self.settings
        body = {
            "model": model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}],
            "stream": True,
            "temperature": s.temperature,
            "top_p": s.top_p,
            "max_tokens": s.num_predict,
            "stop": ["]"],
        }
        async with self._client.stream("POST", "/v1/chat/completions", json=body) as r:
            if r.status_code != 200:
                raise LLMError(f"HTTP {r.status_code}: {(await r.aread())[:200]!r}")
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                chunk = json.loads(data)
                choices = chunk.get("choices") or [{}]
                yield (choices[0].get("delta") or {}).get("content") or "", None
