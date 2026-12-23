// One episode row, shared by the home page's Episodes list and the show pages, and the stream play buttons.
// An item is either a mix in the library (kind "lib") or an episode on BBC Sounds that isn't here (kind "bbc").
(() => {
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const svg = d => `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
  const ICON = {
    play: svg('<polygon points="7 4 20 12 7 20 7 4"/>'),
    load: '<svg class="mm-spin" width="18" height="18" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-dasharray="40 60"/></svg>',
    pause: svg('<rect x="6" y="5" width="4" height="14"/><rect x="14" y="5" width="4" height="14"/>'),
    plus: svg('<circle cx="12" cy="12" r="9"/><line x1="12" y1="8" x2="12" y2="16"/><line x1="8" y1="12" x2="16" y2="12"/>'),
    clock: svg('<circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/>'),
    no: svg('<circle cx="12" cy="12" r="9"/><line x1="5.6" y1="5.6" x2="18.4" y2="18.4"/>'),
    check: svg('<polyline points="5 12 10 17 19 7"/>'),
    download: svg('<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>'),
    edit: svg('<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>'),
    trash: svg('<polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>'),
  };
  const day = d => { if (!d) return ""; const t = new Date(d + "T12:00:00"); return isNaN(t) ? d : t.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" }); };
  const pct = p => Math.round((p || 0) * 100);
  const st = (cls, text, title) => `<span class="st ${cls}"${title ? ` title="${esc(title)}"` : ""}>${esc(text)}</span>`;
  const live = pid => (window.MM?.LIVE || "bbc:") + pid;
  const playing = pid => window.MM && MM.job === live(pid) && !MM.audio.paused;
  const btnIcon = pid => window.MM && MM.job === live(pid) && MM.loading ? ICON.load : playing(pid) ? ICON.pause : ICON.play;

  function badges(it, admin) {
    const b = [];
    switch (it.state) {
      case "split": b.push(st("split", "Split")); break;
      case "downloaded": b.push(it.todo ? st("exp", "Needs finishing", "Imported. Open it in Advanced mode to finish it") : st("work", "Downloaded, not split")); break;
      case "processing": b.push(st("work", "Splitting")); break;
      case "downloading": case "qdownloading": b.push(st("work", `Downloading ${pct(it.progress)}%`)); break;
      case "notdl": b.push(st("bbc", "Not downloaded")); break;
      case "stream": b.push(st("bbc", "Stream", "On BBC Sounds. Play streams it from BBC; nothing is saved")); break;
      case "pending": b.push(st("req", admin && it.req ? `Requested by ${it.req.users.join(", ")}` : "Requested")); break;
      case "approved": b.push(st(it.req?.stuck ? "exp" : "work", it.req?.stuck ? "Approved, not queued" : "On its way", it.req?.progress)); break;
      case "queued": b.push(st("work", "Queued")); break;
      case "failed": b.push(st("exp", "Download failed", it.error)); break;
      case "declined": b.push(st("bbc", "Declined")); break;
    }
    if (it.kind === "lib" && it.requested) b.push(st("req", "Requested"));
    if (it.hidden) b.push(st("bbc", "Hidden", "Users can't see or request it"));
    const d = it.days_left;
    if (it.kind === "bbc" && d != null && d <= (admin ? 14 : 7))
      b.push(st(d <= 7 ? "exp" : "expm", d < 1 ? "expires today" : `${Math.floor(d)} day${Math.floor(d) === 1 ? "" : "s"} left`, "BBC removes it after this"));
    return b.join(" ");
  }

  const streamBtn = it => `<button type="button" class="ibtn" data-stream="${esc(it.pid)}" data-name="${esc(it.title || it.show)}" data-art="${esc(it.image)}" data-dur="${+it.duration || 0}" title="Stream from BBC Sounds (nothing is saved)">${btnIcon(it.pid)}</button>`;

  function actions(it, o) {
    const id = esc(it.id);
    if (it.kind === "lib") {
      const split = it.state === "split";
      return (split ? `<button type="button" class="ibtn like${it.liked ? " on" : ""}" data-like="${esc(it.pid)}" title="${it.liked ? "You like this. Tap to undo" : "Like this mix"}">👀<span>${it.likes || ""}</span></button>` : "")
        + (it.audio ? `<a class="ibtn" href="/job/${id}/listen" title="Listen">${ICON.play}</a>` : `<span class="ibtn off" title="Download the audio to listen">${ICON.play}</span>`)
        + (o.admin ? `<a class="ibtn" href="/job/${id}" title="Advanced mode: edit tags, art and tracks">${ICON.edit}</a>` : "")
        + (split ? `<a class="ibtn" href="/job/${id}/zip" title="Download zip">${ICON.download}</a>` : `<span class="ibtn off" title="Nothing saved yet">${ICON.download}</span>`)
        + (o.admin ? `<button type="button" class="ibtn danger" data-del="${id}" data-name="${esc(it.title)} · ${esc(it.album)}" data-out="${esc(it.out)}" title="Delete">${ICON.trash}</button>` : "");
    }
    const play = o.stream ? streamBtn(it) : "";
    if (o.admin) {
      if (it.state === "pending" && it.req) return play + `<button type="button" class="ibtn go" data-approve="${esc(it.req.id)}" title="Approve: download and split it, and email ${esc(it.req.users.join(", "))} when it's ready">${ICON.check}</button>`;
      if (["stream", "failed", "declined"].includes(it.state) || (it.state === "approved" && it.req?.stuck))
        return play + `<button type="button" class="ibtn request" data-queue="${esc(it.pid)}" data-title="${esc(it.show)}: ${esc(it.title)}" title="Download and split it now">${ICON.plus}</button>`;
      return play;
    }
    if (it.state === "declined") return play + `<span class="ibtn declined" title="Declined">${ICON.no}</span>`;
    if (it.state === "stream") return play + `<button type="button" class="ibtn request" data-req="${esc(it.pid)}" title="Request it: download and split it here">${ICON.plus}</button>`;
    return play + `<span class="ibtn requested" title="Requested">${ICON.clock}</span>`;
  }

  // o: { admin, pick: show checkboxes, picked: Set of pids, stream: can stream from BBC, favs: Set of show names, noShow: leave out the show name }
  function row(it, o) {
    const fav = o.favs?.has(it.kind === "lib" ? it.bbc_show : it.show);
    const canPick = o.pick && it.kind === "bbc" && !["queued", "qdownloading"].includes(it.state) && !(it.state === "approved" && !it.req?.stuck);
    const pick = o.pick ? (canPick ? `<label class="pick" title="Select"><input type="checkbox" data-sel="${esc(it.pid)}"${o.picked?.has(it.pid) ? " checked" : ""}></label>` : `<span class="pick"></span>`) : "";
    const img = it.kind === "lib" ? `/job/${esc(it.id)}/art.jpg` : esc(it.image);
    const href = it.kind === "lib" ? (it.audio ? `/job/${esc(it.id)}/listen` : o.admin ? `/job/${esc(it.id)}` : "") : "";
    const airs = it.airs ? ` · airs ${day(it.airs)}` : "";
    const main = `${o.noShow ? "" : `<b>${esc(it.show || "Episode")}${fav ? '<span class="star" title="One of your favourite shows">★</span>' : ""}</b>`}<div>${esc(it.title)}</div><div class="mut">${esc(day(it.rel))}${airs}${it.rel ? " · " : ""}${badges(it, o.admin)}</div>`;
    return `<div class="ep ep-${esc(it.state)}${it.hidden ? " hid" : ""}${o.pick ? " picks" : ""}" data-key="${esc(it.key)}">${pick}
      <img class="thumb" loading="lazy" src="${img}" alt="" onerror="this.style.visibility='hidden'">
      ${href ? `<a class="ep-main" href="${href}">${main}</a>` : `<div class="ep-main">${main}</div>`}
      <div class="ep-side">${actions(it, o)}</div></div>`;
  }

  // ▶ on an episode that isn't downloaded: stream it through the site-wide player
  document.addEventListener("click", e => {
    const b = e.target.closest("[data-stream]"); if (!b || !window.MM) return;
    const pid = b.dataset.stream, id = live(pid);
    if (MM.job === id) { MM.toggle(); return; }
    MM.load(id, undefined, { live: true, pid, name: b.dataset.name, art: b.dataset.art, duration: +b.dataset.dur || 0, tracks: [] });
    MM.play(); icons();
    fetch(`/api/stream/${encodeURIComponent(pid)}`).then(r => r.json()).then(d => { if (d.tracks) MM.setTracks(id, d.tracks); }).catch(() => {});
  });
  const icons = () => document.querySelectorAll("[data-stream]").forEach(b => { const h = btnIcon(b.dataset.stream); if (b.innerHTML !== h) b.innerHTML = h; });
  if (window.MM) { MM.audio.addEventListener("play", icons); MM.audio.addEventListener("pause", icons); window.addEventListener("mm-load", icons); window.addEventListener("mm-state", icons); }

  window.EPR = { esc, ICON, row, day };
})();
