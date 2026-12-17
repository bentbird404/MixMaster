// Subscribe buttons: Apple Podcasts has no reliable link that opens a private https feed, so copy it and say where to paste it.
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-apple], [data-copy]"); if (!b) return;
  const url = b.dataset.apple || b.dataset.copy, help = b.closest(".sub").querySelector(".sub-help");
  let ok = true;
  try { await navigator.clipboard.writeText(url); } catch (err) { ok = false; b.closest(".sub").querySelector(".sub-url").select(); }
  help.hidden = false;
  help.textContent = (ok ? "Link copied. " : "Copy the link below. ") + (b.dataset.apple
    ? "In Apple Podcasts on your iPhone: Library → ⋯ (top right) → Follow a Show by URL → paste → Follow. It then shows up in CarPlay."
    : "Paste it into your podcast app's Add by URL. Keep it to yourself: anyone with it can listen.");
});
