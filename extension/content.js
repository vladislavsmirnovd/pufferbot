// PufferBot content script. Работает только на страницах krillion.io (см. manifest.json).
// Фаза 0: разведка — пишет изменения DOM, действия пользователя и снапшоты по F8.
// Только чтение DOM (Конституция, ст. II). Пароли и поля логина не записываются.
(() => {
  if (window.__pufferbot) return;
  window.__pufferbot = true;

  const MAX_TEXT = 300;
  const MAX_HTML = 400;
  const FLUSH_MS = 30;
  const COALESCE_MS = 200; // атрибуты/текст одного элемента — не чаще 5 раз/с
  const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "LINK", "META"]);

  // ---------- вспомогательные ----------
  const clip = (s, n = MAX_TEXT) => {
    if (s == null) return "";
    s = String(s).replace(/\s+/g, " ").trim();
    return s.length > n ? s.slice(0, n) + "…" : s;
  };

  const desc = (el) => {
    if (!el || el.nodeType !== 1) return "";
    let s = el.tagName.toLowerCase();
    if (el.id) s += "#" + CSS.escape(el.id);
    for (const c of Array.from(el.classList || []).slice(0, 4)) s += "." + CSS.escape(c);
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
    return parts.join(" > ");
  };

  const KEEP_ATTR = /^(id|class|role|type|name|placeholder|disabled|hidden|href|src|alt|title|data-.*|aria-.*)$/;
  const attrs = (el) => {
    const o = {};
    if (!el || !el.attributes) return o;
    for (const a of el.attributes) if (KEEP_ATTR.test(a.name)) o[a.name] = clip(a.value, 120);
    return o;
  };

  // Поле чувствительное, если это пароль/логин или оно в форме с паролем.
  const isSensitive = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const type = (el.getAttribute("type") || "").toLowerCase();
    const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
    if (["password", "email", "tel"].includes(type)) return true;
    if (/(password|username|email|cc-|one-time-code)/.test(ac)) return true;
    const form = el.closest && el.closest("form");
    return !!(form && form.querySelector("input[type=password]"));
  };

  const safeValue = (el) => {
    if (!el || isSensitive(el)) return null;
    if ("value" in el) return clip(el.value, 120);
    if (el.isContentEditable) return clip(el.innerText, 120);
    return null;
  };

  const skip = (el) => !el || SKIP_TAGS.has(el.tagName);

  const nodeInfo = (n) => {
    if (n.nodeType === 3) {
      const t = clip(n.data);
      return t ? { text: t } : null;
    }
    if (n.nodeType !== 1 || SKIP_TAGS.has(n.tagName)) return null;
    return { el: path(n), html: clip(n.outerHTML, MAX_HTML), text: clip(n.textContent) };
  };

  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== "hidden" && st.display !== "none";
  };

  // Состояние страницы для снапшота. Значения чувствительных полей не сохраняются.
  const collectState = () => {
    let shadow = 0;
    document.querySelectorAll("*").forEach((el) => { if (el.shadowRoot) shadow++; });
    return {
      url: location.href,
      title: document.title,
      active: document.activeElement ? path(document.activeElement) : null,
      inputs: Array.from(
        document.querySelectorAll('input, textarea, [contenteditable=""], [contenteditable=true]')
      ).map((el) => ({
        el: path(el),
        type: el.getAttribute("type"),
        placeholder: el.getAttribute("placeholder"),
        value: isSensitive(el) ? null : ("value" in el ? el.value : el.innerText),
        disabled: !!el.disabled,
        readonly: !!el.readOnly,
        focused: document.activeElement === el,
        visible: visible(el),
      })),
      buttons: Array.from(document.querySelectorAll("button, [role=button], input[type=submit]"))
        .filter(visible)
        .map((el) => ({ el: path(el), text: clip(el.innerText || el.value, 60), disabled: !!el.disabled })),
      canvases: Array.from(document.querySelectorAll("canvas"))
        .map((c) => ({ el: path(c), w: c.width, h: c.height, visible: visible(c) })),
      iframes: Array.from(document.querySelectorAll("iframe")).map((f) => f.src),
      shadowRoots: shadow,
      bodyTextLen: document.body ? document.body.innerText.length : 0,
    };
  };

  // ---------- связь с service worker ----------
  let port = null;
  const onMessage = (msg) => {
    if (msg && msg.type === "snap") {
      send({
        type: "snapshot",
        snap: msg.snap,
        frame: location.href,
        top: window === window.top,
        html: "<!doctype html>\n" + document.documentElement.outerHTML,
        state: collectState(),
      });
    }
    // msg.type === "config": режим и селекторы от сервера (понадобятся в Фазе 2).
  };
  const connect = () => {
    if (port) return port;
    try {
      port = chrome.runtime.connect({ name: "pufferbot" });
    } catch (_) {
      return null; // расширение перезагружено — контекст недействителен
    }
    port.onDisconnect.addListener(() => { port = null; });
    port.onMessage.addListener(onMessage);
    return port;
  };
  const send = (msg) => {
    for (let attempt = 0; attempt < 2; attempt++) {
      const p = connect();
      if (!p) return false;
      try {
        p.postMessage(msg);
        return true;
      } catch (_) {
        port = null; // порт умер (перезапуск service worker) — пробуем переподключиться
      }
    }
    return false;
  };

  // ---------- пачки событий ----------
  let buf = [];
  let flushTimer = null;
  const flush = () => {
    flushTimer = null;
    if (!buf.length) return;
    const batch = buf;
    buf = [];
    send({ type: "events", frame: location.href, events: batch });
  };
  const push = (ev) => {
    if (ev.t == null) ev.t = Date.now();
    buf.push(ev);
    if (!flushTimer) flushTimer = setTimeout(flush, FLUSH_MS);
  };

  // Склейка частых изменений одного элемента (таймеры, анимация фитиля).
  const pending = new Map();
  setInterval(() => {
    if (!pending.size) return;
    for (const ev of pending.values()) push(ev);
    pending.clear();
  }, COALESCE_MS);
  const coalesce = (key, ev) => {
    const prev = pending.get(key);
    if (prev) {
      ev.old = prev.old;        // первое старое значение в окне
      ev.n = (prev.n || 1) + 1; // сколько изменений склеено
    }
    ev.t = Date.now();
    pending.set(key, ev);
  };

  // ---------- MutationObserver ----------
  const obs = new MutationObserver((records) => {
    for (const r of records) {
      if (r.type === "characterData") {
        const el = r.target.parentElement;
        if (skip(el)) continue;
        const p = path(el);
        coalesce("t|" + p, { k: "text", p, a: attrs(el), old: clip(r.oldValue), new: clip(el.textContent) });
      } else if (r.type === "childList") {
        const el = r.target.nodeType === 1 ? r.target : r.target.parentElement;
        if (skip(el)) continue;
        const added = Array.from(r.addedNodes).map(nodeInfo).filter(Boolean);
        const removed = Array.from(r.removedNodes).map(nodeInfo).filter(Boolean);
        if (!added.length && !removed.length) continue;
        push({ k: "nodes", p: path(el), a: attrs(el), added, removed, text: clip(el.textContent) });
      } else if (r.type === "attributes") {
        const el = r.target;
        if (skip(el)) continue;
        if (r.attributeName === "value" && isSensitive(el)) continue;
        const p = path(el);
        coalesce("a|" + p + "|" + r.attributeName, {
          k: "attr", p, name: r.attributeName,
          old: clip(r.oldValue, 160), new: clip(el.getAttribute(r.attributeName), 160),
        });
      }
    }
  });
  obs.observe(document, {
    subtree: true, childList: true,
    characterData: true, characterDataOldValue: true,
    attributes: true, attributeOldValue: true,
  });

  // ---------- действия пользователя: как отправляется ответ ----------
  window.addEventListener("keydown", (e) => {
    if (e.key === "F8") {
      e.preventDefault();
      push({ k: "marker", what: "snapshot" });
      flush();
      send({ type: "snap-request" });
      return;
    }
    if (e.key === "Enter") {
      const t = e.target;
      push({ k: "enter", p: path(t), a: attrs(t), value: safeValue(t) });
    }
  }, true);

  window.addEventListener("click", (e) => {
    const t = e.target;
    push({ k: "click", p: path(t), a: attrs(t), text: clip(t.innerText || t.textContent, 80) });
  }, true);

  window.addEventListener("focusin", (e) => {
    push({ k: "focus", p: path(e.target), a: attrs(e.target) });
  }, true);

  window.addEventListener("submit", (e) => {
    push({ k: "submit", p: path(e.target), a: attrs(e.target) });
  }, true);

  // SPA-навигация (pushState) не даёт событий загрузки — следим за URL сами.
  let lastUrl = location.href;
  setInterval(() => {
    if (location.href !== lastUrl) {
      push({ k: "nav", old: lastUrl, url: location.href });
      lastUrl = location.href;
    }
  }, 250);

  push({ k: "nav", url: location.href, top: window === window.top, load: true });
  window.addEventListener("load", () => setTimeout(() => {
    const s = collectState();
    push({ k: "page", title: s.title, canvases: s.canvases, iframes: s.iframes,
           shadowRoots: s.shadowRoots, textLen: s.bodyTextLen });
  }, 1500));
})();
