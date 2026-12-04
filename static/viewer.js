// Home for standard users: browse the latest list and request episodes; see your requests.
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const CSRF = document.querySelector('meta[name=csrf]')?.content || "";
async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF": CSRF }, body: JSON.stringify(body || {}) });
  const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.statusText); return j;
}
const STATUS = { pending: "requested", approved: "on its way", done: "ready", declined: "declined" };
let eps = [];

function render() {
  const q = $("#v-q").value.trim().toLowerCase();
  const list = eps.filter(e => !q || `${e.show} ${e.title} ${e.synopsis}`.toLowerCase().includes(q));
  $("#v-list").innerHTML = list.map(e => `<div class="lt-row">
      <img class="thumb" loading="lazy" src="${esc(e.image)}" alt="">
      <div class="lt-main"><b>${esc(e.show)}</b><div>${esc(e.title)}</div><div class="mut">${esc(e.released)}${e.days_left != null && e.days_left < 7 ? " · leaving BBC soon" : ""}</div></div>
      <div class="lt-side">${e.have ? `<span class="badge have">✓ here</span>`
        : e.requested ? `<span class="badge queued">${esc(STATUS[e.requested] || e.requested)}</span>`
        : `<button class="icon" data-req="${esc(e.pid)}">Request</button>`}</div></div>`).join("")
    || `<p class="mut" style="padding:12px">${eps.length ? "Nothing matches." : "No episodes."}</p>`;
  $("#v-list").querySelectorAll("[data-req]").forEach(b => b.onclick = () => {
    const e = eps.find(x => x.pid === b.dataset.req); b.disabled = true; ask({ pid: e.pid, title: e.title, show: e.show });
  });
}
async function ask(body) {
  try { const r = await post("/api/requests", body); $("#v-msg").innerHTML = `<p class="ok">✓ ${esc(r.message)}</p>`; $("#v-url").value = ""; }
  catch (e) { $("#v-msg").innerHTML = `<div class="warn">${esc(e.message)}</div>`; }
  load();
}
async function load() {
  try {
    const d = await (await fetch("/api/latest")).json(); eps = d.episodes || [];
    $("#v-meta").textContent = `${eps.length} latest episodes`;
  } catch (e) { $("#v-meta").textContent = "Couldn't load the list"; }
  render();
  const mine = await (await fetch("/api/requests")).json().catch(() => []);
  $("#v-mine").innerHTML = mine.length ? `<h3>Your requests</h3>` + mine.slice().reverse().map(r => `<div class="req-row">
      <span style="flex:1;min-width:0"><b>${esc(r.show || r.url)}</b> ${esc(r.title)}${r.note ? `<br><span class="mut">${esc(r.note)}</span>` : ""}</span>
      ${r.status === "done" && r.job ? `<a class="btn icon" href="/job/${esc(r.job)}/listen">Listen</a>` : `<span class="badge ${r.status === "declined" ? "exp-soon" : "queued"}">${esc(STATUS[r.status] || r.status)}</span>`}</div>`).join("") : "";
}
$("#v-q").oninput = render;
$("#v-url-go").onclick = () => $("#v-url").value.trim() && ask({ url: $("#v-url").value.trim() });
load();
