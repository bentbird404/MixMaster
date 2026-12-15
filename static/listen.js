// Listen page: play the whole mix, follow the current track, edit tracks in place (admin).
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = sec => { sec = Math.max(0, Math.floor(sec)); const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s = sec % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s).padStart(2, "0"); };
const fmtM = sec => { sec = Math.max(0, Math.round(sec)); return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`; };
function parseTime(v) { v = String(v).trim(); if (/^\d+$/.test(v)) return +v;
  const p = v.split(":"); if (p.length < 2 || p.length > 3 || p.some(x => !/^\d+$/.test(x))) return null; return p.reduce((a, x) => a * 60 + +x, 0); }
async function api(path, body) {
  const r = await fetch(`/api/job/${JOB_ID}${path}`, body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.statusText); return j;
}

const audio = $("#audio");
let job = null, tracks = [], editing = -1, draft = null, warned = false, cur = -1;
const dur = () => (isFinite(audio.duration) && audio.duration) || job.duration || 0;
const ends = i => i + 1 < tracks.length ? tracks[i + 1].start : dur();

function currentIndex(t) { let c = -1; tracks.forEach((x, i) => { if (x.start <= t) c = i; }); return c; }

function renderNow() {
  const t = audio.currentTime, i = currentIndex(t);
  sessionTrack(i);
  if (i < 0) { $("#np-no").textContent = audio.paused && !t ? "Press play" : "Before the first track"; $("#np-artist").innerHTML = "&nbsp;"; $("#np-title").innerHTML = "&nbsp;"; return; }
  const tr = tracks[i], len = Math.max(0, ends(i) - tr.start), into = t - tr.start;
  $("#np-no").textContent = `Track ${i + 1} of ${tracks.length}`;
  $("#np-artist").textContent = tr.artist || "Unknown artist";
  $("#np-title").textContent = tr.title || "Untitled";
  $("#np-pos").textContent = fmt(into);
  $("#np-len").textContent = fmt(len);
  $("#np-bar").style.width = (len ? Math.min(100, into / len * 100) : 0) + "%";
  if (i !== cur) {
    cur = i;
    document.querySelectorAll("#table tr[data-i]").forEach(r => r.classList.toggle("cur", +r.dataset.i === i));
    if (editing < 0 && !document.hidden) document.querySelector(`#table tr[data-i="${i}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    document.title = `▶ ${tr.artist} – ${tr.title} · Mixmaster`;
  }
}

function problems(list) {
  const out = [], d = dur();
  list.forEach((t, i) => {
    if (d && t.start > d) out.push(`Track ${i + 1} starts after the end of the mix (${fmt(d)})`);
    if (i > 0 && t.start < list[i - 1].start) out.push(`Track ${i + 1} starts before track ${i}`);
  });
  return out;
}

function renderTable() {
  $("#count").textContent = `· ${tracks.length}`;
  const head = `<tr><th class="num">#</th><th>Artist</th><th>Title</th><th class="num">Start</th><th class="num">Time</th>${CAN_LIKE ? "<th></th>" : ""}${IS_ADMIN ? "<th></th>" : ""}</tr>`;
  const rows = tracks.map((t, i) => {
    if (i === editing) return `<tr data-i="${i}" class="editing">
      <td class="num">${i + 1}</td>
      <td><input type="text" id="e-artist" value="${esc(draft.artist)}"></td>
      <td><input type="text" id="e-title" value="${esc(draft.title)}"></td>
      <td class="num" style="white-space:nowrap"><button class="icon" data-n="-1" title="1 second earlier">−1</button>
        <input type="text" class="time" id="e-start" value="${fmtM(draft.start)}"><button class="icon" data-n="1" title="1 second later">+1</button></td>
      <td class="num"><button class="icon" id="e-now" title="Set start to the player position">⏱</button></td>
      <td style="white-space:nowrap"><button class="icon primary" id="e-save">Save</button><button class="icon" id="e-cancel">Cancel</button>
        <button class="icon danger" id="e-del" title="Remove this track">✕</button></td></tr>`;
    return `<tr data-i="${i}" class="${i === cur ? "cur" : ""}"><td class="num">${i + 1}</td><td>${esc(t.artist)}</td><td>${esc(t.title)}</td>
      <td class="num mut">${fmtM(t.start)}</td><td class="num">${fmtM(Math.max(0, ends(i) - t.start))}</td>
      ${CAN_LIKE ? (k => `<td><button class="tlike${LIKED_TRACKS.has(k) ? " on" : ""}" data-tlike="${i}" title="${LIKED_TRACKS.has(k) ? "Remove from" : "Save to"} your liked tracks">👀</button></td>`)(`${PID_KEY}:${Math.floor(t.start)}`) : ""}
      ${IS_ADMIN ? `<td><button class="icon" data-edit="${i}" title="Edit this track">✎</button></td>` : ""}</tr>`;
  }).join("");
  $("#table").innerHTML = head + rows;
  document.querySelectorAll("#table tr[data-i]:not(.editing)").forEach(r => r.onclick = ev => {
    if (ev.target.closest("button")) return;
    audio.currentTime = tracks[+r.dataset.i].start; audio.play();
  });
  document.querySelectorAll("[data-edit]").forEach(b => b.onclick = () => startEdit(+b.dataset.edit));
  document.querySelectorAll("[data-tlike]").forEach(b => b.onclick = async () => {
    const i = +b.dataset.tlike, on = !b.classList.contains("on");
    const r = await fetch("/api/tracklike", { method: "POST", headers: { "Content-Type": "application/json",
      "X-CSRF": document.querySelector("meta[name=csrf]").content }, body: JSON.stringify({ job: JOB_ID, i, on }) }).then(r => r.json());
    if (r.error) return;
    on ? LIKED_TRACKS.add(r.key) : LIKED_TRACKS.delete(r.key); renderTable();
  });
  if (editing >= 0) wireEdit();
}

