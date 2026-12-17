"""Пересобрать PNG-иконки расширения из SVG: uv run python scripts/render_icons.py

16 px — упрощённый вариант (logo-small.svg), остальные — logo.svg. Рендер через Chromium
из Playwright (dev-зависимость, уже нужна для тестов): uv run playwright install chromium.
"""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path

from playwright.async_api import async_playwright

ICONS = Path(__file__).resolve().parent.parent / "extension" / "icons"


async def main() -> None:
    full = (ICONS / "logo.svg").read_bytes()
    small = (ICONS / "logo-small.svg").read_bytes()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        for size in (16, 32, 48, 128):
            svg = small if size == 16 else full
            page = await browser.new_page(viewport={"width": size, "height": size})
            src = "data:image/svg+xml;base64," + base64.b64encode(svg).decode()
            await page.set_content(f'<body style="margin:0"><img src="{src}" width="{size}" height="{size}" '
                                   'style="display:block"></body>')
            await page.wait_for_timeout(100)
            await page.screenshot(path=ICONS / f"icon{size}.png", omit_background=True)
            await page.close()
        await browser.close()
    print("готово:", ", ".join(f"icon{s}.png" for s in (16, 32, 48, 128)))


if __name__ == "__main__":
    asyncio.run(main())
