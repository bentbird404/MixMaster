// Details page: mix info + tracks (view/edit/save/revert), preview player, processing options.
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = sec => { sec = Math.max(0, Math.round(sec)); return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`; };
const fmtClock = sec => { sec = Math.max(0, Math.floor(sec)); const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s = sec % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s).padStart(2, "0"); };
function parseTime(v) {           // "m:ss", "h:mm:ss" (minutes may run past 60) or plain seconds
  v = String(v).trim(); if (/^\d+(\.\d+)?$/.test(v)) return Math.round(+v);
  const p = v.split(":"); if (p.length < 2 || p.length > 3 || p.some(x => !/^\d+$/.test(x))) return null;
  return p.reduce((a, x) => a * 60 + +x, 0);
}
async function api(path, body, isForm) {
  const r = await fetch(`/api/job/${JOB_ID}${path}`, { method: body === undefined ? "GET" : "POST",
    headers: isForm ? {} : { "Content-Type": "application/json" }, body: isForm ? body : body === undefined ? undefined : JSON.stringify(body) });
  const j = await r.json(); if (!r.ok) throw new Error(j.error || r.statusText || `Error ${r.status}`); return j;
}

let job = null, clockSkew = 0;
const st = { mixEdit: false, trkEdit: false, draft: null, warned: false, artVer: 0 };

// ---------- mix information ----------
const MIXF = [["album", "Album (title)"], ["artist", "Album artist (performer)"], ["year", "Year"], ["genre", "Genre"], ["comments", "Comments"]];
if (IMPORTED) MIXF.splice(1, 0, ["brand", "Show or series"]);
const ORIGIN = IMPORTED ? "when it was imported" : "from the BBC page";

async function useArt(f) {
  const fd = new FormData(); fd.append("art", f);
  try {
    job = await api("/art", fd, true); st.artVer++; $("#mix-warn").innerHTML = "";
    if (st.mixEdit) { $("#art").src = `/job/${JOB_ID}/art.jpg?v=${st.artVer}`; $("#art").style.visibility = ""; } else renderMix();
  } catch (err) { $("#mix-warn").innerHTML = `<div class="warn">${esc(err.message)}</div>`; }
}
document.addEventListener("paste", e => {      // a picture copied from anywhere becomes the artwork
  const f = [...(e.clipboardData?.files || [])].find(f => f.type.startsWith("image/"));
  if (f && $("#art-edit")) { e.preventDefault(); useArt(f); }
});

function renderMix() {
  const m = job.mix;
  $("#hdr-artist").textContent = m.artist; $("#hdr-album").textContent = m.album;
  const img = $("#art");
  img.src = job.has_art ? `/job/${JOB_ID}/art.jpg?v=${st.artVer}` : job.source.image_url;
  img.style.visibility = job.has_art || job.source.image_url ? "" : "hidden";
  if (!st.mixEdit) {
    $("#mix-btns").innerHTML = `<button id="mix-edit">Edit</button>`;
    $("#mix-edit").onclick = () => { st.mixEdit = true; renderMix(); };
    $("#mix-body").innerHTML = `<dl class="id3">${MIXF.map(([k, l]) => `<dt>${l}</dt><dd>${esc(m[k]) || '<span class="mut">—</span>'}</dd>`).join("")}</dl>`;
    const found = job.art.found && !job.art.custom;
    $("#art-edit").innerHTML = job.art.custom ? `<p class="mut">Custom artwork</p>`
      : found ? `<p class="mut">Found ${/folder$/.test(job.art.found) ? "in" : "on"} ${esc(job.art.found)}</p><button type="button" id="art-remove">Wrong picture: remove</button>`
      : IMPORTED && !job.has_art ? `<p class="mut" id="art-msg">${job.art.looked ? "No artwork found" : "No artwork yet"}</p><button type="button" id="art-find">Find artwork</button>` : "";
    const artAct = (id, path) => { if ($(id)) $(id).onclick = async e => {
      e.target.disabled = true;
      try {
        let d = await api(path, {});
        if (d.search) $("#art-msg").textContent = "Looking…";
        while (d.search?.running) { await new Promise(r => setTimeout(r, 2000)); d = await api(path); }
        if (d.search?.error) throw new Error(d.search.error);
        job = d; st.artVer++; if (st.mixEdit) return;
        renderMix(); if (job.search?.message && $("#art-msg")) $("#art-msg").textContent = job.search.message;
      }
      catch (err) { e.target.disabled = false; $("#mix-warn").innerHTML = `<div class="warn">${esc(err.message)}</div>`; }
    }; };
    if (IMPORTED) {
      const dated = /^\d{4}-\d\d-\d\d$/.test(m.date || "");
      const q = dated ? `"${m.artist}" ${m.brand.replace(/^radio 1's /i, "")}` : `"${m.artist}" ${m.album} cover`;
      $("#art-edit").insertAdjacentHTML("beforeend", `<p class="mut"><a href="https://www.google.com/search?udm=2&q=${encodeURIComponent(q)}" target="_blank" rel="noopener">Search Google Images</a>, copy a picture you like, then paste it anywhere on this page.</p>`);
    }
    artAct("#art-find", "/art/find"); artAct("#art-remove", "/art/remove");
    $("#mix-warn").innerHTML = "";
    return;
  }
  $("#mix-btns").innerHTML = `<button id="mix-revert" class="danger">Revert to original</button><button id="mix-cancel">Cancel</button><button id="mix-save" class="primary">Save</button>`;
  $("#mix-body").innerHTML = MIXF.map(([k, l]) => `<label class="field"><span>${l}</span>${k === "comments"
      ? `<textarea data-k="${k}" rows="4">${esc(m[k])}</textarea>` : `<input type="text" data-k="${k}"${k === "brand" ? ' list="shows"' : ""} value="${esc(m[k])}">`}</label>`).join("");
  $("#art-edit").innerHTML = `<label class="field"><span>New artwork</span><input type="file" id="art-file" accept="image/*"></label>`;
  $("#art-file").onchange = e => { if (e.target.files[0]) useArt(e.target.files[0]); };
  $("#mix-cancel").onclick = () => { st.mixEdit = false; renderMix(); };
  $("#mix-save").onclick = async () => {
    const body = {}; document.querySelectorAll("#mix-body [data-k]").forEach(el => body[el.dataset.k] = el.value);
    if (body.year && !/^\d{4}$/.test(body.year.trim())) { $("#mix-warn").innerHTML = `<div class="warn">Year should be four digits.</div>`; return; }
    job = await api("/mix", body); st.mixEdit = false; renderMix(); renderCue();
  };
  $("#mix-revert").onclick = async () => {
    if (!confirm(`Put the mix information and artwork back to what was read ${ORIGIN}?`)) return;
    job = await api("/mix/revert", {}); st.artVer++; st.mixEdit = false; renderMix(); renderCue();
  };
}

