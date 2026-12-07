// Home: latest episodes (search/sort/expiry/have-marks, queue), queue panel, library delete.
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const CSRF = document.querySelector('meta[name=csrf]')?.content || "";
async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF": CSRF }, body: JSON.stringify(body || {}) });
  const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.statusText); return j;
}
const mins = s => s ? `${Math.round(s / 60)} min` : "";
const ago = ts => { const m = Math.round((Date.now() / 1000 - ts) / 60); return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`; };

// ---------- latest ----------
let latest = { episodes: [] }, selected = new Set();
const list = $("#lt-list");

async function loadLatest(refresh) {
  if (!list) return;
  $("#lt-meta").textContent = refresh || $("#lt-show").value ? "Fetching from BBC…" : "Loading…";
  $("#lt-refresh").disabled = true;
  try {
    const show = $("#lt-show").value;
    latest = await (await fetch((show ? `/api/show/${encodeURIComponent(show)}` : "/api/latest") + (refresh ? "?refresh=1" : ""))).json();
    if (show && latest.show) $("#lt-show").selectedOptions[0].textContent = latest.show;   // name looked up just now
    const name = show ? $("#lt-show").selectedOptions[0].textContent + " · " : "";
    $("#lt-meta").textContent = `${name}${latest.episodes.length} episodes · updated ${ago(latest.fetched)}`;
    $("#lt-err").innerHTML = (latest.errors || []).length
      ? `<div class="warn">Couldn't read part of the list: ${latest.errors.map(esc).join("; ")}. Is the VPN connected?</div>` : "";
  } catch (e) { $("#lt-meta").textContent = "Couldn't load the list"; }
  $("#lt-refresh").disabled = false;
  renderLatest();
}

const airs = e => e.airs ? ` · <span title="Out early: BBC lists it as airing on ${esc(e.airs)}">airs ${new Date(e.airs + "T12:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" })}</span>` : "";
function expiryBadge(d) {
  if (d == null) return "";
  const days = Math.floor(d);
  if (d < 0) return `<span class="badge exp-soon">expired</span>`;
  const cls = d <= 7 ? "exp-soon" : d <= 14 ? "exp-mid" : "";
  return `<span class="badge ${cls}" title="BBC removes it after this">${days < 1 ? "expires today" : `${days} day${days === 1 ? "" : "s"} left`}</span>`;
}
function haveBadge(e) {
  if (e.job) {
    const label = e.job.process === "done" ? "saved" : e.job.audio === "ready" ? "downloaded" : "in library";
    return `<span class="badge have">✓ ${label}</span>`;
  }
  if (e.queued === "failed") return `<span class="badge exp-soon" title="See the queue below; tick it to try again">download failed</span>`;
  return e.queued ? `<span class="badge queued">${e.queued === "waiting" ? "queued" : esc(e.queued)}</span>` : "";
}
// Saved episodes and ones already on their way can't be queued; failed or unfinished ones can.
const FAV = new Set(window.FAVS || []);
const star = show => show ? `<button class="ibtn star sm${FAV.has(show) ? " on" : ""}" data-fav="${esc(show)}" title="${FAV.has(show) ? "Remove from" : "Add to"} favourites">${FAV.has(show) ? "★" : "☆"}</button>` : "";
const canQueue = e => !(e.job && e.job.process === "done") && !(e.queued && e.queued !== "failed");
const canPick = e => canQueue(e) || e.hidden;   // hidden ones can always be picked, to unhide them

function renderLatest() {
  const q = $("#lt-q").value.trim().toLowerCase(), hide = $("#lt-hide").checked, sort = $("#lt-sort").value;
  let eps = latest.episodes.filter(e => (!hide || !(e.job && e.job.process === "done")) && (!q || `${e.show} ${e.title} ${e.synopsis}`.toLowerCase().includes(q)));
  if (sort === "exp") eps = [...eps].sort((a, b) => (a.days_left ?? 1e9) - (b.days_left ?? 1e9));
  list.innerHTML = eps.map(e => `<div class="lt-row${e.hidden ? " hid" : ""}" data-pid="${esc(e.pid)}">
      ${canPick(e) ? `<label class="pick" title="Select to queue or hide"><input type="checkbox" data-sel="${esc(e.pid)}" ${selected.has(e.pid) ? "checked" : ""}></label>` : `<span class="pick"></span>`}
      <img class="thumb" loading="lazy" src="${esc(e.image)}" alt="">
      <div class="lt-main"><b>${esc(e.show)}</b><div>${esc(e.title)}</div><div class="mut">${esc(e.synopsis)}</div></div>
      <div class="lt-side"><span class="mut">${esc(e.released)}${airs(e)}${e.duration ? " · " + mins(e.duration) : ""}</span>${expiryBadge(e.days_left)}${haveBadge(e)}${e.hidden ? `<span class="badge" title="Users can't see or request it">hidden</span>` : ""}${star(e.show)}</div>
    </div>`).join("") || `<p class="mut" style="padding:12px">${latest.episodes.length ? "Nothing matches." : "No episodes yet."}</p>`;
  $("#lt-count").textContent = eps.length !== latest.episodes.length ? `Showing ${eps.length} of ${latest.episodes.length}` : "";
  list.querySelectorAll("[data-sel]").forEach(cb => cb.onchange = () => { cb.checked ? selected.add(cb.dataset.sel) : selected.delete(cb.dataset.sel); updateQueueBtn(); });
  updateQueueBtn();
}
const picked = () => latest.episodes.filter(e => selected.has(e.pid));
function updateQueueBtn() {
  const b = $("#lt-queue"), h = $("#lt-hidebtn"); if (!b) return;
  const sel = picked(), q = sel.filter(canQueue).length, unhide = sel.length && sel.every(e => e.hidden);
  b.disabled = !q; b.textContent = q ? `Queue ${q} selected` : "Queue selected";
  h.disabled = !sel.length; h.textContent = unhide ? `Unhide ${sel.length}` : sel.length ? `Hide ${sel.length}` : "Hide";
  h.title = unhide ? "Let users see and request these again" : "Hide from users' Request an Episode list";
}

