// Maintenance (admin): the download queue and old mixes from the drop folder. Add unlisted is a plain form.
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const CSRF = document.querySelector('meta[name=csrf]')?.content || "";
async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF": CSRF }, body: JSON.stringify(body || {}) });
  const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.statusText); return j;
}

// ---------- queue ----------
async function loadQueue() {
  const box = $("#queue"); if (!box) return;
  let q = []; try { q = await (await fetch("/api/queue")).json(); } catch (e) { return; }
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
  }).join("") || `<p class="mut">Nothing in the queue.</p>`;
  $("#q-list").querySelectorAll("[data-rm]").forEach(b => b.onclick = async () => { await post("/api/queue/remove", { key: b.dataset.rm }); loadQueue(); });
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
  const html = (d.error ? `<div class="warn">${esc(d.error)}</div>` : "")
    + (d.todo.length ? `<div class="row"><h3>To finish (${d.todo.length})</h3><span class="spacer"></span>${d.todo.some(t => t.ready) ? `<button id="imp-split" title="Split every mix here that only needs its CueNation times checked">Split the ${d.todo.filter(t => t.ready).length} filled in from CueNation</button>` : ""}</div>` + d.todo.map(t => row(t.name, [...(t.error ? [`Splitting failed: ${t.error}`] : []), ...t.review].map(esc).join("<br>") || "Not split yet", "mut", `<a class="icon btn" href="/job/${esc(t.id)}">Open</a>`)).join("") : "")
    + (d.items.length ? `<h3>In the folder (${d.items.length})</h3>` + d.items.map(i => row(i.name, esc(i.detail), i.state === "held" ? "err" : "mut")).join("") : "")
    || `<p class="mut">Nothing waiting. Mixes copied into the folder show up here.</p>`;
  if (box.dataset.h !== html) { box.dataset.h = html; $("#imp-list").innerHTML = html;
    const b = $("#imp-split"); if (b) b.onclick = async () => {
      if (!confirm("Split them all without checking the times? They're from another recording, so cuts could be off by the same amount through a whole mix.")) return;
      b.disabled = true; await post("/api/import/split").catch(e => alert(e.message)); loadImport(); }; }
}
if ($("#import")) {
  loadImport(); setInterval(loadImport, 5000);
  $("#imp-check").onclick = async e => { e.target.disabled = true; try { await post("/api/import/check"); } finally { setTimeout(() => { e.target.disabled = false; loadImport(); }, 1500); } };
}
