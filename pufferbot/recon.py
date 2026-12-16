"""Фаза 0: разведка DOM игры.

Запуск:  uv run python -m pufferbot.recon

Открывает игру в headed Chromium с persistent-профилем, пишет все изменения
текста/DOM в recon_log.jsonl, по F8 в окне игры сохраняет снапшот
(HTML всех фреймов + скриншот + состояние полей ввода) в recon_snapshots/.

Только чтение DOM (Конституция, ст. II): сетевой трафик игры не трогаем.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Frame, Page, async_playwright

from pufferbot.config import load_settings

log = logging.getLogger("pufferbot.recon")

INJECT_JS = Path(__file__).with_name("recon_inject.js")

# Состояние полей ввода и страницы для снапшота. Значения чувствительных полей не сохраняем.
SNAPSHOT_STATE_JS = """
() => {
  const desc = (el) => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + CSS.escape(el.id);
    for (const c of Array.from(el.classList || []).slice(0, 4)) s += '.' + CSS.escape(c);
    return s;
  };
  const path = (el) => {
    const parts = [];
    let n = el;
    for (let i = 0; n && n.nodeType === 1 && i < 8; i++) {
      parts.unshift(desc(n));
      if (n.id) break;
      n = n.parentElement;
    }
    return parts.join(' > ');
  };
  const sensitive = (el) => {
    const type = (el.getAttribute('type') || '').toLowerCase();
    const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
    if (['password', 'email', 'tel'].includes(type)) return true;
    if (/(password|username|email|cc-|one-time-code)/.test(ac)) return true;
    const form = el.closest('form');
    return !!(form && form.querySelector('input[type=password]'));
  };
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
  };
  const inputs = Array.from(
    document.querySelectorAll('input, textarea, [contenteditable=""], [contenteditable=true]')
  ).map((el) => ({
    el: path(el),
    type: el.getAttribute('type'),
    placeholder: el.getAttribute('placeholder'),
    value: sensitive(el) ? null : ('value' in el ? el.value : el.innerText),
    disabled: !!el.disabled,
    readonly: !!el.readOnly,
    focused: document.activeElement === el,
    visible: visible(el),
  }));
  const buttons = Array.from(document.querySelectorAll('button, [role=button], input[type=submit]'))
    .filter(visible)
    .map((el) => ({ el: path(el), text: (el.innerText || el.value || '').trim().slice(0, 60),
                    disabled: !!el.disabled }));
  let shadow = 0;
  document.querySelectorAll('*').forEach((el) => { if (el.shadowRoot) shadow++; });
  return {
    url: location.href,
    title: document.title,
    active: document.activeElement ? path(document.activeElement) : null,
    inputs,
    buttons,
    canvases: Array.from(document.querySelectorAll('canvas'))
      .map((c) => ({ el: path(c), w: c.width, h: c.height, visible: visible(c) })),
    iframes: Array.from(document.querySelectorAll('iframe')).map((f) => f.src),
    shadowRoots: shadow,
    bodyTextLen: document.body ? document.body.innerText.length : 0,
  };
}
"""


def _now_ms() -> int:
    return int(time.time() * 1000)


class Recon:
    """Сессия разведки: пишет события DOM и снапшоты на диск."""

    def __init__(self, log_path: Path, snapshots_dir: Path, hosts: list[str]) -> None:
        self.log_path = log_path
        self.snapshots_dir = snapshots_dir
        self.hosts = hosts
        self._fh: TextIO | None = None
        self.events = 0
        self.snapshots = 0
        self._snap_lock = asyncio.Lock()

    def open(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self._fh = self.log_path.open("a", encoding="utf-8", buffering=1)

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None

    def write(self, event: dict[str, Any]) -> None:
        if self._fh is None:
            return
        event.setdefault("rt", _now_ms())
        self._fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.events += 1

    def inject_script(self) -> str:
        return INJECT_JS.read_text(encoding="utf-8").replace(
            "__PUFFER_HOSTS__", json.dumps(self.hosts)
        )

    async def attach(self, context: BrowserContext) -> None:
        await context.expose_binding("__reconLog", self._on_batch)
        await context.expose_binding("__reconSnapshot", self._on_snapshot_request)
        await context.add_init_script(script=self.inject_script())
        context.on("page", self._watch_page)
        for page in context.pages:
            self._watch_page(page)

    def _watch_page(self, page: Page) -> None:
        def on_nav(frame: Frame) -> None:
            self.write({"k": "nav", "t": _now_ms(), "main": frame == page.main_frame,
                        "url": frame.url})

        page.on("framenavigated", on_nav)

    def _on_batch(self, source: dict[str, Any], batch: dict[str, Any]) -> None:
        rt = _now_ms()
        frame = batch.get("frame")
        for ev in batch.get("events", []):
            ev["rt"] = rt
            ev["frame"] = frame
            self.write(ev)

    async def _on_snapshot_request(self, source: dict[str, Any]) -> None:
        page: Page = source["page"]
        try:
            path = await self.snapshot(page)
            log.info("Снапшот сохранён: %s", path)
        except Exception:
            log.exception("Не удалось сохранить снапшот")

    async def snapshot(self, page: Page) -> Path:
        async with self._snap_lock:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
            out = self.snapshots_dir / stamp
            out.mkdir(parents=True, exist_ok=True)
            t = _now_ms()

            frames_meta: list[dict[str, Any]] = []
            for i, frame in enumerate(page.frames):
                entry: dict[str, Any] = {"index": i, "url": frame.url,
                                         "main": frame == page.main_frame}
                try:
                    html = await frame.content()
                    name = "page.html" if frame == page.main_frame else f"frame_{i}.html"
                    (out / name).write_text(html, encoding="utf-8")
                    entry["html"] = name
                    entry["state"] = await frame.evaluate(SNAPSHOT_STATE_JS)
                except Exception as exc:  # фрейм мог уйти во время снапшота
                    entry["error"] = repr(exc)
                frames_meta.append(entry)

            try:
                await page.screenshot(path=str(out / "screen.png"))
            except Exception as exc:
                log.warning("Скриншот не удался: %r", exc)

            meta = {"t": t, "url": page.url, "frames": frames_meta}
            (out / "meta.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self.write({"k": "snapshot", "t": t, "dir": str(out)})
            self.snapshots += 1
            return out


def _hosts_for(url: str, extra: list[str]) -> list[str]:
    host = urlparse(url).hostname or ""
    hosts = [host.removeprefix("www.")] if host else []
    return hosts + [h for h in extra if h not in hosts]


async def run(url: str, profile_dir: Path, recon: Recon) -> None:
    recon.open()
    recon.write({"k": "session", "t": _now_ms(), "url": url, "hosts": recon.hosts})
    closed = asyncio.Event()
    try:
        async with async_playwright() as pw:
            context = await pw.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=False,
                no_viewport=True,
            )
            context.on("close", lambda _: closed.set())
            await recon.attach(context)
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(url)
            log.info(
                "Браузер открыт. Войдите в приватную комнату Puffer Party и сыграйте 2–3 раунда.\n"
                "  F8 в окне игры — снапшот (жмите: в лобби, при новом вопросе, когда фуга\n"
                "  у вас, когда у другого, после принятого и отклонённого ответа, в конце раунда).\n"
                "  Закройте окно браузера или Ctrl+C, чтобы завершить."
            )
            await closed.wait()
    finally:
        recon.write({"k": "session_end", "t": _now_ms()})
        recon.close()
        log.info("Готово: событий %d, снапшотов %d. Лог: %s, снапшоты: %s",
                 recon.events, recon.snapshots, recon.log_path, recon.snapshots_dir)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = load_settings()
    parser = argparse.ArgumentParser(description="Фаза 0: разведка DOM игры")
    parser.add_argument("--url", default=settings.game.url)
    parser.add_argument(
        "--host", action="append", default=[],
        help="доп. домен, на котором вести запись (если игра во фрейме с другого домена)",
    )
    args = parser.parse_args()

    recon = Recon(settings.recon.log_file, settings.recon.snapshots_dir,
                  _hosts_for(args.url, args.host))
    try:
        asyncio.run(run(args.url, settings.game.profile_dir, recon))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
