// Фаза 0: разведка. Внедряется во все фреймы через add_init_script.
// Только читает DOM (Конституция, ст. II). Пароли и поля логина не логируются.
(() => {
  if (window.__pufferRecon) return;
  window.__pufferRecon = true;

  const HOSTS = __PUFFER_HOSTS__; // подставляется из Python
  const host = location.hostname;
  if (!HOSTS.some((h) => host === h || host.endsWith("." + h))) return;

  const MAX_TEXT = 300;
  const MAX_HTML = 400;
  const FLUSH_MS = 30;
  const COALESCE_MS = 200; // атрибуты/текст одного элемента — не чаще 5 раз/с
  const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "LINK", "META"]);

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

  // Поле считается чувствительным, если это пароль/логин или оно в форме с паролем.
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

  // --- отправка в Python пачками ---
  let buf = [];
  let flushTimer = null;
  const flush = () => {
    flushTimer = null;
    if (!buf.length) return;
    const batch = buf;
    buf = [];
    try {
      const p = window.__reconLog({ frame: location.href, events: batch });
      if (p && p.catch) p.catch(() => {});
    } catch (_) {}
  };
  const push = (ev) => {
    if (ev.t == null) ev.t = Date.now();
    buf.push(ev);
    if (!flushTimer) flushTimer = setTimeout(flush, FLUSH_MS);
  };

  // Склейка частых изменений одного элемента (таймеры, анимации фитиля).
  const pending = new Map();
  setInterval(() => {
    if (!pending.size) return;
    for (const ev of pending.values()) push(ev);
    pending.clear();
  }, COALESCE_MS);
  const coalesce = (key, ev) => {
    const prev = pending.get(key);
    if (prev) {
      ev.old = prev.old;           // первое старое значение в окне
      ev.n = (prev.n || 1) + 1;    // сколько изменений склеено
    }
    ev.t = Date.now();
    pending.set(key, ev);
  };

  // --- MutationObserver ---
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

  // --- действия пользователя: как отправляется ответ ---
  window.addEventListener("keydown", (e) => {
    if (e.key === "F8") {
      e.preventDefault();
      push({ k: "marker", what: "snapshot" });
      flush();
      try {
        const p = window.__reconSnapshot();
        if (p && p.catch) p.catch(() => {});
      } catch (_) {}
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
    const t = e.target;
    push({ k: "focus", p: path(t), a: attrs(t) });
  }, true);

  window.addEventListener("submit", (e) => {
    push({ k: "submit", p: path(e.target), a: attrs(e.target) });
  }, true);

  // --- общая информация о странице: есть ли canvas, iframe, shadow DOM ---
  const pageInfo = () => {
    let shadow = 0;
    document.querySelectorAll("*").forEach((el) => { if (el.shadowRoot) shadow++; });
    push({
      k: "page",
      title: document.title,
      canvases: Array.from(document.querySelectorAll("canvas")).map((c) => ({
        el: path(c), w: c.width, h: c.height,
      })),
      iframes: Array.from(document.querySelectorAll("iframe")).map((f) => f.src),
      shadowRoots: shadow,
      textLen: (document.body && document.body.innerText.length) || 0,
    });
  };
  window.addEventListener("load", () => setTimeout(pageInfo, 1500));
})();