// ---------- tracks ----------
function rowsWithLengths(rows) {
  const dur = job.duration || 0;
  return rows.map((t, i) => ({ ...t, length: (i + 1 < rows.length ? rows[i + 1].start : dur) - t.start }));
}

function problems(rows) {
  const dur = job.duration || 0, out = [], bad = new Set();
  rows.forEach((t, i) => {
    if (t.start === null) { out.push(`Track ${i + 1}: start time isn't valid (use m:ss)`); bad.add(i); return; }
    if (dur && t.start > dur) { out.push(`Track ${i + 1} starts at ${fmt(t.start)}, after the end of the mix (${fmt(dur)})`); bad.add(i); }
    if (i > 0 && rows[i - 1].start !== null && t.start < rows[i - 1].start) { out.push(`Track ${i + 1} starts before track ${i}`); bad.add(i); }
  });
  return { out, bad };
}

const likeCell = (t, i) => { const k = `${PID_KEY}:${Math.floor(t.start)}`;
  return `<td><button class="tlike${LIKED_TRACKS.has(k) ? " on" : ""}" data-tlike="${i}" title="${LIKED_TRACKS.has(k) ? "Remove from" : "Save to"} your liked tracks">👀</button></td>`; };
const EST_TIP = IMPORTED ? "The tracklist has no start time for this track, so this is an even share of the gap. Edit the start to set it yourself." : "BBC gave no usable start time for this track, so this is an even share of the gap. Edit the start to set it yourself.";
const estTag = t => t.est ? `<span class="badge est" title="${EST_TIP}">est.</span> ` : "";
function renderEstNote() {
  const n = (st.trkEdit ? st.draft : job.tracks).filter(t => t.est).length;
  $("#trk-est").innerHTML = n ? `<p class="mut"><span class="badge est">est.</span> ${n === 1 ? "1 start time is" : `${n} start times are`} estimated, because ${IMPORTED ? "the tracklist has none" : "BBC gave no usable time"}. ${n === 1 ? "It's" : "They're"} spaced evenly up to the next known track.</p>` : "";
}
function renderTracks() {
  const editing = st.trkEdit, rows = editing ? st.draft : job.tracks;
  $("#trk-count").textContent = `· ${rows.length} · mix length ${fmt(job.duration || 0)}`;
  $("#trk-btns").innerHTML = editing
    ? `<button id="trk-paste">Paste tracklist</button><button id="trk-add">+ Add track</button><button id="trk-revert" class="danger">Revert to original</button><button id="trk-cancel">Cancel</button><button id="trk-save" class="primary">Save</button>`
    : `<button id="trk-edit">Edit</button>`;
  const withLen = editing ? rows.map((t, i) => ({ ...t, length: t.start === null ? NaN : ((i + 1 < rows.length ? rows[i + 1].start : job.duration) - t.start) }))
                          : rowsWithLengths(rows);
  const { bad } = editing ? problems(rows) : { bad: new Set() };
  const canPlay = job.audio.state === "ready";
  const head = `<tr><th class="num">#</th>${canPlay ? "<th></th>" : ""}<th>Artist</th><th>Title</th><th class="num">Start</th><th class="num">Time</th>${editing ? "<th></th>" : CAN_LIKE ? "<th></th>" : ""}</tr>`;
  const body = withLen.map((t, i) => {
    const play = canPlay ? `<td><button class="icon" data-play="${i}" title="Play from here">▶</button></td>` : "";
    const len = isNaN(t.length) ? "?" : fmt(t.length);
    if (!editing) return `<tr data-i="${i}"><td class="num">${i + 1}</td>${play}<td>${esc(t.artist)}</td><td>${esc(t.title)}</td><td class="num mut" style="white-space:nowrap">${estTag(t)}${fmt(t.start)}</td><td class="num">${len}</td>${CAN_LIKE ? likeCell(t, i) : ""}</tr>`;
    return `<tr data-i="${i}" class="${bad.has(i) ? "bad" : ""}"><td class="num">${i + 1}</td>${play}
      <td><input type="text" data-f="artist" value="${esc(t.artist)}"></td>
      <td><input type="text" data-f="title" value="${esc(t.title)}"></td>
      <td class="num" style="white-space:nowrap">${estTag(t)}<input type="text" class="time" data-f="start" value="${t.start === null ? esc(t._raw || "") : fmt(t.start)}"></td>
      <td class="num">${len}</td>
      <td style="white-space:nowrap">${canPlay ? `<button class="icon" data-act="here" title="Set start to the player position">⏱</button>` : ""}
        <button class="icon" data-act="up" title="Move up" ${i === 0 ? "disabled" : ""}>↑</button>
        <button class="icon" data-act="down" title="Move down" ${i === rows.length - 1 ? "disabled" : ""}>↓</button>
        <button class="icon" data-act="ins" title="Add a track below">＋</button>
        <button class="icon" data-act="del" title="Remove">✕</button></td></tr>`;
  }).join("");
  $("#trk-table").innerHTML = head + body;
  renderEstNote();
  $("#trk-table").querySelectorAll("[data-tlike]").forEach(b => b.onclick = async () => {
    const on = !b.classList.contains("on");
    const r = await fetch("/api/tracklike", { method: "POST", headers: { "Content-Type": "application/json",
      "X-CSRF": document.querySelector("meta[name=csrf]").content }, body: JSON.stringify({ job: JOB_ID, i: +b.dataset.tlike, on }) }).then(r => r.json());
    if (!r.error) { on ? LIKED_TRACKS.add(r.key) : LIKED_TRACKS.delete(r.key); renderTracks(); }
  });

  if (!editing) {
    $("#trk-edit").onclick = () => { st.trkEdit = true; st.warned = false; st.draft = job.tracks.map(t => ({ ...t })); $("#trk-warn").innerHTML = ""; renderTracks(); };
  } else {
    $("#trk-paste").onclick = () => { $("#paste-err").innerHTML = ""; $("#paste-dlg").showModal(); };
    $("#trk-add").onclick = () => { st.draft.push(blank(st.draft.length)); changed(); };
    $("#trk-cancel").onclick = () => { st.trkEdit = false; $("#trk-warn").innerHTML = ""; renderTracks(); };
    $("#trk-revert").onclick = async () => {
      if (!confirm(`Put all tracks back to what was read ${ORIGIN}?`)) return;
      job = await api("/tracks/revert", {}); st.trkEdit = false; $("#trk-warn").innerHTML = ""; renderTracks(); renderCue();
    };
    $("#trk-save").onclick = saveTracks;
    $("#trk-table").querySelectorAll("input").forEach(el => el.oninput = () => {
      const i = +el.closest("tr").dataset.i, f = el.dataset.f;
      if (f === "start") { const v = parseTime(el.value); st.draft[i].start = v; st.draft[i]._raw = el.value;
        if (st.draft[i].est) { delete st.draft[i].est; el.parentNode.querySelector(".est")?.remove(); renderEstNote(); } }
      else st.draft[i][f] = el.value;
      st.warned = false;
      if (f === "start") refreshLengths();
    });
    $("#trk-table").querySelectorAll('[data-f="start"]').forEach(el => el.onchange = () => { if (st.draft.some(t => t.est)) { respread(); refreshStarts(); } });
    $("#trk-table").querySelectorAll("[data-act]").forEach(b => b.onclick = () => {
      const i = +b.closest("tr").dataset.i, d = st.draft;
      if (b.dataset.act === "up") [d[i - 1], d[i]] = [d[i], d[i - 1]];
      if (b.dataset.act === "down") [d[i + 1], d[i]] = [d[i], d[i + 1]];
      if (b.dataset.act === "del") d.splice(i, 1);
      if (b.dataset.act === "ins") d.splice(i + 1, 0, blank(i + 1));
      if (b.dataset.act === "here") { d[i].start = Math.floor(audioEl().currentTime); d[i]._raw = ""; delete d[i].est; respread(); }
      changed();
    });
  }
  $("#trk-table").querySelectorAll("[data-play]").forEach(b => b.onclick = () => {
    const t = (st.trkEdit ? st.draft : job.tracks)[+b.dataset.play];
    if (t.start === null) return; const a = audioEl(); a.currentTime = t.start; a.play();
  });
  markPlaying();
}
function blank(at) {  // new track with 0 length: starts where the next one starts (or at the end)
  const d = st.draft, next = d[at];
  return { artist: "", title: "", start: next ? next.start : Math.floor(job.duration || (d.length ? d[d.length - 1].start : 0)) };
}
function respread() {   // estimated tracks share the gap between the times around them, so they move when one is set
  const d = st.draft, end = Math.floor(job.duration || 0);
  for (let i = 0; i < d.length; i++) {
    if (!d[i].est || !i) continue;
    let j = i; while (j < d.length && d[j].est) j++;
    const a = d[i - 1].start, b = j < d.length ? d[j].start : end;
    if (a !== null && b !== null && b > a) for (let k = i; k < j; k++) d[k].start = Math.floor(a + (b - a) * (k - i + 1) / (j - i + 1));
    i = j;
  }
}
function changed() { st.warned = false; renderTracks(); }
function refreshLengths() {   // update the Time column + highlights without re-rendering inputs
  const d = st.draft, { bad } = problems(d);
  $("#trk-table").querySelectorAll("tr[data-i]").forEach(tr => {
    const i = +tr.dataset.i, end = i + 1 < d.length ? d[i + 1].start : job.duration;
    const len = d[i].start === null || end === null ? NaN : end - d[i].start;
    tr.children[tr.children.length - 2].textContent = isNaN(len) ? "?" : fmt(len);
    tr.classList.toggle("bad", bad.has(i));
  });
}
function refreshStarts() {   // put estimated starts back in their boxes without losing focus
  $("#trk-table").querySelectorAll("tr[data-i]").forEach(tr => { const t = st.draft[+tr.dataset.i]; if (t.est) tr.querySelector('[data-f="start"]').value = fmt(t.start); });
  refreshLengths();
}
async function saveTracks() {
  const d = st.draft, { out } = problems(d);
  const hardErr = d.some(t => t.start === null);
  if (hardErr) { $("#trk-warn").innerHTML = `<div class="warn">${out.map(esc).join("<br>")}</div>`; return; }
  if (out.length && !st.warned) {
    st.warned = true;
    $("#trk-warn").innerHTML = `<div class="warn"><b>Check these before saving:</b><br>${out.map(esc).join("<br>")}<br>Press Save again to save anyway.</div>`;
    return;
  }
  job = await api("/tracks", { tracks: d.map(({ artist, title, start, est }) => ({ artist, title, start, est })) });
  st.trkEdit = false; st.warned = false; $("#trk-warn").innerHTML = ""; renderTracks(); renderCue();
}