function startEdit(i) { editing = i; draft = { ...tracks[i] }; warned = false; $("#warn").innerHTML = ""; renderTable(); $("#e-artist")?.focus(); }
function wireEdit() {
  const sync = () => { draft.artist = $("#e-artist").value; draft.title = $("#e-title").value; };
  $("#e-start").oninput = () => { const v = parseTime($("#e-start").value); if (v !== null) draft.start = v; warned = false; };
  document.querySelectorAll("[data-n]").forEach(b => b.onclick = () => { sync(); draft.start = Math.max(0, draft.start + +b.dataset.n); $("#e-start").value = fmtM(draft.start); audio.currentTime = draft.start; warned = false; });
  $("#e-now").onclick = () => { sync(); draft.start = Math.floor(audio.currentTime); $("#e-start").value = fmtM(draft.start); warned = false; };
  $("#e-cancel").onclick = () => { if (draft._new) tracks.splice(editing, 1); editing = -1; $("#warn").innerHTML = ""; renderTable(); };
  $("#e-del").onclick = async () => { if (!confirm("Remove this track?")) return; const list = tracks.filter((_, k) => k !== editing); await save(list, true); };
  $("#e-save").onclick = async () => {
    sync();
    if (parseTime($("#e-start").value) === null) { $("#warn").innerHTML = `<div class="warn">Start time isn't valid (use m:ss).</div>`; return; }
    const list = tracks.map((t, k) => k === editing ? { artist: draft.artist, title: draft.title, start: draft.start } : t);
    await save(list, false);
  };
}
async function save(list, force) {
  const probs = problems(list);
  if (probs.length && !warned && !force) { warned = true;
    $("#warn").innerHTML = `<div class="warn"><b>Check these:</b><br>${probs.map(esc).join("<br>")}<br>Press Save again to save anyway.</div>`; return; }
  try {
    job = await api("/tracks", { tracks: list.map(({ artist, title, start }) => ({ artist, title, start })) });
    tracks = job.tracks; editing = -1; warned = false; cur = -1; $("#warn").innerHTML = "";
    renderTable(); renderNow();   // the player keeps going; the "now playing" view follows the new times
  } catch (e) { $("#warn").innerHTML = `<div class="warn">${esc(e.message)}</div>`; }
}

// ---------- phones: lock screen controls, background play, recovery ----------
// The mix is one long file in a plain <audio>, so iOS/Android keep playing it with the screen locked
// or another app open. These make that hold up: lock-screen track info and ⏮ ⏭, a reconnect when the
// stream drops (Wi-Fi to mobile data, a proxy closing an idle connection), and resume-where-you-left-off
// if the phone throws the page away.
const SRC = audio.getAttribute("src"), ms = "mediaSession" in navigator ? navigator.mediaSession : null;
const ART = new URL(`/job/${JOB_ID}/art.jpg`, location.href).href, MIX_NAME = $("h1")?.textContent || "Mixmaster";
const POS_KEY = `mixmaster:pos:${JOB_ID}`;
let msTrack = null, wantPlay = false, recovering = false, retries = 0, lastGood = 0, waitTimer = null, savedAt = 0;

function prevTrack() { const i = currentIndex(audio.currentTime);
  const tgt = i > 0 && audio.currentTime - tracks[i].start < 3 ? i - 1 : Math.max(0, i); if (tracks[tgt]) audio.currentTime = tracks[tgt].start; }
function nextTrack() { const i = currentIndex(audio.currentTime); if (tracks[i + 1]) audio.currentTime = tracks[i + 1].start; }
const seekTo = t => { t = Math.max(0, Math.min(dur() || t, t)); audio.fastSeek && !audio.paused ? audio.fastSeek(t) : (audio.currentTime = t); };

