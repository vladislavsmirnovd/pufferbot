const $ = (id) => document.getElementById(id);

async function refresh() {
  const s = await chrome.runtime.sendMessage({ type: "status" });
  if (!s) return;
  $("conn").textContent = s.connected ? "подключён" : "нет связи";
  $("conn").className = s.connected ? "ok" : "bad";
  for (const k of ["tabs", "sent", "queued", "dropped"]) $(k).textContent = s[k];
  if (document.activeElement !== $("url")) $("url").value = s.serverUrl;
}

$("save").addEventListener("click", async () => {
  await chrome.runtime.sendMessage({ type: "set-server", url: $("url").value.trim() });
  refresh();
});

refresh();
setInterval(refresh, 1000);
