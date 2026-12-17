// Боковая панель PufferBot (SPEC п. 6): состояние приходит с сервера через background.js,
// команды уходят туда же. Текст со страницы игры выводится только через textContent.
// Вкладок игры может быть несколько: панель показывает активную вкладку своего окна,
// а если она не игровая — выбранную в переключателе.

const $ = (id) => document.getElementById(id);
const GAME = {
  unknown: "нет данных — откройте вкладку игры", lobby: "лобби", round: "раунд (между ходами)",
  my_turn: "мой ход", their_turn: "ход другого игрока",
};
const RESULT = {
  accepted: ["принят", "ok"], rejected: ["отказ", "bad"], turn_ended: ["ход закончился", "warn"],
  timeout: ["нет ответа игры", "warn"], refused: ["ввод не выполнен", "bad"],
};
const REASON = { not_found: "нет в списке игры (no echo)", duplicate: "уже называли", other: "" };
const TAG = { used: "назван", sent: "отправлен", skip: "не по буквам" };

let port = null;
const snaps = new Map(); // вкладка → последнее состояние с сервера (type: "panel")
let snap = null;         // состояние показываемой вкладки
let activeTab = null;    // активная вкладка окна, где открыта панель
let pinned = null;       // вкладка, выбранная в переключателе
let link = null;   // статус соединения расширение ↔ сервер
let sendable = []; // кандидаты, доступные по клавишам 1…9
let dragging = false; // пользователь двигает слайдер — не перетираем значение с сервера
let stickLog = true;
const drawn = {};  // ключ уже нарисованного по разделам — не перерисовываем без изменений

function connect() {
  port = chrome.runtime.connect({ name: "pufferbot-panel" });
  port.onMessage.addListener((m) => {
    if (m.type === "panel") snaps.set(m.tab, m);
    else if (m.type === "panel-close") snaps.delete(m.tab);
    else if (m.type === "panel-gone") snaps.clear();
    else if (m.type === "cmd-failed") note("Нет связи с программой — команда не отправлена");
    render();
  });
  port.onDisconnect.addListener(() => { port = null; setTimeout(connect, 500); });
}

function cmd(name, value) {
  if (!port) connect();
  port.postMessage({ type: "cmd", cmd: name, value, tab: snap ? snap.tab : null });
}

function pickSnap() {
  if (activeTab != null && snaps.has(activeTab)) return snaps.get(activeTab);
  if (pinned != null && snaps.has(pinned)) return snaps.get(pinned);
  return snaps.size ? snaps.values().next().value : null;
}

const tabLabel = (s) => (s.player ? `${s.player}` : `вкладка ${s.tab}`) +
  (s.game === "my_turn" ? " — мой ход" : "");

async function refreshActive() {
  try {
    const [t] = await chrome.tabs.query({ active: true, currentWindow: true });
    activeTab = t ? t.id : null;
  } catch (_) { activeTab = null; }
  render();
}

let localNote = "";
function note(text) { localNote = text; render(); setTimeout(() => { localNote = ""; render(); }, 4000); }

function changed(section, value) {
  const key = JSON.stringify(value);
  if (drawn[section] === key) return false;
  drawn[section] = key;
  return true;
}

function setDot(el, text, cls) { el.textContent = text; el.className = "dot " + (cls || "dim"); }

