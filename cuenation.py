"""Fill in imported Essential Mixes from CueNation's cue sheets (cuenation.com).

CueNation lists every Essential Mix cue it has on one page. That page is read once a week, and then
the tracklist page of each mix that needs one, a few seconds apart. (Its .cue downloads are only for
visitors clicking through on the site, so they're left alone; the page shows the same tracks and times.) A cue is only used when both the
broadcast date and the artist match, and it fits the audio:
  - no tracklist: the cue's tracks and times are used
  - a tracklist with times missing: its own names stay, and only missing times are filled in, and
    only if most of its tracks are in the cue. Times that are known (or were set by hand) never
    change; they're used to correct for a recording that starts earlier or later than the cue's
Mixes filled in like this still wait for the admin, because recordings start at different moments.
"""
import html, json, logging, os, re, statistics, threading, time
from datetime import date as Date
from urllib.parse import quote_plus, unquote_plus

import bbcparse, importer, jobs, settings

LOG = logging.getLogger("mixmaster")
SITE = "https://cuenation.com/"
UA = "Mixmaster (self-hosted mix library)"
CACHE = os.path.join(settings.DATA, ".mixmaster", "cuenation.json")
WEEK = 7 * 86400
GAP = 5              # seconds between requests
_lock = threading.Lock()
_last = [0.0]
_pause = [0.0]       # after a failure, leave the site alone until then


def _get(path):
    wait = _last[0] + GAP - time.time()
    if wait > 0:
        time.sleep(wait)
    try:
        return bbcparse.http_get(SITE + path, tries=2, log=LOG.info, ua=UA)
    finally:
        _last[0] = time.time()


# ---------- the list of cues ----------

def _all_dates(s):
    out = []
    while True:
        d, _, s = importer._dates(s)
        if not d:
            return out
        out.append(d)


def parse_index(page):
    """[{file, text, dates}] from the Essential Mix page."""
    found = {}
    for m in re.finditer(r'<a\b[^>]*?href\s*=\s*["\']([^"\']*filename=[^"\']+)["\'][^>]*>(.*?)</a>', page, re.S | re.I):
        href = html.unescape(m[1])
        q = re.search(r"[?&]filename=([^&#]+)", href)
        if "folder=essentialmix" not in href or not q:
            continue
        name = unquote_plus(q[1])
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", m[2])).split())
        found.setdefault(name, []).append(text)
    return [dict(file=f, text=" ".join(t for t in dict.fromkeys(ts) if t),
                 dates=sorted(set(_all_dates(os.path.splitext(f)[0]) + [d for t in ts for d in _all_dates(t)]))) for f, ts in found.items()]