$("#paste-find").onclick = () => {
  const q = `site:1001tracklists.com ${job.mix.artist} ${job.mix.album.replace(/[()]/g, "")}`;
  window.open("https://duckduckgo.com/?q=" + encodeURIComponent(q), "_blank", "noopener");
};
$("#paste-ok").onclick = async () => {
  try {
    const { tracks } = await api("/tracks/parse", { text: $("#paste-text").value });
    st.draft = tracks; $("#paste-dlg").close(); $("#paste-text").value = ""; changed();
  } catch (e) { $("#paste-err").innerHTML = `<div class="warn">${esc(e.message)}</div>`; }
};
if ($("#cn-go")) $("#cn-go").onclick = async e => {
  if (st.trkEdit) { $("#cn-msg").textContent = "Save or cancel your track edits first."; return; }
  e.target.disabled = true; $("#cn-msg").textContent = "Looking…";
  try { const d = await api("/cuenation", {}); job = d; $("#cn-msg").textContent = d.message; if (!d.wants) e.target.hidden = true; renderTracks(); renderCue(); }
  catch (err) { $("#cn-msg").textContent = err.message; }
  e.target.disabled = false;
};

// ---------- preview player ----------
function audioEl() { return $("#player audio"); }
function renderPlayer() {
  const wrap = $("#player-wrap");
  if (job.audio.state === "ready") {
    if (!$("#player")) {
      wrap.innerHTML = `<div class="player" id="player"><span class="pos" id="pos">0:00</span>
        <audio controls preload="metadata" src="/job/${JOB_ID}/audio"></audio>
        <button class="icon" id="back5" title="Back 5 seconds">−5s</button><button class="icon" id="fwd5" title="Forward 5 seconds">+5s</button></div>
        <p class="mut" style="margin-top:-4px">Press ▶ on a track to hear its start. In edit mode, ⏱ sets a track's start to the player position.</p>`;
      const a = audioEl();
      a.ontimeupdate = () => { $("#pos").textContent = fmtClock(a.currentTime); markPlaying(); };
      $("#back5").onclick = () => a.currentTime = Math.max(0, a.currentTime - 5);
      $("#fwd5").onclick = () => a.currentTime += 5;
    }
  } else {
    wrap.innerHTML = `<p class="mut">To listen to tracks and fine-tune their start times, download the audio below. You can keep editing while it downloads.</p>`;
  }
}
function markPlaying() {
  const a = audioEl(); if (!a || a.paused && a.currentTime === 0) return;
  const rows = st.trkEdit ? st.draft : job.tracks, t = a.currentTime;
  let cur = -1; rows.forEach((r, i) => { if (r.start !== null && r.start <= t) cur = i; });
  document.querySelectorAll("#trk-table tr[data-i]").forEach(tr => tr.classList.toggle("playing", +tr.dataset.i === cur));
}

