// Subscribe buttons. Apple Podcasts: copy the link, then open the app's Follow a Show by URL box with podcast://
// (Apple fills that box with http://, so the https link is on the clipboard in case it doesn't take).
// On a show's page, subscribing also makes the show a favourite and has its new episodes downloaded automatically.
const subscribed = new Set();
function follow(box) {
  const show = box.dataset.show; if (!show || subscribed.has(show)) return;
  subscribed.add(show);
  fetch("/api/subscribe", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json",
    "X-CSRF": document.querySelector("meta[name=csrf]").content }, body: JSON.stringify({ show }) })
    .then(r => r.json()).then(r => {
      if (r.error) return;
      document.querySelectorAll(`[data-fav]`).forEach(b => { if (b.dataset.fav !== show || b.classList.contains("on")) return;
        b.classList.add("on"); b.firstChild.textContent = "★"; const l = b.querySelector(".lbl"); if (l) l.textContent = " Favourite"; });
      const note = box.querySelector(".sub-auto"); if (note) { note.hidden = false; note.textContent = r.message; }
    }).catch(() => {});
}
document.addEventListener("click", async e => {
  const o = e.target.closest("[data-overcast]"); if (o) { follow(o.closest(".sub")); return; }
  const b = e.target.closest("[data-apple], [data-copy]"); if (!b) return;
  const box = b.closest(".sub"), url = b.dataset.apple || b.dataset.copy, help = box.querySelector(".sub-help");
  follow(box);
  let ok = true;
  try { await navigator.clipboard.writeText(url); } catch (err) { ok = false; box.querySelector(".sub-url").select(); }
  help.hidden = false;
  help.textContent = (ok ? "Link copied. " : "Copy the link below. ") + (b.dataset.apple
    ? "Opening Apple Podcasts: tap Follow. If it says it can't find the show, clear the box, paste, and tap Follow again. "
      + "(No app opened? In Podcasts: Library → ⋯ → Follow a Show by URL → paste.)"
    : "Paste it into your podcast app's Add by URL. Keep it to yourself: anyone with it can listen.");
  if (b.dataset.apple) setTimeout(() => { location.href = "podcast://" + url.replace(/^https?:\/\//, ""); }, 250);
});
