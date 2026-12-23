"""Private podcast feeds: each show (and all mixes) as an RSS feed for Apple Podcasts, Overcast etc.

Podcast apps can't log in, so each user gets a secret token that goes in the feed's
URL (DATA/.mixmaster/feeds.json, {user: token}). A user can reset it on their
Account page, which stops every feed link they've given out. A token stops working
when its user is turned off or removed.

Episodes carry chapter markers from the tracklist, so tracks can be skipped in the
car: embedded in the audio (Apple Podcasts, Overcast and most apps read those) and
as a Podcasting 2.0 chapters file. The chaptered copy (podcast.m4a, or podcast.mp3
for an uploaded mp3) sits next to the mix's audio in its work folder. It's a remux
(no re-encode), made in the background the first time a feed lists the mix, and
made again when its tracks, title or art change. Until it's ready the feed serves
the plain audio.
"""
import hashlib, html, json, logging, os, queue, re, secrets, subprocess, threading, time
from datetime import datetime, timezone
from email.utils import format_datetime

import jobs, settings, splitter

LOG = logging.getLogger("mixmaster")
PATH = os.path.join(settings.DATA, ".mixmaster", "feeds.json")
_lock = threading.Lock()


# ---------- tokens ----------

def _load():
    try:
        return json.load(open(PATH, encoding="utf-8"))
    except Exception:
        return {}


def _save(d):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, PATH)


def token_for(user, reset=False):
    with _lock:
        d = _load()
        if reset or not d.get(user):
            d[user] = secrets.token_urlsafe(24)
            _save(d)
        return d[user]


def user_for(token):
    """The user a feed token belongs to, or None."""
    if not token or len(token) > 64:
        return None
    for u, t in _load().items():
        if secrets.compare_digest(t, token):
            return u
    return None


def drop(user):
    with _lock:
        d = _load()
        if d.pop(user, None):
            _save(d)


# ---------- shows ----------

def show_of(job):
    """The BBC show a mix belongs to (the same name favourites use)."""
    m = job["mix"]
    return m.get("brand") or re.sub(r"\s*\(\d{4}-\d\d-\d\d\)$", "", m.get("album") or "") or ""


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:80] or "show"


def ready(lib=None):
    """Finished mixes with audio, newest released first."""
    lib = jobs.library() if lib is None else lib
    out = [j for j in lib if j["process"]["state"] == "done" and j["audio"]["state"] == "ready"
           and jobs.audio_path(j) and os.path.exists(jobs.audio_path(j))]
    return sorted(out, key=lambda j: (j["mix"].get("date") or "", j["created"]), reverse=True)


# ---------- chapters ----------

def _tracks(job):
    dur = jobs.duration(job) or 0
    ts = sorted((t for t in job["tracks"] if int(t.get("start") or 0) < (dur or 1e9)), key=lambda t: int(t.get("start") or 0))
    if ts and int(ts[0].get("start") or 0) > 0:   # something before the first track: call it the intro
        ts = [dict(artist=job["mix"].get("artist") or "", title="Intro", start=0)] + ts
    return ts, dur


def chapter_title(t):
    a, b = (t.get("artist") or "").strip(), (t.get("title") or "").strip()
    return f"{a} – {b}" if a and b else (a or b or "Track")


def chapters_json(job):
    ts, _ = _tracks(job)
    return dict(version="1.2.0", chapters=[dict(startTime=int(t.get("start") or 0), title=chapter_title(t)) for t in ts])


def _ffmeta(job):
    ts, dur = _tracks(job)
    esc = lambda s: re.sub(r"([=;#\\\n])", r"\\\1", s)
    out = [";FFMETADATA1"]
    for i, t in enumerate(ts):
        start = int(t.get("start") or 0)
        end = int(ts[i + 1].get("start") or 0) if i + 1 < len(ts) else int(dur or start + 1)
        if end <= start:
            continue
        out += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={start * 1000}", f"END={end * 1000}", f"title={esc(chapter_title(t))}"]
    return "\n".join(out) + "\n"


def _stamp(job):
    art = jobs.art_path(job)
    key = json.dumps([job["tracks"], job["mix"], job["audio"].get("file"), art and os.path.getmtime(art)], sort_keys=True)
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def _paths(job):
    ext = ".mp3" if (job["audio"].get("file") or "").lower().endswith(".mp3") else ".m4a"
    d = jobs.wdir(job["id"])
    return os.path.join(d, "podcast" + ext), os.path.join(d, "podcast.json")


def chaptered(job):
    """The chaptered copy if it's up to date, else None."""
    p, meta = _paths(job)
    try:
        return p if os.path.exists(p) and json.load(open(meta)).get("stamp") == _stamp(job) else None
    except Exception:
        return None


def enclosure(job):
    """(path, mimetype) to serve for an episode: the chaptered copy, or the plain audio until that's made."""
    p = chaptered(job) or (_paths(job)[0] if os.path.exists(_paths(job)[0]) else None) or jobs.audio_path(job)
    return p, ("audio/mpeg" if p.lower().endswith(".mp3") else "audio/x-m4a")


