"""Auto-download: new episodes of chosen shows are queued (and split) once a day.

Rules live in DATA/.mixmaster/auto.json:
  {"shows": [{"title", "brand", "added"}], "time": "05:00", "seen": [pids], "last_run", "last_result"}
Each run reads the latest list and each show's BBC Sounds brand page, and queues
episodes of those shows released on or after the day the show was added.
Times use the container's TZ.
"""
import json, logging, os, re, threading, time
from datetime import datetime, timedelta

import catalog, bbcparse, jobs, mailer, settings

LOG = logging.getLogger("mixmaster")
PATH = os.path.join(settings.DATA, ".mixmaster", "auto.json")
_lock = threading.Lock()
_wake = threading.Event()


def _tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(os.environ.get("TZ") or "UTC")
    except Exception:
        return None


def load():
    d = dict(shows=[], time="05:00", every=24, seen=[], last_run=None, last_result="")
    try:
        d.update(json.load(open(PATH, encoding="utf-8")))
    except Exception:
        pass
    return d


def _save(d):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    d["seen"] = d["seen"][-2000:]
    with open(PATH + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(PATH + ".tmp", PATH)


def now():
    return datetime.now(_tz())


EVERY = (2, 3, 4, 6, 8, 12, 24)   # hours between checks (2 at the most often)
GAP = 120                          # seconds between episodes queued by one check


def next_run(d=None):
    """The next check: the start time, then every `every` hours after it, through the day."""
    d = d or load()
    hh, mm = map(int, d["time"].split(":"))
    every = int(d.get("every") or 24)
    n = now()
    t = n.replace(hour=hh, minute=mm, second=0, microsecond=0) - timedelta(days=1)
    while t <= n:
        t += timedelta(hours=every)
    return t


def set_every(hours):
    hours = int(hours or 24)
    if hours not in EVERY:
        raise ValueError("Pick how often to check")
    with _lock:
        d = load()
        d["every"] = hours
        _save(d)
    _wake.set()


def add_show(title, brand="", by=""):
    title, brand = str(title).strip()[:200], str(brand).strip()
    if not title:
        raise ValueError("Pick a show")
    if brand and not re.fullmatch(r"[a-z][a-z0-9]{7}", brand):
        brand = ""
    with _lock:
        d = load()
        if any(s["title"].lower() == title.lower() for s in d["shows"]):
            raise ValueError("That show is already on the list")
        d["shows"].append(dict(title=title, brand=brand, added=now().strftime("%Y-%m-%d"), **({"by": by} if by else {})))
        _save(d)
    if by:
        LOG.info("auto-download: %s added %s (podcast subscribe)", by, title)


def remove_show(title):
    with _lock:
        d = load()
        d["shows"] = [s for s in d["shows"] if s["title"] != title]
        _save(d)


def set_time(hhmm):
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", hhmm or ""):
        raise ValueError("Use a time like 05:00")
    with _lock:
        d = load()
        d["time"] = hhmm
        _save(d)
    _wake.set()


def run(log=LOG.info):
    """Check once. Returns a short summary."""
    d = load()
    if not d["shows"]:
        return "No shows chosen"
    eps, errors = [], []
    try:
        cat = catalog.fetch(force=True, log=log)
        eps += cat.get("episodes", [])
        errors += cat.get("errors", [])
    except Exception as e:
        errors.append(f"latest list: {e}")
    for i, s in enumerate(d["shows"]):
        if s.get("brand"):
            if i:
                time.sleep(3)   # go easy on BBC: one show page every few seconds
            try:
                html = bbcparse.http_get(f"https://www.bbc.co.uk/sounds/brand/{s['brand']}", tries=3, log=log)
                eps += catalog.parse_listing(html.decode("utf-8", "replace"))
            except Exception as e:
                errors.append(f"{s['title']}: {e}")
    have = {j["source"].get("episode_pid") for j in jobs.library()} | {q["pid"] for q in jobs.QUEUE}
    seen = set(d["seen"])
    picked = []
    for e in eps:
        rule = next((s for s in d["shows"] if (s.get("brand") and s["brand"] == e.get("brand"))
                     or s["title"].lower() == (e.get("show") or "").lower()), None)
        if not rule or e["pid"] in seen or e["pid"] in have or (e.get("released") or "") < rule["added"]:
            continue
        if catalog.days_left(e.get("expires")) is not None and catalog.days_left(e["expires"]) < 0:
            continue
        seen.add(e["pid"])
        have.add(e["pid"])
        picked.append(e)
    if picked:
        start = time.time()   # one episode every GAP seconds, so a big catch-up doesn't hit BBC all at once
        jobs.queue_add([dict(pid=e["pid"], url=e["url"], title=f"{e['show']}: {e['title']}", after=start + i * GAP)
                        for i, e in enumerate(picked)], process=True, by="auto")
        mailer.to_admin(f"Mixmaster: {len(picked)} new episode{'s' if len(picked) > 1 else ''} queued",
                        "Auto-download queued:\n\n" + "\n".join(f"- {e['show']}: {e['title']}" for e in picked)
                        + f"\n\n{mailer.link('/')}\n")
    result = (f"Queued {len(picked)}: " + ", ".join(e["show"] for e in picked)) if picked else "Nothing new"
    if errors:
        result += " · problems: " + "; ".join(errors)[:300]
    with _lock:
        d2 = load()
        d2["seen"] = list(dict.fromkeys(d2["seen"] + [e["pid"] for e in picked]))
        d2["last_run"], d2["last_result"] = time.time(), result
        _save(d2)
    log("auto-download: " + result)
    return result


def _loop():
    while True:
        try:
            _tick()
        except Exception:   # never let the daily check die
            LOG.exception("auto-download: scheduler error; carrying on")
            time.sleep(60)


def _tick():
    t = next_run()
    wait = (t - now()).total_seconds()
    if _wake.wait(min(max(wait, 1), 3600)):   # re-check at least hourly (clock changes, new time)
        _wake.clear()
        return
    if now() >= t:
        try:
            run()
        except Exception as e:
            LOG.warning("auto-download failed: %s", e)


def start():
    LOG.info("auto-download: next check %s", next_run().strftime("%a %d %b %H:%M %Z"))
    threading.Thread(target=_loop, daemon=True, name="auto").start()