// ---------- processing settings ----------
function renderProc() {
  document.querySelectorAll("#mode input").forEach(r => r.checked = r.value === job.options.mode);
  const a = job.audio, box = $("#audio-box"), now = Date.now() / 1000 - clockSkew;
  let html = "";
  if (a.state === "ready") {
    html = `<p class="ok">✓ Audio ready${a.kind === "import" ? " (imported)" : a.kind === "upload" ? " (uploaded)" : " (downloaded from BBC)"} · ${fmtClock(a.duration || 0)}</p>`;
  } else if (a.state === "downloading") {
    const el = now - a.started, pct = Math.round((a.progress || 0) * 100);
    const eta = a.progress > 0.02 ? el / a.progress - el : null;
    html = `<div class="status-grid"><div><div class="mut">Downloading</div><div class="clock">${fmtClock(el)}</div></div>
      <div style="flex:1;min-width:200px"><div class="bar"><div style="width:${pct}%"></div></div>
      <span class="mut">${pct}%${eta ? ` · about ${fmtClock(eta)} left` : ""} · ${esc((a.log || []).slice(-1)[0] || "")}</span></div>
      <button class="danger" id="dl-cancel">Cancel download</button></div>`;
  } else {
    const msg = { none: "Not downloaded yet.", failed: `<span class="err">Download failed: ${esc(a.error)}</span>`, cancelled: "Download cancelled." }[a.state] || a.state;
    html = `<div class="row"><span>${msg}</span><span class="spacer"></span><button class="primary" id="dl-start">Download now</button></div>
      <p class="mut">Downloads the 320k stream from BBC through the UK VPN (a few minutes for an hour). If you press Go first, it downloads then.</p>`;
  }
  if (box.dataset.h !== html) { box.innerHTML = html; box.dataset.h = html;
    $("#dl-start") && ($("#dl-start").onclick = async () => { job = await api("/download", {}); tick(); });
    $("#dl-cancel") && ($("#dl-cancel").onclick = async () => { job = await api("/cancel", {}); tick(); });
  }
  const p = job.process.state;
  $("#go-note").textContent = ["waiting", "running"].includes(p) ? "Already processing" : p === "done" ? "Done before; Go runs it again" : "";
}
document.querySelectorAll("#mode input").forEach(r => r.onchange = async () => { job = await api("/options", { mode: r.value }); });
$("#go").onclick = async () => {
  if (st.mixEdit || st.trkEdit) { alert("Save or cancel your edits first."); return; }
  if (["waiting", "running"].includes(job.process.state)) { location.href = `/job/${JOB_ID}/process`; return; }
  await api("/go", {}); location.href = `/job/${JOB_ID}/process`;
};

// ---------- cue ----------
function renderCue() { $("#cue-text").textContent = job.cue; }
$("#cue-btn").onclick = () => { renderCue(); $("#cue-dlg").showModal(); };
$("#cue-dl").href = `/job/${JOB_ID}/cue?dl=1`;

// ---------- polling (only the status frame, never the page) ----------
let lastAudio = null, lastArt = null;
async function tick() {
  try { job = await api(""); clockSkew = Date.now() / 1000 - job.now; } catch (e) { return; }
  renderProc();
  if (job.audio.state !== lastAudio) {
    lastAudio = job.audio.state; renderPlayer();
    if (!st.trkEdit) renderTracks(); else refreshLengths();   // real duration is known once downloaded
  }
  if (job.art.state !== lastArt) { lastArt = job.art.state; st.artVer++; if (!st.mixEdit) renderMix(); else $("#art").src = `/job/${JOB_ID}/art.jpg?v=${st.artVer}`; }
}
(async () => {
  await tick(); renderMix(); renderTracks(); renderCue();
  setInterval(() => { if (job.audio.state === "downloading" || job.art.state === "fetching") tick(); else renderProc(); }, 1000);
})();
