// PufferBot service worker: мост между content script на странице игры и локальной программой.
// Сеть: только WebSocket на 127.0.0.1 (Конституция, ст. V).

// По умолчанию совпадает с [panel] host/port в config.toml; меняется в боковой панели расширения.
const DEFAULT_SERVER = "ws://127.0.0.1:8765/ws/ext";
const MAX_QUEUE = 2000;
// Очередь нужна только на короткие обрывы связи. Пока программа не запущена, ничего не копим:
// события старше QUEUE_TTL_MS отбрасываются и на сервер не попадают.
const QUEUE_TTL_MS = 10000;
const PING_MS = 20000;

const state = { connected: false, serverUrl: DEFAULT_SERVER, sent: 0, dropped: 0, lastError: null };
const ports = new Set();      // content script во вкладках игры
const panelPorts = new Set(); // боковая панель (sidepanel.html)
let ws = null;
let queue = [];
let lastConfig = null;
let lastBot = null;
let lastPanel = null;

// Значок расширения открывает боковую панель рядом с игрой.
chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
let reconnectTimer = null;
let backoff = 1000;

async function connectWs() {
  if (ws && (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)) return;
  const { serverUrl } = await chrome.storage.local.get("serverUrl");
  state.serverUrl = serverUrl || DEFAULT_SERVER;
  try {
    ws = new WebSocket(state.serverUrl);
  } catch (e) {
    state.lastError = `WebSocket: ${(e && e.message) || e}`;
    ws = null;
    scheduleReconnect();
    return;
  }
  ws.onopen = () => {
    state.connected = true;
    state.lastError = null;
    backoff = 1000;
    wsSend({ type: "hello", version: chrome.runtime.getManifest().version });
    drain();
  };
  ws.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch (_) { return; }
    if (msg.type === "panel") { // состояние для боковой панели — только ей
      lastPanel = msg;
      for (const p of panelPorts) p.postMessage(msg);
      return;
    }
    if (msg.type === "config") lastConfig = msg;
    if (msg.type === "bot") lastBot = msg;
    for (const p of ports) p.postMessage(msg); // config, bot, type — во все вкладки игры
  };
  ws.onclose = (ev) => {
    if (state.connected || !state.lastError) {
      state.lastError = `закрыто: код ${ev.code}${ev.reason ? ", " + ev.reason : ""}` +
        (ev.code === 1006 ? " (сервер не запущен или отклонил подключение)" : "");
    }
    state.connected = false;
    ws = null;
    // Сервер ушёл — бот на странице выключается, пока не придёт новый режим.
    lastBot = { type: "bot", mode: "off" };
    for (const p of ports) p.postMessage(lastBot);
    lastPanel = null;
    for (const p of panelPorts) p.postMessage({ type: "panel-gone" });
    if (ports.size || panelPorts.size) scheduleReconnect(); // никого нет — не переподключаемся
  };
  ws.onerror = () => {}; // за ним всегда следует onclose
}

function scheduleReconnect() {
  if (reconnectTimer) return;
  reconnectTimer = setTimeout(() => { reconnectTimer = null; connectWs(); }, backoff);
  backoff = Math.min(backoff * 2, 5000);
}

function wsSend(msg) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return false;
  ws.send(JSON.stringify(msg));
  state.sent++;
  return true;
}

function dropStale() {
  const cutoff = Date.now() - QUEUE_TTL_MS;
  while (queue.length && queue[0].at < cutoff) { queue.shift(); state.dropped++; }
}

function drain() {
  dropStale();
  while (queue.length && wsSend(queue[0].msg)) queue.shift();
}

function forward(msg) {
  if (wsSend(msg)) return;
  queue.push({ msg, at: Date.now() });
  dropStale();
  if (queue.length > MAX_QUEUE) { queue.shift(); state.dropped++; }
}

setInterval(() => wsSend({ type: "ping", t: Date.now() }), PING_MS);

async function snapshot(port) {
  const tab = port.sender.tab;
  const snap = `${Date.now()}-${tab.id}`;
  forward({ type: "snap-start", snap, tab: tab.id, url: tab.url });
  for (const p of ports) if (p.sender.tab && p.sender.tab.id === tab.id) p.postMessage({ type: "snap", snap });
  try {
    // Нужен activeTab: кликните по значку расширения на вкладке игры.
    const png = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "png" });
    forward({ type: "screenshot", snap, png });
  } catch (e) {
    forward({ type: "screenshot", snap, png: null, error: String((e && e.message) || e) });
  }
}

chrome.runtime.onConnect.addListener((port) => {
  if (port.name === "pufferbot-panel") { connectPanel(port); return; }
  if (port.name !== "pufferbot" || !port.sender.tab) return;
  ports.add(port);
  port.onDisconnect.addListener(() => ports.delete(port));
  port.onMessage.addListener((msg) => {
    if (msg.type === "hb") { connectWs(); return; } // пульс вкладки: не пересылаем
    if (msg.type === "snap-request") { snapshot(port); return; }
    if (msg.type === "cmd") return; // команды боту — только из панели, не со страницы игры
    forward({ ...msg, tab: port.sender.tab.id, frameId: port.sender.frameId });
  });
  if (lastConfig) port.postMessage(lastConfig);
  if (lastBot) port.postMessage(lastBot);
  connectWs();
});

// Боковая панель: принимаем только страницу самого расширения (sidepanel.html), а не content script
// со страницы игры. Команды не ставятся в очередь: команда, отданная без связи, не должна
// сработать позже, когда ситуация в игре уже другая.
function connectPanel(port) {
  const s = port.sender;
  if (s.id !== chrome.runtime.id || !s.url || !s.url.startsWith(chrome.runtime.getURL("sidepanel.html"))) {
    port.disconnect();
    return;
  }
  panelPorts.add(port);
  port.onDisconnect.addListener(() => panelPorts.delete(port));
  port.onMessage.addListener((msg) => {
    if (msg && msg.type === "cmd" && !wsSend(msg)) port.postMessage({ type: "cmd-failed", cmd: msg.cmd });
  });
  if (lastPanel) port.postMessage(lastPanel);
  connectWs();
}

// Боковая панель: статус соединения и адрес сервера.
chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg.type === "status") {
    sendResponse({ ...state, queued: queue.length, tabs: ports.size,
                   version: chrome.runtime.getManifest().version });
  } else if (msg.type === "set-server") {
    chrome.storage.local.set({ serverUrl: msg.url || DEFAULT_SERVER }).then(() => {
      if (ws) ws.close();
      else connectWs();
      sendResponse({ ok: true });
    });
    return true;
  }
});