function sessionTrack(i) {   // lock screen / notification: the current track, the mix as the album
  if (!ms || i === msTrack || typeof MediaMetadata === "undefined") return;
  msTrack = i; const tr = tracks[i];
  ms.metadata = new MediaMetadata({ title: tr ? tr.title || "Untitled" : MIX_NAME, artist: tr ? tr.artist || "" : "",
    album: MIX_NAME, artwork: [{ src: ART, sizes: "1200x1200", type: "image/jpeg" }] });
}
function sessionPos() {
  if (!ms?.setPositionState || !dur()) return;
  try { ms.setPositionState({ duration: dur(), playbackRate: audio.playbackRate || 1, position: Math.min(audio.currentTime, dur()) }); } catch {}
}
if (ms) {
  const on = (a, f) => { try { ms.setActionHandler(a, f); } catch {} };
  on("play", () => audio.play()); on("pause", () => audio.pause());
  on("previoustrack", prevTrack); on("nexttrack", nextTrack);
  on("seekbackward", d => seekTo(audio.currentTime - (d?.seekOffset || 10)));
  on("seekforward", d => seekTo(audio.currentTime + (d?.seekOffset || 10)));
  on("seekto", d => { if (d?.seekTime != null) seekTo(d.seekTime); });
  ["play", "pause", "seeked", "ratechange", "durationchange"].forEach(e => audio.addEventListener(e, sessionPos));
  audio.addEventListener("play", () => ms.playbackState = "playing");
  audio.addEventListener("pause", () => { if (!recovering) ms.playbackState = "paused"; });
}

// Reconnect: if the stream errors, or sits buffering for 15s while it should be playing, reopen it at the same spot.
function recover() {
  if (recovering || !wantPlay || retries >= 6) return;
  recovering = true; retries++; clearTimeout(waitTimer);
  const at = lastGood;
  setTimeout(() => {
    audio.addEventListener("loadedmetadata", () => {
      audio.currentTime = at;
      audio.play().catch(() => {}).finally(() => { recovering = false; });
    }, { once: true });
    audio.src = `${SRC}?r=${Date.now()}`;   // a fresh request, not a dead cached connection
    audio.load();
  }, Math.min(10000, 1000 * 2 ** (retries - 1)));
}
audio.addEventListener("play", () => { wantPlay = true; });
audio.addEventListener("pause", () => { if (!recovering) wantPlay = false; });
audio.addEventListener("ended", () => { wantPlay = false; localStorage.removeItem(POS_KEY); });
audio.addEventListener("error", recover);
audio.addEventListener("waiting", () => { clearTimeout(waitTimer); waitTimer = setTimeout(() => { if (audio.readyState < 3) recover(); }, 15000); });
audio.addEventListener("playing", () => clearTimeout(waitTimer));
audio.addEventListener("timeupdate", () => {
  if (recovering || !audio.currentTime) return;
  if (audio.currentTime > lastGood + 20) retries = 0;   // playing again for a while: the next drop gets a full set of retries
  lastGood = audio.currentTime;
  if (Date.now() - savedAt > 5000) { savedAt = Date.now(); localStorage.setItem(POS_KEY, String(Math.floor(lastGood))); }
});
addEventListener("pagehide", () => { if (audio.currentTime) localStorage.setItem(POS_KEY, String(Math.floor(audio.currentTime))); });

audio.ontimeupdate = renderNow;
audio.onloadedmetadata = () => {
  const t = +new URLSearchParams(location.search).get("t");   // ?t=seconds: start at a liked track
  if (t > 0 && !audio.currentTime) audio.currentTime = t;
  else if (!t && !audio.currentTime && !recovering) {   // pick up where this phone/browser left off
    const s = +localStorage.getItem(POS_KEY); if (s > 5 && s < dur() - 30) audio.currentTime = s;
  }
  sessionPos();
  renderTable(); renderNow();
};
$("#back").onclick = () => audio.currentTime = Math.max(0, audio.currentTime - 10);
$("#fwd").onclick = () => audio.currentTime = Math.min(dur(), audio.currentTime + 10);
$("#prev").onclick = () => prevTrack();
$("#next").onclick = () => nextTrack();
if (IS_ADMIN && $("#add-here")) {
  $("#add-here").onclick = () => {
    if (editing >= 0) return;
    const t = Math.floor(audio.currentTime);
    let at = tracks.findIndex(x => x.start > t); if (at < 0) at = tracks.length;
    tracks.splice(at, 0, { artist: "", title: "", start: t, _new: true });
    startEdit(at); draft._new = true;
  };
  $("#revert").onclick = async () => {
    if (!confirm("Put all tracks back to what was read from the BBC page?")) return;
    job = await api("/tracks/revert", {}); tracks = job.tracks; editing = -1; cur = -1; renderTable(); renderNow();
  };
}
(async () => { job = await api(""); tracks = job.tracks; renderTable(); renderNow(); })();
// keep the sticky player (phones) just under the header, and keep the current row visible below it
function measure() {
  const h = document.querySelector("header")?.offsetHeight || 57, np = document.querySelector(".np");
  document.documentElement.style.setProperty("--hdr", h + "px");
  document.documentElement.style.setProperty("--np", (getComputedStyle(np).position === "sticky" ? np.offsetHeight : 0) + "px");
}
addEventListener("resize", measure); measure();
