// Show page: the show's other episodes on BBC Sounds, to request (those already here are listed above).
(() => {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const svg = d => `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
  const PLUS = svg('<circle cx="12" cy="12" r="9"/><line x1="12" y1="8" x2="12" y2="16"/><line x1="8" y1="12" x2="16" y2="12"/>');
  const NO = svg('<circle cx="12" cy="12" r="9"/><line x1="5.6" y1="5.6" x2="18.4" y2="18.4"/>');
  const mins = s => s ? ` · ${Math.round(s / 60)} min` : "";
  let mine = {};
  const state = e => {   // admin and viewers get different shapes from /api/show
    if (e.job && (e.job === true || typeof e.job === "string" || e.job.process === "done")) return "have";
    if (e.queued || (e.job && typeof e.job === "object")) return "queued";
    return e.requested || mine[e.pid] || "";
  };
  const act = (e, st) => st === "declined" ? `<span class="ibtn declined" title="Declined">${NO}</span>`
    : st ? `<span class="ibtn requested" title="${st === "queued" ? "On its way" : "Requested"}">${PLUS}</span>`
    : `<button class="ibtn request" data-req="${esc(e.pid)}" title="Request this episode">${PLUS}</button>`;
  async function load() {
    let d;
    try { d = await (await fetch(`/api/show/${encodeURIComponent(SHOW_BRAND)}`)).json(); }
    catch (err) { $("#sh-meta").textContent = "Couldn't load the show's episodes"; return; }
    try { mine = Object.fromEntries((await (await fetch("/api/requests")).json()).map(r => [r.pid, r.status])); } catch (err) {}
    const eps = (d.episodes || []).filter(e => state(e) !== "have");
    $("#sh-meta").textContent = (d.errors || []).join(" ") || (eps.length ? `${eps.length} more episode${eps.length === 1 ? "" : "s"} you can ask for` : "Every episode on BBC Sounds is here already.");
    $("#sh-list").innerHTML = eps.map(e => `<div class="lt-row">
      <img class="thumb" loading="lazy" src="${esc(e.image)}" alt="" onerror="this.style.visibility='hidden'">
      <div class="lt-main"><b>${esc(e.title)}</b><div class="mut">${esc(e.released)}${mins(e.duration)}${e.days_left != null && e.days_left < 7 ? ` · ${Math.max(0, Math.floor(e.days_left))} days left` : ""}</div></div>
      <div class="lt-side icons">${act(e, state(e))}</div></div>`).join("");
  }
  $("#sh-list").addEventListener("click", async e => {
    const b = e.target.closest("[data-req]"); if (!b) return;
    b.disabled = true; $("#sh-msg").innerHTML = "";
    const r = await fetch("/api/requests", { method: "POST", headers: { "Content-Type": "application/json",
      "X-CSRF": document.querySelector("meta[name=csrf]").content }, body: JSON.stringify({ pid: b.dataset.req }) });
    const j = await r.json().catch(() => ({}));
    $("#sh-msg").innerHTML = r.ok ? `<p class="ok">✓ ${esc(j.message || "Requested")}</p>` : `<div class="warn">${esc(j.error || "Couldn't request that")}</div>`;
    load();
  });
  load();
})();