def index():
    try:
        c = json.load(open(CACHE, encoding="utf-8"))
    except Exception:
        c = None
    if c and time.time() - c["at"] < WEEK:
        return c["cues"]
    try:
        cues = parse_index(_get("?page=cues&folder=essentialmix").decode("utf-8", "replace"))
        if not cues:
            raise RuntimeError("CueNation's list couldn't be read (has the page changed?)")
    except Exception:
        if c:
            return c["cues"]     # an old list is better than none
        raise
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    with open(CACHE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(dict(at=time.time(), cues=cues), f)
    os.replace(CACHE + ".tmp", CACHE)
    LOG.info("cuenation: %d Essential Mix cues listed", len(cues))
    return cues


# ---------- matching ----------

STOP = {"the", "and", "dj", "vs", "feat", "ft", "with", "b2b", "live", "essential", "mix", "radio", "1", "bbc", "remix", "original", "edit", "version", "a", "of"}


def _words(s):
    return set(importer._norm(s).split()) - STOP


def candidates(mix, cues):
    """Cues for this mix, best first: the same date (or a day either side: it airs around midnight) and artist."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", mix.get("date") or ""):
        return []
    day, who = Date.fromisoformat(mix["date"]), _words(mix.get("artist"))
    out = []
    for c in cues:
        off = min((abs((Date.fromisoformat(d) - day).days) for d in c["dates"]), default=99)
        have = _words(c["file"] + " " + c["text"])
        joined = importer._norm(c["file"] + " " + c["text"]).replace(" ", "")
        hit = {w for w in who if w in have or len(w) > 4 and w in joined}     # "MaribouState" counts
        if off <= 1 and who and len(hit) * 2 >= len(who):
            out.append((off, "classic" in (c["file"] + c["text"]).lower(), -len(hit), c))
    return [c for *_, c in sorted(out, key=lambda x: x[:3])]


def _same(a, b):
    """The same track, allowing for spelling and extra words."""
    ta, tb = _words(a["title"]), _words(b["title"])
    aa, ab = _words(a["artist"]), _words(b["artist"])
    if not ta or not tb:
        return False
    title = len(ta & tb) / min(len(ta), len(tb))
    return title >= .6 and (bool(aa & ab) or not aa or not ab) or title == 1 and len(ta) > 1


def _align(mine, theirs):
    """{index in mine: index in theirs}: the longest run of matches in the same order."""
    n, m = len(mine), len(theirs)
    best = [[0] * (m + 1) for _ in range(n + 1)]
    same = [[_same(a, b) for b in theirs] for a in mine]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            best[i][j] = max(best[i + 1][j], best[i][j + 1], best[i + 1][j + 1] + 1 if same[i][j] else 0)
    out, i, j = {}, 0, 0
    while i < n and j < m:
        if same[i][j] and best[i][j] == best[i + 1][j + 1] + 1:
            out[i] = j
            i, j = i + 1, j + 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def page_tracks(page):
    """(tracks, length in seconds or None) from a cue's tracklist page."""
    cell = lambda row, cls: next((" ".join(html.unescape(re.sub(r"<[^>]+>", "", m)).split())
                                  for m in re.findall(rf'<td class="{cls}\b[^"]*">(.*?)</td>', row, re.S)), "")
    out = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.S):
        t, name = re.fullmatch(r"\[?(\d+(?::\d\d){1,2})\]?", cell(row, "timeindex")), cell(row, "performertitle")
        if t and name:
            artist, _, title = name.partition(" - ")
            out.append(dict(artist=artist.strip() if title else "", title=(title or artist).strip(), start=importer._clock(t[1])))
    n = re.search(r"Length:\s*(?:</b>)?\s*(\d+(?::\d\d){1,2})", page)
    return out, importer._clock(n[1]) if n else None


def fit(ts, length, total):
    """The tracks if they can belong to audio of this length (without any that start after it ends), else None."""
    starts = [t["start"] for t in ts]
    if starts != sorted(starts) or length and abs(length - total) > max(300, total * .08):
        return None
    keep = [t for t in ts if t["start"] < total]
    if len(keep) < 3 or len(ts) - len(keep) > (2 if length else 0) or keep[-1]["start"] < total * .6:
        return None
    return keep


def fill(tracks, theirs, total):
    """tracks with their estimated starts replaced by the cue's times. None if it's not the same tracklist."""
    pairs = _align(tracks, theirs)
    real = [i for i, t in enumerate(tracks) if importer._norm(t["title"]) not in ("intro", "id", "")]
    if len(pairs) < 3 or len(pairs) < len(real) * .6:
        return None
    # a time that is known tells how far this recording is from the cue's
    known = [tracks[i]["start"] - theirs[j]["start"] for i, j in pairs.items() if i and not tracks[i].get("est")]
    shift = statistics.median(known) if known else 0
    out = [dict(t) for t in tracks]
    n = 0
    for i, j in pairs.items():
        s = round(theirs[j]["start"] + shift, 3)
        before = [t["start"] for t in out[:i] if not t.get("est")]
        after = [t["start"] for t in out[i + 1:] if not t.get("est")]
        if not out[i].get("est") or s <= max(before, default=0) or s >= min(after, default=total):
            continue
        out[i]["start"] = int(s) if s == int(s) else s
        del out[i]["est"]
        n += 1
    if not n:
        return None
    times = bbcparse.spread([None if t.get("est") else int(t["start"]) for t in out], total)
    for t, (s, _) in zip(out, times):
        if t.get("est"):
            t["start"] = s
    return out


