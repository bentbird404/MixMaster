// ☆/★ buttons: add a show to (or take it off) your favourite shows.
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-fav]"); if (!b) return;
  const on = !b.classList.contains("on");
  const r = await fetch("/api/favourites", { method: "POST", headers: { "Content-Type": "application/json",
    "X-CSRF": document.querySelector("meta[name=csrf]").content }, body: JSON.stringify({ show: b.dataset.fav, on }) }).then(r => r.json()).catch(() => ({ error: 1 }));
  if (r.error) return;
  b.classList.toggle("on", on);
  const label = b.querySelector(".lbl");
  b.firstChild.textContent = on ? "★" : "☆";
  if (label) label.textContent = on ? " Favourite" : " Add to favourites";
  b.title = on ? "A favourite. Tap to remove" : "Add to favourite shows";
});
