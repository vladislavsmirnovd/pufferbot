"""Фаза 1: бенчмарк скорости и качества моделей (SPEC п. 4).

Запуск:  uv run python -m pufferbot.bench --models qwen3:4b-instruct,gemma3:4b --mode both

Для каждой модели и режима (free — stop="]", structured — JSON-схема) прогоняет вопросы
из tests/prompts.txt и печатает: p50/p95 латентности (до первого кандидата и до конца),
долю валидного JSON, tokens/s, а для вопросов со списком правильных ответов — точность.
Сырые результаты с кандидатами — в bench_results/<время>.jsonl (для ручной проверки).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import platform
import statistics
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from pufferbot.config import load_settings
from pufferbot.solver import SolveResult, Solver
from pufferbot.text import normalize_answer

log = logging.getLogger("pufferbot.bench")

DEFAULT_PROMPTS = Path("tests/prompts.txt")
RESULTS_DIR = Path("bench_results")


@dataclass
class BenchPrompt:
    text: str
    valid: list[set[str]] | None = None  # варианты каждого правильного ответа (нормализованные)

    def is_valid(self, candidate: str) -> bool | None:
        if self.valid is None:
            return None
        key = normalize_answer(candidate)
        return any(key in aliases for aliases in self.valid)


def load_prompts(path: Path) -> list[BenchPrompt]:
    prompts = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        text, _, answers = line.partition("||")
        valid = None
        if answers.strip():
            valid = [
                {normalize_answer(a) for a in group.split("/") if a.strip()}
                for group in answers.split(";")
                if group.strip()
            ]
        prompts.append(BenchPrompt(text.strip(), valid))
    return prompts


def percentile(values: list[float], p: float) -> float | None:
    """Ближайший ранг (без интерполяции)."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


@dataclass
class Row:
    model: str
    mode: str
    load_s: float
    results: list[SolveResult] = field(default_factory=list)
    prompts: list[BenchPrompt] = field(default_factory=list)

    def summary(self, rarity: float) -> dict[str, object]:
        ok = [r for r in self.results if not r.error]
        ttfc = [r.t_first_candidate for r in ok if r.t_first_candidate is not None]
        total = [r.t_done for r in ok if r.t_done is not None]
        tps = [r.tok_per_s for r in ok if r.tok_per_s]
        valid_total = valid_good = top1_n = top1_good = pick_n = pick_good = 0
        for prompt, r in zip(self.prompts, self.results):
            if prompt.valid is None or not r.candidates:
                if prompt.valid is not None:
                    top1_n += 1
                    pick_n += 1
                continue
            flags = [bool(prompt.is_valid(c)) for c in r.candidates]
            valid_total += len(flags)
            valid_good += sum(flags)
            top1_n += 1
            top1_good += flags[0]
            pick_n += 1
            pick_good += flags[round(rarity * (len(flags) - 1))]
        n = len(self.results)
        return {
            "model": self.model,
            "mode": self.mode,
            "n": n,
            "load_s": round(self.load_s, 1),
            "json_ok": sum(r.json_ok for r in self.results) / n if n else 0,
            "cand_avg": statistics.mean(len(r.candidates) for r in self.results) if n else 0,
            "no_cand": sum(not r.candidates for r in self.results),
            "timeouts": sum(r.timed_out for r in self.results),
            "errors": sum(bool(r.error) for r in self.results),
            "ttfc_p50": percentile(ttfc, 50),
            "ttfc_p95": percentile(ttfc, 95),
            "total_p50": percentile(total, 50),
            "total_p95": percentile(total, 95),
            "tok_s": statistics.mean(tps) if tps else None,
            "precision": valid_good / valid_total if valid_total else None,
            "top1": top1_good / top1_n if top1_n else None,
            "pick": pick_good / pick_n if pick_n else None,
        }


def hardware() -> str:
    parts = [platform.platform()]
    if platform.system() == "Darwin":
        try:
            chip = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                                  capture_output=True, text=True, timeout=5).stdout.strip()
            mem = int(subprocess.run(["sysctl", "-n", "hw.memsize"],
                                     capture_output=True, text=True, timeout=5).stdout.strip())
            parts.insert(0, f"{chip}, {mem / 2**30:.0f} GB")
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return "; ".join(parts)


