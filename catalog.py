"""The "latest" list: episodes from a BBC Sounds category page (first N pages).

Category pages are Next.js pages like episode pages: their __NEXT_DATA__ holds
"playable_item" records (same shape as on an episode page). We collect every
playable_item anywhere in that data, so the parser doesn't depend on the page's
module layout. Fetching needs a UK exit (the app runs behind the VPN).
"""
import json, logging, os, re, threading, time
from datetime import datetime, timezone
from urllib.parse import urlencode, urlparse, parse_qsl, urlunparse

import bbcparse, settings

LOG = logging.getLogger("mixmaster")
CACHE = os.path.join(settings.DATA, ".mixmaster", "latest.json")
MAX_AGE = 3600          # refetch the list after an hour
THUMB = "400x400"       # an ichef size that exists
_lock = threading.Lock()


def page_url(base, page):
    u = urlparse(base)
    q = [(k, v) for k, v in parse_qsl(u.query) if k != "page"]
    if page > 1:
        q.append(("page", str(page)))
    return urlunparse(u._replace(query=urlencode(q)))


def _items(o):
    if isinstance(o, dict):
        if o.get("type") == "playable_item" and o.get("urn"):
            yield o
        for v in o.values():
            yield from _items(v)
    elif isinstance(o, list):
        for v in o:
            yield from _items(v)


