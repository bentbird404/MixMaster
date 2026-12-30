// Show page: the show's other episodes on BBC Sounds (those already here are listed above).
// Everyone can stream them or request them; admin can also tick them to hide or queue.
(() => {
  const $ = s => document.querySelector(s), { esc, row } = window.EPR, ADMIN = SHOW.admin;
  const picked = new Set();
  let eps = [], reqs = [], queue = [];
  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.statusText); return j;
  }
  function items() {
    const rq = new Map(reqs.map(r => [r.pid, r])), qq = new Map(queue.map(q => [q.pid, q]));
    return eps.filter(e => !(e.days_left != null && e.days_left < 0)).map(e => {
      const r = rq.get(e.pid), q = qq.get(e.pid);
      let state = "stream";
      if (e.job && (typeof e.job === "string" || e.job.process === "done")) state = "have";
      else if (q) state = q.state === "failed" ? "failed" : q.state === "downloading" ? "qdownloading" : "queued";
      else if (e.job) state = "queued";
      else if (r) state = { pending: "pending", approved: "approved", declined: "declined" }[r.status] || "stream";
      else if (e.requested) state = e.requested === "pending" ? "pending" : e.requested === "declined" ? "declined" : "approved";
      return { kind: "bbc", key: "b:" + e.pid, pid: e.pid, show: e.show, title: e.title, image: e.image, rel: e.released, airs: e.airs,
        days_left: e.days_left, duration: e.duration, hidden: !!e.hidden, state, req: ADMIN ? r : null, progress: q?.progress, error: q?.error };
    }).filter(it => it.state !== "have");
  }
  let shown = [];
  function render() {
    shown = items();
    $("#sh-list").innerHTML = shown.map(it => row(it, { admin: ADMIN, pick: ADMIN, picked, stream: true, noShow: true })).join("")
      || `<p class="mut" style="padding:12px">Every episode on BBC Sounds is here already.</p>`;
    if (ADMIN) bar();
  }
  const sel = () => shown.filter(it => picked.has(it.pid));
  const boxes = () => [...document.querySelectorAll("#sh-list [data-sel]")].map(c => c.dataset.sel);
  function bar() {
    const vis = boxes(), s = sel(), all = $("#sh-all");
    all.checked = vis.length > 0 && vis.every(p => picked.has(p)); all.indeterminate = !all.checked && vis.some(p => picked.has(p));
    all.disabled = !vis.length; $("#sh-all-t").textContent = vis.length ? `Select all ${vis.length}` : "Select all";
    $("#sh-seln").textContent = s.length ? `${s.length} selected` : "";
    const q = s.filter(it => !["queued", "qdownloading"].includes(it.state)).length, unhide = s.length && s.every(it => it.hidden);
    $("#sh-queue").textContent = q ? `Queue ${q}` : "Queue"; $("#sh-queue").disabled = !q;
    $("#sh-hide").textContent = (unhide ? "Unhide" : "Hide") + (s.length ? ` ${s.length}` : ""); $("#sh-hide").disabled = !s.length;
  }
  async function load() {
    let d;
    try { d = await (await fetch(`/api/show/${encodeURIComponent(SHOW.brand)}`)).json(); }
    catch (err) { $("#sh-meta").textContent = "Couldn't load the show's episodes"; return; }
    try { reqs = await (await fetch("/api/requests")).json(); } catch (err) { reqs = []; }
    if (ADMIN) try { queue = await (await fetch("/api/queue")).json(); } catch (err) { queue = []; }
    eps = d.episodes || [];
    const n = items().length;
    $("#sh-meta").textContent = (d.errors || []).join(" ") || (n ? `${n} more episode${n === 1 ? "" : "s"} to stream or ${ADMIN ? "queue" : "request"}` : "Every episode on BBC Sounds is here already.");
    render();
  }
  const msg = (ok, text) => $("#sh-msg").innerHTML = ok ? `<p class="ok">✓ ${esc(text)}</p>` : `<div class="warn">${esc(text)}</div>`;
  $("#sh-list").addEventListener("click", async e => {
    const b = e.target.closest("[data-req],[data-queue],[data-approve]"); if (!b) return;
    b.disabled = true; $("#sh-msg").innerHTML = "";
    try {
      if (b.dataset.req) msg(true, (await post("/api/requests", { pid: b.dataset.req })).message || "Requested");
      else if (b.dataset.queue) { await post("/api/queue", { items: [{ pid: b.dataset.queue, title: b.dataset.title }], process: $("#sh-process")?.checked ?? true }); msg(true, "Queued"); }
      else { await post(`/api/requests/${b.dataset.approve}`, { action: "approve" }); msg(true, "Approved"); }
    } catch (err) { msg(false, err.message); }
    load();
  });
  if (ADMIN) {
    $("#sh-list").addEventListener("change", e => { const c = e.target.closest("[data-sel]"); if (!c) return; c.checked ? picked.add(c.dataset.sel) : picked.delete(c.dataset.sel); bar(); });
    $("#sh-all").onchange = e => { boxes().forEach(p => e.target.checked ? picked.add(p) : picked.delete(p)); render(); };
    const act = async fn => { try { await fn(); picked.clear(); $("#sh-msg").innerHTML = ""; } catch (err) { msg(false, err.message); } load(); };
    $("#sh-hide").onclick = () => act(() => { const s = sel(); return post("/api/latest/hide", { pids: s.map(it => it.pid), hide: !s.every(it => it.hidden) }); });
    $("#sh-queue").onclick = () => act(() => post("/api/queue", { items: sel().filter(it => !["queued", "qdownloading"].includes(it.state)).map(it => ({ pid: it.pid, title: `${it.show}: ${it.title}` })), process: $("#sh-process").checked }));
  }
  load();
})();
