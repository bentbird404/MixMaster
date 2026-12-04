// Processing page: polls job status and updates only the status frame.
const $ = s => document.querySelector(s);
const fmtClock = sec => { sec = Math.max(0, Math.floor(sec)); const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, s = sec % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s).padStart(2, "0"); };
let job = null, skew = 0, lastActions = "";

async function poll() {
  try {
    const r = await fetch(`/api/job/${JOB_ID}`); job = await r.json(); skew = Date.now() / 1000 - job.now;
  } catch (e) { $("#sub").textContent = "Lost contact with the server, retrying…"; return; }
  render();
}

function render() {
  if (!job) return;
  const p = job.process, a = job.audio, now = Date.now() / 1000 - skew;
  const active = ["waiting", "running"].includes(p.state);
  const downloading = a.state === "downloading" && p.state === "waiting";
  // clock
  const end = p.finished || now;
  $("#clock").textContent = fmtClock(end - (p.started || now));
  $("#clock-label").textContent = active ? "Elapsed" : "Took";
  // step + bar
  let pct = 0, sub = "";
  if (downloading) {
    pct = (a.progress || 0) * 100;
    const el = now - a.started, eta = a.progress > 0.02 ? el / a.progress - el : null;
    $("#step").textContent = "Downloading audio from BBC";
    sub = `${Math.round(pct)}%${eta ? ` · about ${fmtClock(eta)} left` : ""}`;
  } else if (p.state === "running" && p.total) {
    pct = p.done / p.total * 100; $("#step").textContent = p.step; sub = `${p.done} of ${p.total} tracks`;
  } else {
    $("#step").textContent = { done: "Done", failed: "Failed", cancelled: "Cancelled", idle: "Not started" }[p.state] || p.step;
    pct = p.state === "done" ? 100 : pct;
    sub = p.state === "failed" ? p.error || "" : p.step === "Saving the raw mix" ? "Copying the mix file" : "";
  }
  $("#bar").style.width = pct + "%";
  // tab title follows the state
  const who = job.mix.artist;
  document.title = (downloading ? `Downloading ${Math.round(pct)}%`
    : p.state === "running" ? (p.total ? `Splitting ${p.done}/${p.total}` : "Processing")
    : { done: "✓ Done", failed: "✗ Failed", cancelled: "Cancelled", waiting: "Starting" }[p.state] || "Mixmaster") + ` · ${who} · Mixmaster`;
  $("#sub").textContent = sub;
  $("#sub").className = p.state === "failed" ? "err" : "mut";
  // actions
  const html = active ? `<button class="danger" id="cancel">Cancel</button>`
    : p.state === "done" ? "" : `<a class="btn" href="/job/${JOB_ID}">Back to details</a> <a class="btn primary" href="/">Home</a>`;
  if (html !== lastActions) {
    $("#actions").innerHTML = html; lastActions = html;
    const c = $("#cancel");
    if (c) c.onclick = async () => { c.disabled = true; c.textContent = "Cancelling…"; await fetch(`/api/job/${JOB_ID}/cancel`, { method: "POST" }); poll(); };
  }
  // result
  $("#result").hidden = p.state !== "done";
  if (p.state === "done") {
    $("#outdir").textContent = job.outdir_host || p.outdir || "";
    $("#outputs").innerHTML = (p.outputs || []).map(o => `<li>${o.replace(/[&<>]/g, "")}</li>`).join("");
    $("#zip").href = `/job/${JOB_ID}/zip`;
  }
  // log (downloads log first, then processing)
  const log = [...(a.log || []), ...(p.log || [])].join("\n");
  if ($("#log").textContent !== log) { $("#log").textContent = log; $("#log").scrollTop = 1e9; }
}

poll();
setInterval(() => { if (!job || ["waiting", "running"].includes(job.process.state)) poll(); }, 1000);
setInterval(render, 250);   // smooth clock between polls