def _fmt(v: object, pct: bool = False) -> str:
    if v is None:
        return "—"
    if pct:
        return f"{float(v) * 100:.0f} %"
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)


def markdown_table(summaries: list[dict[str, object]], rarity: float) -> str:
    head = ("| Модель | Режим | Загрузка, с | Первый кандидат p50 / p95, с | Весь ответ p50 / p95, с | "
            "ток/с | Валидный JSON | Кандидатов | Без кандидатов | Таймауты | Точность* | Топ-1* | "
            f"Выбор при rarity={rarity}* |")
    sep = "|" + "---|" * 13
    lines = [head, sep]
    for s in summaries:
        lines.append(
            f"| {s['model']} | {s['mode']} | {_fmt(s['load_s'])} | {_fmt(s['ttfc_p50'])} / {_fmt(s['ttfc_p95'])} | "
            f"{_fmt(s['total_p50'])} / {_fmt(s['total_p95'])} | {_fmt(s['tok_s'])} | {_fmt(s['json_ok'], True)} | "
            f"{_fmt(s['cand_avg'])} | {s['no_cand']} | {s['timeouts']} | {_fmt(s['precision'], True)} | "
            f"{_fmt(s['top1'], True)} | {_fmt(s['pick'], True)} |"
        )
    lines.append("")
    lines.append("\\* по вопросам с полным списком правильных ответов (`||` в tests/prompts.txt).")
    return "\n".join(lines)


async def run(models: list[str], modes: list[str], prompts: list[BenchPrompt], out: Path) -> list[dict[str, object]]:
    settings = load_settings()
    summaries = []
    with out.open("w", encoding="utf-8") as fh:
        for model in models:
            for mode in modes:
                llm = settings.llm.model_copy(update={"structured": mode == "structured"})
                solver = Solver(llm)
                try:
                    available = await solver.list_models()
                    if model not in available and f"{model}:latest" not in available:
                        log.error("Модели %s нет в %s — пропускаю (ollama pull %s)", model, llm.base_url, model)
                        break
                    load_s = await solver.warmup(model)
                    log.info("%s [%s]: прогрев %.1f с", model, mode, load_s)
                    row = Row(model, mode, load_s, prompts=prompts)
                    for i, prompt in enumerate(prompts, 1):
                        res = await solver.solve(prompt.text, model=model)
                        row.results.append(res)
                        record = asdict(res) | {
                            "mode": mode, "prompt": prompt.text,
                            "valid_flags": [prompt.is_valid(c) for c in res.candidates],
                        }
                        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                        log.info("  %2d/%d %.2f с %s %s", i, len(prompts), res.t_done or 0,
                                 "TIMEOUT" if res.timed_out else "", res.candidates)
                    summaries.append(row.summary(settings.bot.rarity))
                finally:
                    await solver.aclose()
            unloader = Solver(settings.llm)
            try:
                await unloader.unload(model)
            finally:
                await unloader.aclose()
    return summaries


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = load_settings()
    parser = argparse.ArgumentParser(description="Фаза 1: бенчмарк моделей")
    parser.add_argument("--models", default=settings.llm.model, help="через запятую")
    parser.add_argument("--mode", choices=["free", "structured", "both"],
                        default="structured" if settings.llm.structured else "free")
    parser.add_argument("--prompts", type=Path, default=DEFAULT_PROMPTS)
    args = parser.parse_args()

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    modes = ["free", "structured"] if args.mode == "both" else [args.mode]
    prompts = load_prompts(args.prompts)
    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = RESULTS_DIR / f"{stamp}.jsonl"

    summaries = asyncio.run(run(models, modes, prompts, out))
    table = markdown_table(summaries, settings.bot.rarity)
    report = (f"Железо: {hardware()}\nLLM: {settings.llm.base_url} ({settings.llm.api}), "
              f"timeout_s={settings.llm.timeout_s}, num_predict={settings.llm.num_predict}\n"
              f"Вопросов: {len(prompts)} ({sum(p.valid is not None for p in prompts)} со списком ответов)\n\n"
              f"{table}\n")
    (RESULTS_DIR / f"{stamp}.md").write_text(report, encoding="utf-8")
    print("\n" + report)
    print(f"Сырые результаты: {out}")


if __name__ == "__main__":
    main()