def build(job):
    """Remux the mix's audio with chapters and tags. No re-encode: takes seconds."""
    src = jobs.audio_path(job)
    p, meta = _paths(job)
    if not src or not os.path.exists(src):
        return False
    stamp = _stamp(job)
    tmp_meta, part = p + ".ffmeta", p + ".part" + os.path.splitext(p)[1]
    with open(tmp_meta, "w", encoding="utf-8") as f:
        f.write(_ffmeta(job))
    args = ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-i", src, "-i", tmp_meta,
            "-map", "0:a", "-map_metadata", "0", "-map_chapters", "1", "-c", "copy"]
    args += ["-id3v2_version", "3"] if p.endswith(".mp3") else ["-movflags", "+faststart"]
    try:
        r = subprocess.run(args + [part], capture_output=True, text=True, timeout=900)
        if r.returncode:
            raise RuntimeError(r.stderr.strip()[-300:])
        art = jobs.art_path(job)
        m = job["mix"]
        splitter.tag_file(part, dict(album=show_of(job) or m.get("album", ""), artist=m.get("artist", ""),
                                     year=m.get("year"), genre=m.get("genre"), comments=m.get("comments")),
                          dict(no=1, artist=m.get("artist", ""), title=episode_title(job)),
                          open(art, "rb").read() if art else None)
        os.replace(part, p)
        with open(meta, "w") as f:
            json.dump(dict(stamp=stamp, made=time.time()), f)
        LOG.info("podcast: chapters added to %s (%d)", m.get("album"), len(_tracks(job)[0]))
        return True
    except Exception as e:
        LOG.warning("podcast: couldn't add chapters to %s: %s", job["mix"].get("album"), e)
        return False
    finally:
        for x in (tmp_meta, part):
            if os.path.exists(x):
                os.remove(x)


_q, _queued = queue.Queue(), set()


def _worker():
    while True:
        jid = _q.get()
        try:
            job = jobs.get(jid)
            if job and not chaptered(job):
                build(job)
        finally:
            _queued.discard(jid)
            time.sleep(1)


threading.Thread(target=_worker, daemon=True, name="podcast-chapters").start()


def ensure(lst):
    """Queue chaptered copies for these mixes (one at a time, in the background)."""
    for j in lst:
        if j["id"] not in _queued and not chaptered(j):
            _queued.add(j["id"])
            _q.put(j["id"])


# ---------- the feed ----------

def episode_title(job):
    m = job["mix"]
    return (jobs.episode_name(job) or show_of(job) or "Mix") + (f" ({m['date']})" if m.get("date") else "")


def _pubdate(job):
    d = job["mix"].get("date") or ""
    if len(d) == 4:   # only the year is known (mix CDs): don't date it the day it was imported
        d += "-01-01"
    try:
        dt = datetime.strptime(d, "%Y-%m-%d").replace(hour=12, tzinfo=timezone.utc)
    except ValueError:
        dt = datetime.fromtimestamp(job["created"], timezone.utc)
    return format_datetime(dt)


def _hms(sec):
    sec = int(sec or 0)
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def _notes(job):
    """Show notes: the BBC description, then the tracklist with times (apps make those tappable)."""
    e = html.escape
    m = job["mix"]
    parts = []
    if m.get("comments"):
        parts.append(f"<p>{e(' '.join(m['comments'].split()))}</p>")
    ts, _ = _tracks(job)
    if ts:
        parts.append("<p>" + "<br>\n".join(f"{_hms(t.get('start'))} {e(chapter_title(t))}" for t in ts) + "</p>")
    return "\n".join(parts)


def _cdata(s):
    return "<![CDATA[" + s.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def rss(title, description, lst, base, token, feed_url, image_url="", all_shows=False):
    """RSS 2.0 with iTunes and Podcasting 2.0 tags. base: https://host (no trailing slash)."""
    e = lambda s: html.escape(str(s or ""), quote=True)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" '
           'xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:atom="http://www.w3.org/2005/Atom" '
           'xmlns:podcast="https://podcastindex.org/namespace/1.0">', "<channel>",
           f"<title>{e(title)}</title>", f"<link>{e(base)}/</link>",
           f'<atom:link href="{e(feed_url)}" rel="self" type="application/rss+xml"/>',
           f"<description>{e(description)}</description>", f"<itunes:summary>{e(description)}</itunes:summary>",
           "<language>en-gb</language>", "<itunes:author>Mixmaster</itunes:author>",
           "<itunes:type>episodic</itunes:type>", "<itunes:explicit>false</itunes:explicit>",
           "<itunes:block>Yes</itunes:block>", "<podcast:locked>yes</podcast:locked>",
           '<itunes:category text="Music"/>', "<ttl>60</ttl>"]
    if image_url:
        out += [f'<itunes:image href="{e(image_url)}"/>',
                f"<image><url>{e(image_url)}</url><title>{e(title)}</title><link>{e(base)}/</link></image>"]
    for j in lst:
        p, mime = enclosure(j)
        ep = f"{base}/podcast/{token}/ep/{j['id']}"
        name = (show_of(j) + ": " if all_shows and show_of(j) else "") + episode_title(j)
        notes = _notes(j)
        pid = j["source"].get("episode_pid") or j["id"]
        out += ["<item>", f"<title>{e(name)}</title>", f"<itunes:title>{e(name)}</itunes:title>",
                f"<itunes:author>{e(j['mix'].get('artist') or show_of(j))}</itunes:author>",
                f'<guid isPermaLink="false">mixmaster:{e(pid)}</guid>', f"<pubDate>{_pubdate(j)}</pubDate>",
                f'<enclosure url="{e(ep)}{os.path.splitext(p)[1]}" length="{os.path.getsize(p)}" type="{mime}"/>',
                f"<itunes:duration>{int(jobs.duration(j) or 0)}</itunes:duration>",
                f"<description>{_cdata(notes)}</description>", f"<content:encoded>{_cdata(notes)}</content:encoded>",
                "<itunes:episodeType>full</itunes:episodeType>", f"<link>{e(base)}/job/{j['id']}/listen</link>"]
        if jobs.art_path(j):
            out.append(f'<itunes:image href="{e(ep)}.jpg"/>')
        if j["tracks"]:
            out.append(f'<podcast:chapters url="{e(ep)}.chapters.json" type="application/json+chapters"/>')
        out.append("</item>")
    out += ["</channel>", "</rss>"]
    return "\n".join(out) + "\n"