def parse_listing(html):
    """Episodes (dicts) found in a BBC Sounds page's embedded data, in page order."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise ValueError("No page data found: is this a BBC Sounds page?")
    out, seen = [], set()
    for it in _items(json.loads(m.group(1))):
        pid = it["urn"].rsplit(":", 1)[-1]
        if ":episode:" not in it["urn"] or pid in seen:
            continue
        seen.add(pid)
        t = it.get("titles") or {}
        syn = it.get("synopses") or {}
        # BBC sometimes puts a mix out before it airs: "release" is then the future broadcast date.
        # List it by the day it became available, and note when it airs.
        released = ((it.get("release") or {}).get("date") or "")[:10]
        avail = ((it.get("availability") or {}).get("from") or "")[:10]
        airs = ""
        if avail and released > avail and released > time.strftime("%Y-%m-%d"):
            released, airs = avail, released
        out.append(dict(
            pid=pid,
            show=(it.get("container") or {}).get("title") or t.get("primary") or "",
            brand=(it.get("container") or {}).get("id") or "",
            title=t.get("secondary") or t.get("entity_title") or "",
            synopsis=syn.get("short") or "",
            image=(it.get("image_url") or "").replace("{recipe}", THUMB),
            released=released,
            airs=airs,
            expires=(it.get("availability") or {}).get("to"),
            duration=(it.get("duration") or {}).get("value") or 0,
            url=f"https://www.bbc.co.uk/sounds/play/{pid}",
        ))
    return out


def fetch(force=False, log=LOG.info):
    """Return {"fetched": ts, "source": url, "episodes": [...], "errors": [...]}, cached for an hour."""
    with _lock:
        s = settings.get()
        base, pages = s["latest_url"], int(s["latest_pages"] or 2)
        cached = load_cache()
        if cached and not force and cached.get("source") == base and time.time() - cached["fetched"] < MAX_AGE:
            return cached
        eps, errors, seen = [], [], set()
        for p in range(1, pages + 1):
            url = page_url(base, p)
            try:
                html = bbcparse.http_get(url, tries=4, log=log).decode("utf-8", "replace")
                for e in parse_listing(html):
                    if e["pid"] not in seen:
                        seen.add(e["pid"])
                        eps.append(e)
            except Exception as e:
                errors.append(f"Page {p}: {e}")
                log(f"Latest list page {p} failed: {e}")
        result = dict(fetched=time.time(), source=base, episodes=eps, errors=errors)
        if eps or not cached:
            os.makedirs(os.path.dirname(CACHE), exist_ok=True)
            with open(CACHE, "w", encoding="utf-8") as f:
                json.dump(result, f)
            return result
        cached["errors"] = errors      # keep showing the old list if the refresh failed
        return cached


def load_cache():
    try:
        return json.load(open(CACHE, encoding="utf-8"))
    except Exception:
        return None


def days_left(expires):
    if not expires:
        return None
    try:
        dt = datetime.fromisoformat(expires.replace("Z", "+00:00"))
        return (dt - datetime.now(timezone.utc)).total_seconds() / 86400
    except ValueError:
        return None


# ---------- episodes the admin hid from the request list ----------
HIDDEN = os.path.join(settings.DATA, ".mixmaster", "hidden.json")


def hidden():
    try:
        return set(json.load(open(HIDDEN, encoding="utf-8")))
    except Exception:
        return set()


def set_hidden(pids, hide):
    h = hidden()
    pids = {p for p in pids if bbcparse.PID_RE.fullmatch(str(p))}
    h = (h | pids) if hide else (h - pids)
    os.makedirs(os.path.dirname(HIDDEN), exist_ok=True)
    with open(HIDDEN + ".tmp", "w", encoding="utf-8") as f:
        json.dump(sorted(h)[-5000:], f)
    os.replace(HIDDEN + ".tmp", HIDDEN)
    return h


# ---------- show picker: chosen shows whose episodes are loaded on demand ----------
SHOWS = os.path.join(settings.DATA, ".mixmaster", "shows.json")
BRAND_RE = re.compile(r"(?:/sounds/brand/|^)([a-z][a-z0-9]{7})(?:[/?#\s]|$)")
_brand_cache = {}     # brand -> (fetched, episodes)


def shows():
    """[{"brand", "title"}] in the order the admin gave them."""
    try:
        return json.load(open(SHOWS, encoding="utf-8"))
    except Exception:
        return []


def _save_shows(lst):
    os.makedirs(os.path.dirname(SHOWS), exist_ok=True)
    with open(SHOWS + ".tmp", "w", encoding="utf-8") as f:
        json.dump(lst, f, indent=1)
    os.replace(SHOWS + ".tmp", SHOWS)


def set_shows(text):
    """Takes BBC Sounds show links (or brand ids), one per line. Keeps known names; looks up new ones."""
    old = {s["brand"]: s.get("title", "") for s in shows()}
    brands = []
    for line in str(text or "").splitlines()[:200]:
        m = BRAND_RE.search(line.strip())
        if m and m.group(1) not in brands:
            brands.append(m.group(1))
    _save_shows([dict(brand=b, title=old.get(b, "")) for b in brands])
    missing = [b for b in brands if not old.get(b)]
    if missing:
        threading.Thread(target=_name_shows, args=(missing,), daemon=True).start()
    return len(brands)


_lookup = {"at": 0}


def name_missing():
    """Look up shows that still have no name (in the background, at most every 10 minutes)."""
    missing = [s["brand"] for s in shows() if not s.get("title")]
    if missing and time.time() - _lookup["at"] > 600:
        _lookup["at"] = time.time()
        threading.Thread(target=_name_shows, args=(missing,), daemon=True).start()


def _name_shows(brands):
    for i, b in enumerate(brands):
        if i:
            time.sleep(2)   # go easy on BBC
        try:
            brand_episodes(b)
        except Exception as e:
            LOG.warning("show picker: couldn't read %s: %s", b, e)


def brand_episodes(brand, force=False):
    """Episodes on a show's BBC Sounds page (cached for an hour). Also records the show's name."""
    if not re.fullmatch(r"[a-z][a-z0-9]{7}", brand or "") or brand not in {s["brand"] for s in shows()}:
        raise ValueError("Unknown show")
    hit = _brand_cache.get(brand)
    if hit and not force and time.time() - hit[0] < MAX_AGE:
        return hit[1]
    html = bbcparse.http_get(f"https://www.bbc.co.uk/sounds/brand/{brand}", tries=3).decode("utf-8", "replace")
    # the page title is "BBC Sounds - <show> - Available Episodes"
    m = re.search(r"<title[^>]*>\s*BBC Sounds - (.+?) - Available Episodes\s*</title>", html)
    name = (m and m.group(1).replace("&amp;", "&").replace("&#x27;", "'").replace("&#39;", "'").strip()) or ""
    all_eps = parse_listing(html)
    eps = [e for e in all_eps if e.get("brand") == brand]   # drop "you might also like"
    if not eps and name:   # some shows file episodes under a series id: match by name instead
        eps = [e for e in all_eps if e.get("show") == name]
    name = name or (eps[0]["show"] if eps else "")
    _brand_cache[brand] = (time.time(), eps)
    if name:
        lst = shows()
        for s in lst:
            if s["brand"] == brand and s.get("title") != name:
                s["title"] = name
                _save_shows(lst)
    return eps
