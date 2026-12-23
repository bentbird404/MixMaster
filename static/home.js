// Home (admin): the queue panel and deleting a mix. The Episodes list itself is episodes.js.
const reload = () => window.EPreload?.();
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const CSRF = document.querySelector('meta[name=csrf]')?.content || "";
async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF": CSRF }, body: JSON.stringify(body || {}) });
  const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.statusText); return j;
}
const mins = s => s ? `${Math.round(s / 60)} min` : "";
const ago = ts => { const m = Math.round((Date.now() / 1000 - ts) / 60); return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`; };

// ---------- queue ----------
async function loadQueue() {
  const box = $("#queue"); if (!box) return;
  let q = []; try { q = await (await fetch("/api/queue")).json(); } catch (e) { return; }
  window.EPqueue?.(q);
  box.hidden = !q.length;
  $("#q-list").innerHTML = q.map(i => {
    const pct = Math.round((i.progress || 0) * 100);
    const later = i.state === "waiting" && i.after * 1000 > Date.now()
      ? ` · starts ${new Date(i.after * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}` : "";
    const state = i.state === "failed" ? `<span class="err">failed: ${esc(i.error)}</span>` : esc(i.state) + later;
    return `<div class="q-row"><span style="flex:1;min-width:0">${esc(i.title || i.pid)}<br><span class="mut">${state}${i.by ? " · " + esc(i.by) : ""}</span></span>
      ${i.state === "downloading" ? `<div class="bar"><div style="width:${pct}%"></div></div>` : ""}
      ${i.state === "failed" ? `<button class="icon" data-retry="${esc(i.pid)}">Retry</button>` : ""}
      ${i.job ? `<a class="icon btn" href="/job/${esc(i.job)}">Open</a>` : ""}
      <button class="icon" data-rm="${esc(i.pid)}" title="Remove from queue">✕</button></div>`;
  }).join("");
  $("#q-list").querySelectorAll("[data-rm]").forEach(b => b.onclick = async () => { await post("/api/queue/remove", { key: b.dataset.rm }); loadQueue(); reload(); });
  $("#q-list").querySelectorAll("[data-retry]").forEach(b => b.onclick = async () => { await post("/api/queue/retry", { pid: b.dataset.retry }); loadQueue(); });
  return q;
}
if ($("#queue")) {
  loadQueue(); setInterval(loadQueue, 3000);
  $("#q-start").onclick = async e => { e.target.disabled = true; try { await post("/api/queue/start"); } finally { e.target.disabled = false; } loadQueue(); };
}

// ---------- old mixes from the drop folder ----------
async function loadImport() {
  const box = $("#import"); if (!box) return;
  let d; try { d = await (await fetch("/api/import")).json(); } catch (e) { return; }
  const row = (name, note, cls, link) => `<div class="q-row"><span style="flex:1;min-width:0;overflow-wrap:anywhere">${esc(name)}<br><span class="${cls}">${note}</span></span>${link || ""}</div>`;
  box.hidden = !(d.items.length || d.todo.length || d.error);
  const html = (d.error ? `<div class="warn">${esc(d.error)}</div>` : "")
    + (d.todo.length ? `<div class="row"><h3>To finish (${d.todo.length})</h3><span class="spacer"></span>${d.todo.some(t => t.ready) ? `<button id="imp-split" title="Split every mix here that only needs its CueNation times checked">Split the ${d.todo.filter(t => t.ready).length} filled in from CueNation</button>` : ""}</div>` + d.todo.map(t => row(t.name, [...(t.error ? [`Splitting failed: ${t.error}`] : []), ...t.review].map(esc).join("<br>") || "Not split yet", "mut", `<a class="icon btn" href="/job/${esc(t.id)}">Open</a>`)).join("") : "")
    + (d.items.length ? `<h3>In the folder (${d.items.length})</h3>` + d.items.map(i => row(i.name, esc(i.detail), i.state === "held" ? "err" : "mut")).join("") : "");
  if (box.dataset.h !== html) { if (box.dataset.h !== undefined) reload(); box.dataset.h = html; $("#imp-list").innerHTML = html;
    const b = $("#imp-split"); if (b) b.onclick = async () => {
      if (!confirm("Split them all without checking the times? They're from another recording, so cuts could be off by the same amount through a whole mix.")) return;
      b.disabled = true; await post("/api/import/split").catch(e => alert(e.message)); loadImport(); }; }
}
if ($("#import")) {
  loadImport(); setInterval(loadImport, 5000);
  $("#imp-check").onclick = async e => { e.target.disabled = true; try { await post("/api/import/check"); } finally { setTimeout(() => { e.target.disabled = false; loadImport(); }, 1500); } };
}

// ---------- library delete ----------
const dlg = $("#del-dlg");
let delId = null;
document.addEventListener("click", e => {
  const b = e.target.closest("[data-del]"); if (!b) return;
  delId = b.dataset.del;
  $("#del-name").textContent = b.dataset.name;
  $("#del-files").checked = false;
  $("#del-files-wrap").hidden = !b.dataset.out;
  $("#del-out").textContent = b.dataset.out;
  dlg.showModal();
});
if (dlg) {
  $("#del-cancel").onclick = () => dlg.close();
  $("#del-ok").onclick = async () => {
    $("#del-ok").disabled = true;
    try { await post(`/api/job/${delId}/delete`, { files: $("#del-files").checked });
      dlg.close(); window.EPdropped?.(delId); }
    catch (e) { alert(e.message); }
    $("#del-ok").disabled = false;
  };
}