function render() {
  snap = pickSnap();
  const online = !!(link && link.connected && snap);
  // переключатель вкладок — когда их больше одной
  $("sessRow").hidden = snaps.size < 2;
  if (snaps.size >= 2 && changed("sess", [[...snaps.values()].map((s) => [s.tab, tabLabel(s)]), snap && snap.tab])) {
    const sel = $("sess");
    sel.replaceChildren();
    for (const s of snaps.values()) {
      const o = document.createElement("option");
      o.value = String(s.tab); o.textContent = tabLabel(s); o.selected = snap && s.tab === snap.tab;
      sel.append(o);
    }
  }
  // статус
  if (link) {
    setDot($("sServer"), link.connected ? "подключён" : "нет связи", link.connected ? "ok" : "bad");
    $("ver").textContent = "v" + link.version;
  }
  if (!online) {
    setDot($("sModel"), "—"); setDot($("sRoom"), "—"); $("sGame").textContent = "—"; $("sPlayer").textContent = "—";
  } else {
    const l = snap.llm;
    setDot($("sModel"), `${l.model} · ${l.status}`, l.ready ? "ok" : (l.status.startsWith("ошибка") ? "bad" : "warn"));
    if (!snap.privacy) setDot($("sRoom"), "неизвестно — бот выключен", "warn");
    else setDot($("sRoom"), snap.private ? "приватная" : "не приватная — бот выключен", snap.private ? "ok" : "bad");
    $("sGame").textContent = GAME[snap.game] + (snap.game === "their_turn" && snap.holder ? `: ${snap.holder}` : "");
    $("sGame").className = snap.game === "my_turn" ? "ok" : "";
    $("sPlayer").textContent = (snap.player || "—") + (snaps.size > 1 ? ` · вкладок игры: ${snaps.size}` : "");
  }

  // режим
  for (const b of $("modes").querySelectorAll("button")) {
    b.disabled = !online;
    b.classList.toggle("on", online && b.dataset.mode === snap.mode);
  }
  let modeNote = localNote;
  if (!modeNote && online && snap.mode !== snap.effective) modeNote = "Бот работает только в приватной комнате — сейчас Off.";
  if (!modeNote && !online) modeNote = link && link.connected
    ? "Откройте вкладку игры krillion.io/party" : "Запустите программу: uv run python -m pufferbot";
  $("modeNote").textContent = modeNote;
  $("modeNote").className = "hint " + (modeNote ? "warn" : "");

  // вопрос и кандидаты
  const q = online ? snap.question : null;
  $("qLabel").textContent = online && snap.category ? `Вопрос · ${snap.category}` : "Вопрос";
  $("question").textContent = q || "ждём вопрос…";
  $("question").className = q ? "" : "dim";
  const cands = online ? snap.candidates : [];
  const canSend = online && snap.can_send;
  if (changed("cands", [cands, canSend])) {
    const box = $("cands");
    box.replaceChildren();
    sendable = [];
    // Сверху — подходящие (в порядке модели), ниже — не подходящие по буквам, внизу — уже названные.
    const rank = { ok: 0, skip: 1, sent: 2, used: 2 };
    const ordered = [...cands].sort((a, b) => rank[a.status] - rank[b.status]);
    for (const c of ordered) {
      const ok = canSend && (c.status === "ok" || c.status === "skip");
      const b = document.createElement("button");
      b.className = `cand ${c.status}${c.next ? " next" : ""}`;
      b.disabled = !ok;
      const n = document.createElement("span"); n.className = "n";
      if (ok && sendable.length < 9) { sendable.push(c.text); n.textContent = String(sendable.length); }
      const t = document.createElement("span"); t.className = "t"; t.textContent = c.text;
      const tag = document.createElement("span"); tag.className = "tag";
      tag.textContent = TAG[c.status] || (c.next ? "следующий" : "");
      b.append(n, t, tag);
      b.addEventListener("click", () => cmd("send", c.text));
      box.append(b);
    }
    if (q && !cands.length) {
      const d = document.createElement("div"); d.className = "hint";
      d.textContent = snap.llm.busy ? "модель думает…" : "кандидатов нет";
      box.append(d);
    }
  }

  // последний ответ
  const last = online ? snap.last : null;
  if (changed("last", last)) {
    const body = $("lastBody");
    body.replaceChildren();
    body.className = last ? "" : "dim";
    if (!last) body.textContent = "—";
    else {
      const [word, cls] = RESULT[last.result] || ["ждём вердикт…", "dim"];
      const a = document.createElement("div");
      const ans = document.createElement("span"); ans.className = "ans"; ans.textContent = `«${last.answer}» `;
      const res = document.createElement("span"); res.className = cls;
      res.textContent = word + (last.reason && REASON[last.reason] ? ` — ${REASON[last.reason]}` : "");
      a.append(ans, res);
      const times = document.createElement("div"); times.className = "times";
      const ms = (v) => (v == null ? "—" : `${Math.round(v)} мс`);
      times.textContent = `детект ${ms(last.detect_ms)} · llm ${last.llm_s == null ? "—" : last.llm_s.toFixed(2) + " с"}` +
        ` · ввод ${ms(last.type_ms)} · ход→отправка ${ms(last.turn_to_send_ms)}`;
      body.append(a, times);
    }
  }

  // редкость и модель
  $("rarity").disabled = $("model").disabled = $("refreshModels").disabled = !online;
  if (online && !dragging) {
    $("rarity").value = Math.round(snap.rarity * 100);
    $("rarityVal").textContent = `${Math.round(snap.rarity * 100)} %`;
  }
  if (online && changed("models", [snap.llm.models, snap.llm.model])) {
    const sel = $("model");
    sel.replaceChildren();
    const names = snap.llm.models.includes(snap.llm.model) ? snap.llm.models : [snap.llm.model, ...snap.llm.models];
    for (const name of names) {
      const o = document.createElement("option"); o.value = o.textContent = name;
      o.selected = name === snap.llm.model;
      sel.append(o);
    }
  }

  // лог
  const events = online ? snap.log : [];
  if (changed("log", events)) {
    const box = $("log");
    box.replaceChildren();
    for (const e of events) {
      const line = document.createElement("div");
      if (e.level !== "info") line.className = e.level === "error" ? "bad" : "warn";
      const t = document.createElement("span"); t.className = "t"; t.textContent = e.t + " ";
      line.append(t, document.createTextNode(e.text));
      box.append(line);
    }
  }
  // Лог держится у последней строки, пока пользователь сам не прокрутил его вверх
  // (окно лога меняет высоту, когда появляются кандидаты).
  if (stickLog) $("log").scrollTop = $("log").scrollHeight;

  // соединение
  if (link) {
    for (const k of ["tabs", "sent", "queued", "dropped"]) $(k).textContent = link[k];
    $("err").textContent = link.connected ? "" :
      (link.lastError || (link.tabs ? "" : "нет открытых вкладок krillion.io — обновите вкладку игры"));
    if (document.activeElement !== $("url")) $("url").value = link.serverUrl;
  }
}

