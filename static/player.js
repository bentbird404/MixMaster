// Mixmaster's one audio player, and the mini player bar under the header.
// The <audio> lives outside <main>, so it keeps playing while you move around the site: once a mix is
// loaded, same-site links swap the page content in place (fetch + history) instead of reloading the page.
// It also carries what phones need to keep going in the background: lock-screen info and controls
// (Media Session), a reconnect when the stream drops, and resume-where-you-left-off.
(() => {
  const host = document.getElementById("mm-host"), mini = document.getElementById("mini");
  const audio = document.createElement("audio"); audio.preload = "metadata"; host.appendChild(audio);
  const NOW_KEY = "mixmaster:now", posKey = id => `mixmaster:pos:${id}`;
  const ms = "mediaSession" in navigator ? navigator.mediaSession : null;
  const addL = EventTarget.prototype.addEventListener;
  const on = (t, ty, f, o) => addL.call(t, ty, f, o);   // the player's own listeners, never cleared
  const later = setTimeout.bind(window);
  let cur = null;     // the loaded mix: { id, name, tracks, duration }, plus { live, pid, art } for a BBC stream
  let off = 0;
  let loading = false;   // asked to play, nothing heard yet (a BBC stream can take a few seconds to start)        // a BBC stream restarts at each seek, so its clock starts at 0 there: this is where it started
  let hideId = null;  // the listen page of this mix is showing, so the bar is hidden
  let loadSeq = 0, wantPlay = false, recovering = false, retries = 0, lastGood = 0, waitTimer = null, savedAt = 0, msTrack = null;

  // Ids starting "bbc:" are episodes that aren't downloaded: the server streams them live from BBC (see stream.py).
  const LIVE = "bbc:";
  const now = () => audio.currentTime + (cur?.live ? off : 0);
  const dur = () => (!cur?.live && isFinite(audio.duration) && audio.duration) || cur?.duration || 0;
  const artOf = m => m.live ? m.art || "" : `/job/${encodeURIComponent(m.id)}/art.jpg`;
  const indexAt = t => { let c = -1; (cur?.tracks || []).forEach((x, i) => { if (x.start <= t) c = i; }); return c; };
  const fire = n => window.dispatchEvent(new Event(n));
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const savePos = () => { if (cur && now()) localStorage.setItem(posKey(cur.id), String(Math.floor(now()))); };

  async function info(id) {
    if (id.startsWith(LIVE)) {
      const r = await fetch(`/api/stream/${encodeURIComponent(id.slice(LIVE.length))}`, { headers: { Accept: "application/json" } });
      const j = r.ok ? await r.json().catch(() => null) : null;
      if (!j || !j.tracks) throw new Error("not available");
      return { id, live: true, pid: j.pid, art: j.art, name: j.name || j.show || "Mix", tracks: j.tracks, duration: j.duration || 0 };
    }
    const r = await fetch(`/api/job/${encodeURIComponent(id)}`, { headers: { Accept: "application/json" } });
    const j = r.ok ? await r.json().catch(() => null) : null;
    if (!j || !j.tracks) throw new Error("not available");
    return { id, name: j.mix?.artist || "Mix", tracks: j.tracks, duration: j.duration || 0 };
  }
  function setSrc(at) {   // #t= starts there without playing the first second of the mix (iOS loads nothing before play)
    if (cur.live) {   // nothing is fetched from BBC until play is pressed
      off = Math.max(0, Math.floor(at || 0)); audio.preload = "none";
      audio.src = `/stream/${encodeURIComponent(cur.pid)}/audio?t=${off}` + (recovering ? `&r=${Date.now()}` : "");
      return;
    }
    audio.preload = "metadata";
    audio.src = `/job/${encodeURIComponent(cur.id)}/audio` + (recovering ? `?r=${Date.now()}` : "") + (at > 0 ? `#t=${Math.floor(at)}` : "");
  }
  // Make `id` the loaded mix (nothing happens if it already is, except a seek to `at`).
  // Without `at` it starts where this browser left off. Pass `meta` ({ name, tracks, duration }) to switch
  // straight away, so a play() right after still counts as the tap that asked for it (iOS needs that).
  async function load(id, at, meta) {
    const n = ++loadSeq;
    if (cur?.id === id) { if (at != null) seek(at); return; }
    meta = meta ? { id, ...meta } : await info(id);
    if (meta.live && !meta.pid) meta.pid = id.slice(LIVE.length);
    if (n !== loadSeq) return;   // a later load won
    savePos(); audio.pause();
    if (at == null) { const s = +localStorage.getItem(posKey(id)); at = s > 5 && (!meta.duration || s < meta.duration - 30) ? s : 0; }
    cur = meta; msTrack = null; retries = 0; lastGood = at; wantPlay = false;
    setSrc(at);
    localStorage.setItem(NOW_KEY, id);
    render(true); fire("mm-load");
  }
  function seek(t) {
    t = Math.max(0, Math.min(dur() || t, t)); lastGood = t;
    if (cur?.live) { const go = !audio.paused || wantPlay; setSrc(t); if (go) play(); render(true); return; }
    if (audio.readyState) audio.currentTime = t; else if (cur) setSrc(t);
  }
  const play = () => audio.play().catch(() => {});
  const toggle = () => audio.paused ? play() : audio.pause();
  function prev() { const i = indexAt(now()); if (!cur || i < 0) return seek(0);
    seek(cur.tracks[i > 0 && now() - cur.tracks[i].start < 3 ? i - 1 : i].start); }
  function next() { const i = indexAt(now()); if (cur?.tracks[i + 1]) seek(cur.tracks[i + 1].start); }
  function stop() {
    savePos(); audio.pause(); audio.removeAttribute("src"); audio.load();
    cur = null; localStorage.removeItem(NOW_KEY); if (ms) ms.metadata = null; render(true); fire("mm-load");
  }

  // ---------- mini player ----------
  const ICON = {   // drawn, not emoji, so they look the same on every phone
    play: '<svg viewBox="0 0 24 24" width="16" height="16"><path fill="currentColor" d="M8 5v14l11-7z"/></svg>',
    pause: '<svg viewBox="0 0 24 24" width="16" height="16"><path fill="currentColor" d="M6 5h4v14H6zM14 5h4v14h-4z"/></svg>',
    prev: '<svg viewBox="0 0 24 24" width="16" height="16"><path fill="currentColor" d="M6 5h2v14H6zM20 5v14L9 12z"/></svg>',
    next: '<svg viewBox="0 0 24 24" width="16" height="16"><path fill="currentColor" d="M16 5h2v14h-2zM4 5v14l11-7z"/></svg>',
    load: '<svg class="mm-spin" viewBox="0 0 24 24" width="16" height="16"><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-dasharray="40 60"/></svg>',
    x: '<svg viewBox="0 0 24 24" width="16" height="16"><path stroke="currentColor" stroke-width="2.2" stroke-linecap="round" d="M6 6l12 12M18 6L6 18"/></svg>' };
  mini.innerHTML = `<img alt=""><a class="mini-txt"><b></b><span></span></a>
    <button class="mini-b" data-mm="prev" title="Previous track">${ICON.prev}</button><button class="mini-b mini-play" data-mm="toggle" title="Play">${ICON.play}</button>
    <button class="mini-b" data-mm="next" title="Next track">${ICON.next}</button><button class="mini-b mini-x" data-mm="stop" title="Stop and close">${ICON.x}</button>
    <div class="mini-bar"><div></div></div>`;
  on(mini, "click", e => { const b = e.target.closest("[data-mm]"); if (b) ({ prev, toggle, next, stop })[b.dataset.mm](); });
  let shownId = null, shownTrack = -2, shownLoading = false;
  function render(force) {
    const show = !!cur && hideId !== cur.id;
    if (mini.hidden === show) { mini.hidden = !show; measure(); fire("resize"); }
    if (!cur) return;
    const pb = mini.querySelector(".mini-play"), want = loading ? "load" : audio.paused ? "play" : "pause";
    if (pb.dataset.icon !== want) { pb.dataset.icon = want; pb.innerHTML = ICON[want]; pb.title = loading ? "Loading… (tap to stop)" : audio.paused ? "Play" : "Pause"; }
    mini.querySelector(".mini-bar>div").style.width = (dur() ? Math.min(100, now() / dur() * 100) : 0) + "%";
    const i = indexAt(now());
    if (!force && shownId === cur.id && shownTrack === i && shownLoading === loading) return;
    shownId = cur.id; shownTrack = i; shownLoading = loading; const tr = cur.tracks[i];
    const img = mini.querySelector("img");
    img.onload = () => img.style.visibility = ""; img.onerror = () => img.style.visibility = "hidden";
    img.src = artOf(cur);
    mini.querySelector(".mini-txt").href = cur.live ? "/#episodes" : `/job/${encodeURIComponent(cur.id)}/listen`;
    mini.querySelector(".mini-txt b").textContent = tr ? `${tr.artist || "Unknown artist"} – ${tr.title || "Untitled"}` : cur.name;
    mini.querySelector(".mini-txt span").textContent = loading && cur.live ? "Connecting to BBC Sounds…" : loading ? "Loading…"
      : (tr ? `${cur.name} · track ${i + 1} of ${cur.tracks.length}` : "Mix") + (cur.live ? " · streaming from BBC" : "");
    sessionTrack(i);
  }
  function measure() {   // pages keep sticky things just under the header (and this bar)
    const h = document.querySelector(".top")?.offsetHeight || 57;
    document.documentElement.style.setProperty("--hdr", h + "px");
  }

  // ---------- lock screen / notification ----------
  function sessionTrack(i) {
    if (!ms || !cur || typeof MediaMetadata === "undefined" || (msTrack && msTrack[0] === cur.id && msTrack[1] === i)) return;
    msTrack = [cur.id, i]; const tr = cur.tracks[i];
    ms.metadata = new MediaMetadata({ title: tr ? tr.title || "Untitled" : cur.name, artist: tr ? tr.artist || "" : "",
      album: cur.name, artwork: [{ src: new URL(artOf(cur), location.href).href, sizes: "1200x1200", type: "image/jpeg" }] });
  }
  function sessionPos() {
    if (!ms?.setPositionState || !dur()) return;
    try { ms.setPositionState({ duration: dur(), playbackRate: audio.playbackRate || 1, position: Math.min(now(), dur()) }); } catch {}
  }
  if (ms) {
    const act = (a, f) => { try { ms.setActionHandler(a, f); } catch {} };
    act("play", play); act("pause", () => audio.pause());
    act("previoustrack", prev); act("nexttrack", next);
    act("seekbackward", d => seek(now() - (d?.seekOffset || 10)));
    act("seekforward", d => seek(now() + (d?.seekOffset || 10)));
    act("seekto", d => { if (d?.seekTime != null) seek(d.seekTime); });
    ["play", "pause", "seeked", "ratechange", "durationchange"].forEach(e => on(audio, e, sessionPos));
    on(audio, "play", () => ms.playbackState = "playing");
    on(audio, "pause", () => { if (!recovering) ms.playbackState = "paused"; });
  }

  // ---------- reconnect: the stream errors, or buffers for 15s while it should play: reopen it at the same spot ----------
  function recover() {
    if (recovering || !wantPlay || !cur || retries >= 6) return;
    recovering = true; retries++; clearTimeout(waitTimer);
    const at = lastGood;
    later(() => {
      on(audio, "loadedmetadata", () => { play().finally(() => { recovering = false; }); }, { once: true });
      setSrc(at); audio.load();
    }, Math.min(10000, 1000 * 2 ** (retries - 1)));
  }
  on(audio, "play", () => { wantPlay = true; render(); document.querySelectorAll("audio").forEach(a => a !== audio && a.pause()); });
  let idle = null;   // a paused BBC stream lets go of its connection after a while (the server only streams a few at once)
  on(audio, "pause", () => { if (!recovering) wantPlay = false; savePos(); render();
    clearTimeout(idle); if (cur?.live && !recovering) idle = later(() => { if (audio.paused && cur?.live) setSrc(now()); }, 30000); });
  on(audio, "play", () => clearTimeout(idle));
  on(audio, "ended", () => { wantPlay = false; if (cur) localStorage.removeItem(posKey(cur.id)); render(); });
  on(audio, "error", recover);
  on(audio, "waiting", () => { clearTimeout(waitTimer); waitTimer = later(() => { if (audio.readyState < 3) recover(); }, 15000); });
  on(audio, "playing", () => clearTimeout(waitTimer));
  on(audio, "playing", () => {   // once per loaded mix, for the admin's log of who played what
    if (!cur || cur.told) return;
    cur.told = true;
    fetch("/api/played", { method: "POST", headers: { "Content-Type": "application/json",
      "X-CSRF": document.querySelector("meta[name=csrf]").content }, body: JSON.stringify({ id: cur.id }) }).catch(() => {});
  });
  const setLoading = v => { if (loading === v) return; loading = v; render(true); fire("mm-state"); };
  on(audio, "play", () => setLoading(audio.readyState < 3 || !!cur?.live && !audio.currentTime));
  on(audio, "waiting", () => { if (!audio.paused) setLoading(true); });
  on(audio, "playing", () => setLoading(false));
  on(audio, "timeupdate", () => { if (loading && !audio.paused && audio.readyState >= 3) setLoading(false); });
  on(audio, "pause", () => { if (!recovering) setLoading(false); });
  on(audio, "emptied", () => { if (audio.paused && !recovering) setLoading(false); });
  on(audio, "timeupdate", () => {
    render();
    if (recovering || !audio.currentTime) return;
    if (now() > lastGood + 20) retries = 0;   // playing again for a while: the next drop gets a full set of retries
    lastGood = now();
    if (Date.now() - savedAt > 5000) { savedAt = Date.now(); savePos(); }
  });
  on(window, "pagehide", savePos);
  // another player on a page (the Advanced mode editor) starting: this one steps aside
  on(document, "play", e => { if (e.target !== audio && e.target instanceof HTMLMediaElement) audio.pause(); }, true);

  // ---------- moving between pages without stopping ----------
  // Page scripts run inside a function (so their top-level names don't clash from page to page). What they
  // hook onto window, document or the player, and their timers, are undone when the next page comes in.
  const proto = EventTarget.prototype;
  let pageHooks = [], pageTimers = new Set();
  proto.addEventListener = function (type, fn, opts) {
    if (this === window || this === document || this === audio) pageHooks.push([this, type, fn, opts]);
    return addL.call(this, type, fn, opts);
  };
  for (const n of ["setTimeout", "setInterval"]) {
    const orig = window[n].bind(window);
    window[n] = (...a) => { const id = orig(...a); pageTimers.add(id); return id; };
  }
  function leavePage() {
    pageHooks.forEach(([t, type, fn, opts]) => t.removeEventListener(type, fn, opts));
    pageTimers.forEach(id => clearInterval(id));
    pageHooks = []; pageTimers = new Set(); hideId = null;
  }
  const scriptCache = new Map();
  async function runScripts(list) {
    let code = "";
    for (const s of list) {
      if (s.src) {
        if (!scriptCache.has(s.src)) scriptCache.set(s.src, await fetch(s.src).then(r => r.text()));
        code += scriptCache.get(s.src);
      } else code += s.textContent;
      code += "\n;\n";
    }
    try { new Function(code)(); } catch (e) { console.error(e); }
  }
  let swapped = false, busy = 0, shownPath = location.pathname + location.search;
  async function go(url, push, y) {
    const n = ++busy, ac = new AbortController();
    let r; try { r = await fetch(url, { signal: ac.signal, headers: { Accept: "text/html" } }); } catch { location.href = url; return; }
    if (!(r.headers.get("content-type") || "").includes("text/html")) { ac.abort(); location.href = url; return; }
    const doc = new DOMParser().parseFromString(await r.text(), "text/html");
    if (n !== busy) return;   // another link was clicked meanwhile
    const main = doc.querySelector("main"), css = s => s.querySelector("link[rel=stylesheet]")?.getAttribute("href");
    if (!main || css(doc) !== css(document)) { location.href = url; return; }   // not one of ours, or the site was updated
    const to = new URL(r.url); to.hash = new URL(url, location.href).hash;
    if (push) { history.replaceState({ ...(history.state || {}), mm: 1, y: scrollY }, ""); history.pushState({ mm: 1 }, "", to.href); }
    swapped = true; shownPath = to.pathname + to.search;
    leavePage();
    document.title = doc.title;
    const hdr = doc.querySelector("header"); if (hdr) document.querySelector("header").replaceWith(document.adoptNode(hdr));
    const tok = doc.querySelector("meta[name=csrf]")?.content; if (tok) document.querySelector("meta[name=csrf]").content = tok;
    const scripts = [...main.querySelectorAll("script")].map(s => ({ src: s.src ? new URL(s.getAttribute("src"), to).href : "", textContent: s.textContent }));
    main.querySelectorAll("script").forEach(s => s.remove());
    document.querySelector("main").replaceWith(document.adoptNode(main));
    render(true);
    await runScripts(scripts);
    measure(); fire("resize");
    const target = to.hash && document.getElementById(decodeURIComponent(to.hash.slice(1)));
    if (y != null) scrollTo(0, y); else if (target) target.scrollIntoView(); else scrollTo(0, 0);
  }
  on(window, "click", e => {   // on window, so page handlers that cancel a click have already run
    if (!cur || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const a = e.target.closest?.("a[href]"); if (!a || (a.target && a.target !== "_self") || a.hasAttribute("download")) return;
    const u = new URL(a.href, location.href);
    if (u.origin !== location.origin || /^\/static\/|\/(audio|zip|cue|art\.jpg)$/.test(u.pathname)) return;
    if (u.pathname + u.search === location.pathname + location.search && u.hash) return;   // a jump within this page
    e.preventDefault(); go(u.href, true);
  });
  on(window, "popstate", e => {
    if (!swapped || location.pathname + location.search === shownPath) return;
    go(location.href, false, e.state?.y);
  });
  history.replaceState({ ...(history.state || {}), mm: 1 }, "");

  window.MM = { audio, ICON, load, play, toggle, seek, prev, next, stop, indexAt, dur, now, LIVE,
    get job() { return cur?.id || null; }, get loading() { return loading; }, get mix() { return cur; },
    setTracks(id, tracks) { if (cur?.id === id) { cur.tracks = tracks; render(true); } },
    hideFor(id) { hideId = id; render(true); } };

  // after a reload (or a form that had to load a whole page), the last mix waits, paused, where it was
  const last = localStorage.getItem(NOW_KEY);
  if (last) load(last).catch(() => localStorage.removeItem(NOW_KEY));
  addL.call(window, "resize", measure); measure();
})();