# ---------- filling in a mix ----------

def wants(job):
    """What an imported mix lacks: "tracks", "times" or None. Never one that's finished, or typed in by hand."""
    im = job.get("import")
    if not im or im.get("pending") or job["process"]["state"] in ("done", "waiting", "running") \
            or "essential mix" not in importer._norm(job["mix"].get("brand")):
        return None
    if any(importer.NO_LIST in r for r in im["review"]):
        return "tracks" if job["tracks"] == job["orig"]["tracks"] else None
    return "times" if any(t.get("est") for t in job["tracks"]) else None


def look_up(job):
    """Try to fill in one mix. Returns a sentence saying what happened. Raises if the site can't be reached."""
    need = wants(job)
    if not need:
        return "Nothing to fill in"
    total = jobs.duration(job) or 0
    seen = [dict(t) for t in job["tracks"]]
    msg = "CueNation has no cue for this artist and date"
    for c in candidates(job["mix"], index())[:3]:
        theirs, length = page_tracks(_get(f"?page=tracklist&folder=essentialmix&filename={quote_plus(c['file'])}").decode("utf-8", "replace"))
        if not theirs:
            raise RuntimeError("CueNation's tracklist page couldn't be read (has it changed?)")
        theirs = fit(theirs, length, total)
        if not theirs:
            msg = "CueNation has a cue, but it doesn't fit the length of this recording"
            continue
        if need == "tracks":
            new = [dict(t) for t in theirs]
            if new[0]["start"] >= 1:
                new.insert(0, dict(artist=job["mix"]["brand"], title="Intro", start=0))
        else:
            new = fill(job["tracks"], theirs, total)
            if not new:
                msg = "CueNation has a cue, but its tracks don't match this tracklist"
                continue
        with _lock:
            if job["tracks"] != seen or wants(job) != need:
                return "It was edited in the meantime, so nothing was changed"
            untouched = job["tracks"] == job["orig"]["tracks"]
            job["tracks"] = new
            if untouched:      # Revert goes back to these, not to the gaps
                job["orig"]["tracks"] = [dict(t) for t in new]
            left = sum(bool(t.get("est")) for t in new)
            im = job["import"]
            im["review"] = [r for r in im["review"] if importer.NO_LIST not in r and importer.SPACED not in r]
            im["review"].insert(0, ("The tracks and times are" if need == "tracks" else "The times are") + " from CueNation. Recordings can start at different moments, "
                                "so play a few tracks to check they line up, then press Go")
            if left:
                im["review"].insert(1, f"{left} of the {len(new)} tracks still have no known start time, so they're {importer.SPACED}")
            im["cuenation"] = dict(state="found", file=c["file"], at=time.time())
            im["ready"] = len(im["review"]) == 1
            jobs.save(job)
        msg = f"Filled in from CueNation: {len(new)} tracks" + (f", {left} still without a time" if left else "")
        LOG.info("cuenation: %s · %s: %s", job["mix"]["artist"], job["mix"]["album"], msg)
        return msg
    job["import"]["cuenation"] = dict(state="none", why=msg, at=time.time())
    jobs.save(job)
    LOG.info("cuenation: %s · %s: %s", job["mix"]["artist"], job["mix"]["album"], msg)
    return msg


def _pass():
    if time.time() < _pause[0]:
        return
    for job in list(jobs.JOBS.values()):
        im = job.get("import")
        if not im or im.get("cuenation") or not wants(job) or len(job["mix"].get("date") or "") != 10:
            continue
        try:
            look_up(job)
        except Exception as e:
            _pause[0] = time.time() + 3600
            LOG.warning("cuenation: can't look mixes up, trying again in an hour: %s", e)
            return


def _loop():
    while True:
        time.sleep(30)
        try:
            _pass()
        except Exception:     # never let the worker die
            LOG.exception("cuenation: worker error; carrying on")


def start():
    threading.Thread(target=_loop, daemon=True, name="cuenation").start()