// ---------- элементы управления ----------
for (const b of $("modes").querySelectorAll("button")) b.addEventListener("click", () => cmd("mode", b.dataset.mode));

$("rarity").addEventListener("input", () => { dragging = true; $("rarityVal").textContent = `${$("rarity").value} %`; });
$("rarity").addEventListener("change", () => { dragging = false; cmd("rarity", Number($("rarity").value) / 100); });
$("model").addEventListener("change", () => cmd("model", $("model").value));
$("log").addEventListener("scroll", () => {
  const box = $("log");
  stickLog = box.scrollHeight - box.scrollTop - box.clientHeight < 20;
});
$("sess").addEventListener("change", () => {
  pinned = Number($("sess").value);
  chrome.tabs.update(pinned, { active: true }).catch(() => {}); // перейти к этой вкладке
  render();
});
chrome.tabs.onActivated.addListener(refreshActive);
chrome.windows.onFocusChanged.addListener(refreshActive);
$("refreshModels").addEventListener("click", () => cmd("models"));
$("save").addEventListener("click", async () => {
  await chrome.runtime.sendMessage({ type: "set-server", url: $("url").value.trim() });
  pollLink();
});

document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
  const k = e.key.toLowerCase();
  if (k === "a") cmd("mode", "auto");
  else if (k === "s") cmd("mode", "suggest");
  else if (k === "o") cmd("mode", "off");
  else if (/^[1-9]$/.test(k) && sendable[Number(k) - 1]) cmd("send", sendable[Number(k) - 1]);
  else return;
  e.preventDefault();
});

async function pollLink() {
  try { link = await chrome.runtime.sendMessage({ type: "status" }); } catch (_) { link = null; }
  render();
}

connect();
refreshActive();
pollLink();
setInterval(pollLink, 1000); // заодно не даёт service worker заснуть, пока панель открыта
