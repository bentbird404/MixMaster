// Home for standard users: the latest list to request from (plus any of your open requests that aren't in it).
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.statusText); return j;
}
const svg = d => `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const ICON = {
  request: svg('<circle cx="12" cy="12" r="9"/><line x1="12" y1="8" x2="12" y2="16"/><line x1="8" y1="12" x2="16" y2="12"/>'),
  declined: svg('<circle cx="12" cy="12" r="9"/><line x1="5.6" y1="5.6" x2="18.4" y2="18.4"/>'),
  play: svg('<polygon points="7 4 20 12 7 20 7 4"/>'),
  download: svg('<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>'),
};
let eps = [], mine = [];
const FAV = new Set(window.FAVS || []);
let favEps = [];   // requestable episodes of your favourite shows

function actions(job, status, pid) {
  if (job) return `<a class="ibtn" href="/job/${esc(job)}/listen" title="Listen">${ICON.play}</a><a class="ibtn" href="/job/${esc(job)}/zip" title="Download zip">${ICON.download}</a>`;
  if (status === "declined") return `<span class="ibtn declined" title="Declined">${ICON.declined}</span>`;
  if (status) return `<span class="ibtn requested" title="Requested">${ICON.request}</span>`;
  return `<button class="ibtn request" data-req="${esc(pid)}" title="Request this episode">${ICON.request}</button>`;
}
const row = (e, act) => `<div class="lt-row" data-show="${esc(e.show)}">
    <img class="thumb" loading="lazy" src="${esc(e.image)}" alt="" onerror="this.style.visibility='hidden'">
    <div class="lt-main"><b>${esc(e.show || "Episode")}</b><div>${esc(e.title)}</div><div class="mut">${esc(e.released)}${e.airs ? ` · airs ${new Date(e.airs + "T12:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" })}` : ""}</div></div>
    <div class="lt-side icons">${act}</div></div>`;

function render() {
  const q = $("#v-q").value.trim().toLowerCase();
  const inList = new Set(eps.map(e => e.pid));
  // open requests made from a pasted link (or that have left the latest list) still show here until filled or expired
  const extra = mine.filter(r => !inList.has(r.pid) && (r.status === "pending" || r.status === "approved"))
    .map(r => ({ pid: r.pid, show: r.show, title: r.title, image: r.image, released: r.released, requested: r.status, synopsis: "" }));
  const all = $("#v-show").value ? eps : extra.concat(eps);
  const list = all.filter(e => !q || `${e.show} ${e.title} ${e.synopsis}`.toLowerCase().includes(q));
  $("#v-meta").textContent = `${list.length === all.length ? "" : list.length + " of "}${all.length} episodes`;
  $("#v-list").innerHTML = list.map(e => row(e, actions(e.job, e.requested, e.pid))).join("")
    || `<p class="mut" style="padding:12px">${all.length ? "Nothing matches." : "No episodes."}</p>`;
  if ($("#fav-new")) {
    const seen = new Set(), want = favEps.concat(eps).filter(e => FAV.has(e.show) && !e.job && !seen.has(e.pid) && seen.add(e.pid))
      .sort((a, b) => (b.released || "").localeCompare(a.released || ""));
    $("#fav-new").innerHTML = want.map(e => row(e, actions(e.job, e.requested, e.pid))).join("");
    window.favFilter?.();
  }
  document.querySelectorAll("#v-list [data-req], #fav-new [data-req]").forEach(b => b.onclick = () => {
    const e = eps.concat(favEps).find(x => x.pid === b.dataset.req); b.disabled = true; ask({ pid: e.pid, title: e.title, show: e.show });
  });
}
async function ask(body) {
  $("#v-msg").innerHTML = "";
  try { await post("/api/requests", body); $("#v-url").value = ""; }
  catch (e) { $("#v-msg").innerHTML = `<div class="warn">${esc(e.message)}</div>`; }
  load();
}
async function load() {
  try {
    const show = $("#v-show").value;
    if (show) $("#v-meta").textContent = "Loading the show's episodes…";
    const d = await (await fetch(show ? `/api/show/${encodeURIComponent(show)}` : "/api/latest")).json(); eps = d.episodes || [];
    if (show && d.show) $("#v-show").selectedOptions[0].textContent = d.show;
  } catch (e) { $("#v-meta").textContent = "Couldn't load the list"; }
  const brands = (window.PICKER || []).filter(p => FAV.has(p.title)).map(p => p.brand);
  favEps = (await Promise.all(brands.map(b => fetch(`/api/show/${b}`).then(r => r.json()).then(d => d.episodes || []).catch(() => [])))).flat();
  mine = await (await fetch("/api/requests")).json().catch(() => []);
  render();
}
$("#v-q").oninput = render;
$("#v-show").onchange = load;
fetch("/api/picker").then(r => r.json()).then(list => {
  if (!list.length) return;
  $("#v-show").insertAdjacentHTML("beforeend", list.map(s => `<option value="${esc(s.brand)}">${esc(s.title || s.brand)}</option>`).join(""));
  $("#v-show").hidden = false;
}).catch(() => {});
$("#v-url-go").onclick = () => $("#v-url").value.trim() && ask({ url: $("#v-url").value.trim() });
load();
