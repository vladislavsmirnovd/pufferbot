"""Общие помощники тестов: content script на странице без расширения."""

from __future__ import annotations

import re
from pathlib import Path

from pufferbot.bridge import EXTENSION_DIR

CONTENT_JS = (EXTENSION_DIR / "content.js").read_text(encoding="utf-8")

# Заглушка chrome.runtime: сообщения content script копятся в window.__sent,
# сообщения «от сервера» доставляются через window.__deliver(msg).
CHROME_STUB = """
window.__sent = []; window.__listeners = [];
window.chrome = window.chrome || {};
window.chrome.runtime = { connect: () => ({
  postMessage: (m) => window.__sent.push(m),
  onMessage: { addListener: (f) => window.__listeners.push(f) },
  onDisconnect: { addListener: () => {} },
}) };
window.__deliver = (m) => window.__listeners.forEach((f) => f(m));
"""

_SCRIPT = re.compile(r"<script\b.*?</script>", re.S | re.I)


def strip_scripts(html: str) -> str:
    return _SCRIPT.sub("", html)


SNAPSHOTS = Path("recon_snapshots")