if (list) {
  $("#lt-q").oninput = renderLatest; $("#lt-sort").onchange = renderLatest; $("#lt-hide").onchange = renderLatest;
  $("#lt-refresh").onclick = () => loadLatest(true);
  $("#lt-show").onchange = () => { selected.clear(); loadLatest(false); };
  fetch("/api/picker").then(r => r.json()).then(list => {
    if (!list.length) return;
    $("#lt-show").insertAdjacentHTML("beforeend", list.map(s => `<option value="${esc(s.brand)}">${esc(s.title || s.brand)}</option>`).join(""));
    $("#lt-show").hidden = false;
  }).catch(() => {});
  $("#lt-queue").onclick = async () => {
    const items = picked().filter(canQueue).map(e => ({ pid: e.pid, title: `${e.show}: ${e.title}` }));
    try { await post("/api/queue", { items, process: $("#lt-process").checked }); selected.clear(); await loadQueue(); await loadLatest(false); }
    catch (err) { $("#lt-err").innerHTML = `<div class="warn">${esc(err.message)}</div>`; }
  };
  $("#lt-hidebtn").onclick = async () => {
    const sel = picked(), hide = !sel.every(e => e.hidden);
    try { await post("/api/latest/hide", { pids: sel.map(e => e.pid), hide }); selected.clear(); await loadLatest(false); }
    catch (err) { $("#lt-err").innerHTML = `<div class="warn">${esc(err.message)}</div>`; }
  };
  loadLatest(false);
}

// ---------- queue ----------
async function loadQueue() {
  const box = $("#queue"); if (!box) return;
  let q = []; try { q = await (await fetch("/api/queue")).json(); } catch (e) { return; }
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
  $("#q-list").querySelectorAll("[data-rm]").forEach(b => b.onclick = async () => { await post("/api/queue/remove", { key: b.dataset.rm }); loadQueue(); loadLatest(false); });
  $("#q-list").querySelectorAll("[data-retry]").forEach(b => b.onclick = async () => { await post("/api/queue/retry", { pid: b.dataset.retry }); loadQueue(); });
  return q;
}
if ($("#queue")) {
  loadQueue(); setInterval(loadQueue, 3000);
  $("#q-start").onclick = async e => { e.target.disabled = true; try { await post("/api/queue/start"); } finally { e.target.disabled = false; } loadQueue(); };
}

// ---------- library delete ----------
const dlg = $("#del-dlg");
let delId = null;
document.querySelectorAll("[data-del]").forEach(b => b.onclick = () => {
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
      document.querySelector(`.lib-row[data-id="${delId}"]`)?.remove(); dlg.close(); loadLatest(false); }
    catch (e) { alert(e.message); }
    $("#del-ok").disabled = false;
  };
}

// ---------- requests (admin) ----------
async function loadRequests() {
  const box = $("#requests"); if (!box) return;
  let all = []; try { all = await (await fetch("/api/requests")).json(); } catch (e) { return; }
  const open = all.filter(r => r.status === "pending" || r.status === "approved");
  box.hidden = !open.length;
  const btn = (r, a, cls, label) => `<button class="icon ${cls}" data-rq="${esc(r.id)}" data-a="${a}">${label}</button>`;
  $("#rq-list").innerHTML = open.map(r => `<div class="req-row">
      <span style="flex:1;min-width:0"><b>${esc(r.show || "Episode")}</b> ${esc(r.title)}<br>
        <span class="mut">asked by ${esc(r.users.join(", "))} · ${new Date(r.created * 1000).toLocaleDateString()} · <a href="${esc(r.url)}" target="_blank" rel="noopener">BBC page</a></span>
        ${r.status === "approved" ? `<br><span class="${r.stuck ? "warn-text" : "mut"}">Approved · ${esc(r.progress)}</span>` : ""}</span>
      ${r.status === "pending" ? btn(r, "approve", "go", "Approve") + btn(r, "decline", "danger", "Decline")
        : (r.stuck ? btn(r, "retry", "go", "Retry") : "") + btn(r, "remove", "danger", "Remove")}</div>`).join("");
  $("#rq-list").querySelectorAll("[data-rq]").forEach(b => b.onclick = async () => {
    b.disabled = true;
    await post(`/api/requests/${b.dataset.rq}`, { action: b.dataset.a });
    loadRequests(); loadQueue(); loadLatest(false);
  });
}
loadRequests(); setInterval(loadRequests, 30000);
