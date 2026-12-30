// Home page: one Episodes list. Mixes in the library and episodes on BBC Sounds, newest first,
// with tabs (All · Split · Stream · Requested), Favs and Liked filters, a show picker and search.
// Admin on a wide screen also gets checkboxes and a Select all bar (Approve, Decline, Hide, Queue).
(() => {
  const $ = s => document.querySelector(s), { esc, row } = window.EPR, D = window.EP;
  const ADMIN = D.admin, FAV = new Set(D.favs || []);
  const phone = matchMedia("(max-width:600px)");
  const PAGE = 60;
  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.statusText); return j;
  }
  const asLib = x => ({ ...x, kind: "lib", key: "j:" + x.id });
  let lib = D.lib.map(asLib);
  let bbc = [], favEps = [], reqs = [], queue = [], errors = [], fetched = 0;
  let tab = "all", tog = { fav: false, liked: false }, mob = "all", shown = PAGE;
  const picked = new Set();
  try { const t = JSON.parse(localStorage.getItem("epView") || "{}"); tab = t.tab || "all"; mob = t.mob || "all"; tog = { fav: !!t.fav, liked: !!t.liked }; $("#ep-sort").value = t.sort || "new"; } catch (e) {}
  if (!$("#ep-sort").value) $("#ep-sort").value = "new";
  if (!document.querySelector(`#ep-tabs [data-tab="${tab}"]`)) tab = "all";
  const remember = () => { try { localStorage.setItem("epView", JSON.stringify({ tab, mob, ...tog, sort: $("#ep-sort").value })); } catch (e) {} };

  // ---------- one list from the library, BBC's lists, requests and the queue ----------
  function items() {
    const byPid = new Map();
    lib.forEach(x => { if (x.pid) byPid.set(x.pid, x); });
    const reqBy = new Map(reqs.map(r => [r.pid, r]));
    const qBy = new Map(queue.map(q => [q.pid, q]));
    const out = lib.map(x => { const q = x.pid && qBy.get(x.pid); return q && q.state === "downloading" ? { ...x, state: "downloading", progress: q.progress } : x; });
    const add = (e, fromReq) => {
      if (!e.pid || byPid.has(e.pid)) return;
      if (e.days_left != null && e.days_left < 0) return;   // BBC no longer has it: it can't be played or downloaded
      const r = reqBy.get(e.pid), q = qBy.get(e.pid);
      let state = "stream";
      if (q) state = q.state === "failed" ? "failed" : q.state === "downloading" ? "qdownloading" : "queued";
      else if (ADMIN && e.job) state = "queued";   // in the library list already, as a lib row
      else if (r) state = r.status === "pending" ? "pending" : r.status === "approved" ? "approved" : r.status === "declined" ? "declined" : "stream";
      else if (!ADMIN && e.requested) state = e.requested === "pending" ? "pending" : e.requested === "declined" ? "declined" : "approved";
      if (fromReq && state === "stream") return;
      const it = { kind: "bbc", key: "b:" + e.pid, pid: e.pid, show: e.show, title: e.title, image: e.image, rel: e.released || "",
        airs: e.airs || "", days_left: e.days_left, duration: e.duration, synopsis: e.synopsis || "", hidden: !!e.hidden,
        state, req: ADMIN ? r : null, progress: q?.progress, error: q?.error };
      byPid.set(e.pid, it); out.push(it);
    };
    bbc.forEach(e => add(e)); favEps.forEach(e => add(e));
    // open requests for episodes that aren't in BBC's lists (pasted links, or ones that have dropped off)
    reqs.filter(r => r.status === "pending" || r.status === "approved")
      .forEach(r => add({ pid: r.pid, show: r.show, title: r.title, image: r.image, released: r.released, days_left: r.days_left }, true));
    return out;
  }
  const isReq = it => it.kind === "lib" ? !!it.requested : !["stream", "failed"].includes(it.state) || !!it.req;
  const inTab = (it, t) => t === "all" || (t === "split" ? it.state === "split" : t === "stream" ? it.kind === "bbc" && it.state === "stream" : isReq(it));
  function filtered(all) {
    const small = phone.matches;
    const fav = small ? mob === "fav" : tog.fav, liked = small ? mob === "liked" : tog.liked, t = small ? "all" : tab;
    const q = $("#ep-q").value.trim().toLowerCase(), show = $("#ep-show").selectedOptions[0]?.dataset.title || "";
    const base = all.filter(it => (!fav || FAV.has(it.kind === "lib" ? it.bbc_show : it.show))
      && (!liked || it.likes > 0)
      && (!show || (it.kind === "lib" ? it.bbc_show : it.show) === show)
      && (!q || `${it.show} ${it.title} ${it.synopsis || ""} ${it.rel}`.toLowerCase().includes(q)));
    return { base, list: base.filter(it => inTab(it, t)) };
  }
  function sorted(list) {
    const k = $("#ep-sort").value;
    const rel = (a, b) => (b.rel || "").localeCompare(a.rel || "") || (+b.dl || 0) - (+a.dl || 0);
    if (k === "dl") return list.sort((a, b) => (+b.dl || 0) - (+a.dl || 0) || rel(a, b));
    if (k === "exp") return list.sort((a, b) => (a.days_left ?? 1e9) - (b.days_left ?? 1e9) || rel(a, b));
    return list.sort(rel);
  }

  let last = [];
  function render() {
    const all = items(), { base, list } = filtered(all);
    sorted(list); last = list;
    document.querySelectorAll("#ep-tabs [data-tab]").forEach(b => {
      b.classList.toggle("on", b.dataset.tab === tab);
      b.querySelector(".n").textContent = base.filter(it => inTab(it, b.dataset.tab)).length;
    });
    document.querySelectorAll("[data-tog]").forEach(b => { b.classList.toggle("on", tog[b.dataset.tog]); b.setAttribute("aria-pressed", tog[b.dataset.tog]); });
    document.querySelectorAll("#ep-mob [data-m]").forEach(b => b.classList.toggle("on", b.dataset.m === mob));
    const split = all.filter(it => it.state === "split").length, more = all.filter(it => it.kind === "bbc" && it.state === "stream").length;
    $("#ep-meta").textContent = `${split} split` + (D.fetch ? (fetched ? ` · ${more} more to stream or request from BBC Sounds` : " · loading what's on BBC Sounds…") : "")
      + (list.length !== all.length ? ` · showing ${list.length}` : "");
    const pick = ADMIN && !phone.matches;
    const o = { admin: ADMIN, pick, picked, stream: D.fetch, favs: FAV };
    $("#ep-list").innerHTML = list.slice(0, shown).map(it => row(it, o)).join("")
      || `<p class="mut" style="padding:12px">${all.length ? (phone.matches && mob === "fav" && !FAV.size ? 'No favourite shows yet. <a href="/account#favs">Add some</a> 🪩' : "Nothing matches.") : fetched || !D.fetch ? "No episodes yet." : "Loading…"}</p>`;
    $("#ep-more").hidden = list.length <= shown;
    $("#ep-more").textContent = `Show ${Math.min(PAGE, list.length - shown)} more`;
    $("#ep-err").innerHTML = errors.length ? `<div class="warn">${esc(errors.join("; "))}</div>` : "";
    if (pick) bar();
  }

  // ---------- admin: select all and act on them ----------
  const selectable = () => [...document.querySelectorAll("#ep-list [data-sel]")].map(c => c.dataset.sel);
  const selItems = () => last.filter(it => it.kind === "bbc" && picked.has(it.pid));
  function bar() {
    const vis = selectable(), sel = selItems(), all = $("#ep-all");
    all.checked = vis.length > 0 && vis.every(p => picked.has(p)); all.indeterminate = !all.checked && vis.some(p => picked.has(p));
    $("#ep-all-t").textContent = vis.length ? `Select all ${vis.length} shown` : "Select all";
    all.disabled = !vis.length;
    $("#ep-seln").textContent = sel.length ? `${sel.length} selected` : "";
    const ap = sel.filter(it => it.state === "pending" || (it.state === "approved" && it.req?.stuck)).length;
    const dec = sel.filter(it => it.state === "pending").length;
    const q = sel.filter(it => !["queued", "qdownloading", "pending"].includes(it.state)).length;
    const unhide = sel.length && sel.every(it => it.hidden);
    const set = (id, label, n) => { const b = $(id); b.textContent = n ? `${label} ${n}` : label; b.disabled = !n; };
    set("#ep-approve", "Approve", ap); set("#ep-decline", "Decline", dec); set("#ep-queue", "Queue", q);
    set("#ep-hide", unhide ? "Unhide" : "Hide", sel.length);
    $("#ep-hide").title = unhide ? "Let users see and request these again" : "Hide from users' list";
  }
  async function act(fn) {
    $("#ep-err").innerHTML = "";
    try { await fn(); picked.clear(); } catch (err) { errors = [err.message]; }
    await load(false); errors = [];
  }
  if (ADMIN) {
    $("#ep-list").addEventListener("change", e => {
      const c = e.target.closest("[data-sel]"); if (!c) return;
      c.checked ? picked.add(c.dataset.sel) : picked.delete(c.dataset.sel); bar();
    });
    $("#ep-all").onchange = e => { selectable().forEach(p => e.target.checked ? picked.add(p) : picked.delete(p)); render(); };
    $("#ep-approve").onclick = () => act(async () => {
      for (const it of selItems()) if (it.req && (it.state === "pending" || it.req.stuck))
        await post(`/api/requests/${it.req.id}`, { action: it.state === "pending" ? "approve" : "retry" });
    });
    $("#ep-decline").onclick = () => act(async () => {
      for (const it of selItems()) if (it.req && it.state === "pending") await post(`/api/requests/${it.req.id}`, { action: "decline" });
    });
    $("#ep-hide").onclick = () => act(async () => { const sel = selItems(); await post("/api/latest/hide", { pids: sel.map(it => it.pid), hide: !sel.every(it => it.hidden) }); });
    $("#ep-queue").onclick = () => act(async () => {
      const items = selItems().filter(it => !["queued", "qdownloading", "pending"].includes(it.state)).map(it => ({ pid: it.pid, title: `${it.show}: ${it.title}` }));
      await post("/api/queue", { items, process: $("#ep-process").checked });
    });
    $("#ep-refresh")?.addEventListener("click", () => load(true));
  }

  // ---------- one-tap actions on a row ----------
  $("#ep-list").addEventListener("click", async e => {
    const like = e.target.closest("[data-like]");
    if (like) {   // 👀 like: count only, never who
      const on = !like.classList.contains("on");
      const r = await post("/api/like", { pid: like.dataset.like, on }).catch(() => null); if (!r) return;
      const it = lib.find(x => x.pid === like.dataset.like); if (it) { it.liked = on; it.likes = r.likes || 0; }
      render(); return;
    }
    const b = e.target.closest("[data-req],[data-queue],[data-approve]"); if (!b) return;
    b.disabled = true;
    try {
      if (b.dataset.req) await post("/api/requests", { pid: b.dataset.req });
      else if (b.dataset.queue) await post("/api/queue", { items: [{ pid: b.dataset.queue, title: b.dataset.title }], process: $("#ep-process")?.checked ?? true });
      else await post(`/api/requests/${b.dataset.approve}`, { action: "approve" });
    } catch (err) { errors = [err.message]; }
    await load(false); errors = [];
  });
  $("#ep-url-go")?.addEventListener("click", async () => {
    const url = $("#ep-url").value.trim(); if (!url) return;
    try { const r = await post("/api/requests", { url }); $("#ep-url").value = ""; errors = []; $("#ep-err").innerHTML = `<p class="ok">✓ ${esc(r.message || "Requested")}</p>`; }
    catch (err) { $("#ep-err").innerHTML = `<div class="warn">${esc(err.message)}</div>`; return; }
    await load(false);
  });

  // ---------- filters ----------
  document.querySelectorAll("#ep-tabs [data-tab]").forEach(b => b.onclick = () => { tab = b.dataset.tab; shown = PAGE; remember(); render(); });
  document.querySelectorAll("[data-tog]").forEach(b => b.onclick = () => { tog[b.dataset.tog] = !tog[b.dataset.tog]; shown = PAGE; remember(); render(); });
  document.querySelectorAll("#ep-mob [data-m]").forEach(b => b.onclick = () => { mob = b.dataset.m; shown = PAGE; remember(); render(); });
  $("#ep-q").oninput = () => { shown = PAGE; render(); };
  $("#ep-sort").onchange = () => { remember(); render(); };
  $("#ep-more").onclick = () => { shown += PAGE; render(); };
  phone.addEventListener("change", render);
  const shows = [...new Set([...(D.picker || []).filter(p => p.title).map(p => p.title), ...lib.map(x => x.bbc_show).filter(Boolean)])].sort((a, b) => a.localeCompare(b));
  const brandOf = t => (D.picker || []).find(p => p.title === t)?.brand || "";
  $("#ep-show").insertAdjacentHTML("beforeend", shows.map(t => `<option value="${esc(brandOf(t))}" data-title="${esc(t)}">${FAV.has(t) ? "★ " : ""}${esc(t)}</option>`).join(""));
  $("#ep-show").onchange = () => { shown = PAGE; load(false); };

  // ---------- loading ----------
  let seq = 0, first = true;
  async function load(refresh) {
    const n = ++seq, brand = $("#ep-show").value;
    const get = url => fetch(url).then(r => r.json());
    const tasks = [get("/api/requests").catch(() => []), first ? null : get("/api/episodes/library").catch(() => null)];
    first = false;
    if (D.fetch) {
      tasks.push(get((brand ? `/api/show/${encodeURIComponent(brand)}` : "/api/latest") + (refresh ? "?refresh=1" : "")).catch(() => ({ episodes: [], errors: ["Couldn't load the list from BBC Sounds. Is the VPN connected?"] })));
      // your favourite shows' own episode lists, so Favs finds more than the latest few
      const brands = (D.picker || []).filter(p => FAV.has(p.title) && p.brand !== brand).map(p => p.brand);
      tasks.push(Promise.all(brands.map(b => get(`/api/show/${b}`).then(d => d.episodes || []).catch(() => []))).then(x => x.flat()));
    }
    if (refresh) $("#ep-meta").textContent = "Fetching from BBC…";
    const [r, l, d, f] = await Promise.all(tasks);
    if (n !== seq) return;
    if (Array.isArray(l)) lib = l.map(asLib);
    reqs = Array.isArray(r) ? r : [];
    if (d) { bbc = d.episodes || []; errors = [...errors, ...(d.errors || []).map(x => `Couldn't read part of the list: ${x}`)]; fetched = d.fetched || Date.now() / 1000; }
    favEps = f || [];
    render();
  }
  window.EPreload = () => load(false);
  window.EPqueue = q => {   // the queue panel's poll: keep downloading rows' progress current
    const sig = l => JSON.stringify(l.map(x => [x.pid, x.state, Math.round((x.progress || 0) * 20)]));
    const was = new Set(queue.map(x => x.pid)), before = sig(queue);
    queue = q || [];
    if (queue.length < was.size || queue.some(x => !was.has(x.pid))) load(false);   // something finished or started: refresh the library rows
    else if (sig(queue) !== before) render();
  };
  window.EPdropped = () => load(false);
  render();
  load(false);
})();
