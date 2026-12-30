// Home (admin): keeps downloading rows current and deletes a mix. The Episodes list itself is episodes.js,
// the queue panel is on the Maintenance page (maintenance.js).
const $ = s => document.querySelector(s);
const CSRF = document.querySelector('meta[name=csrf]')?.content || "";
async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF": CSRF }, body: JSON.stringify(body || {}) });
  const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.error || r.statusText); return j;
}

// ---------- queue progress, for the Episodes list ----------
async function pollQueue() {
  try { window.EPqueue?.(await (await fetch("/api/queue")).json()); } catch (e) {}
}
if (window.EP?.fetch) { pollQueue(); setInterval(pollQueue, 3000); }

// ---------- library delete ----------
const dlg = $("#del-dlg");
let delId = null;
document.addEventListener("click", e => {
  const b = e.target.closest("[data-del]"); if (!b) return;
  delId = b.dataset.del;
  $("#del-name").textContent = b.dataset.name;
  $("#del-files").checked = false;
  $("#del-files-wrap").hidden = !b.dataset.out;
  $("#del-out").textContent = b.dataset.out;
  dlg.showModal();
});
if (dlg) {
  $("#del-cancel").onclick = () => dlg.close();
  $("#del-ok").onclick = async () => {
    $("#del-ok").disabled = true;
    try { await post(`/api/job/${delId}/delete`, { files: $("#del-files").checked });
      dlg.close(); window.EPdropped?.(delId); }
    catch (e) { alert(e.message); }
    $("#del-ok").disabled = false;
  };
}

