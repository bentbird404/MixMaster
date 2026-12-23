"""Parse a saved BBC Sounds /play/ page into mix metadata + a cue sheet."""
import json, re
from dataclasses import dataclass, field

ART_RECIPE = "1200x1200"   # ichef only serves whitelisted sizes; 1400x1400 is 403, 1200x1200 works (checked 2026-12-03)


@dataclass
class Track:
    start: int          # seconds from start of mix
    performer: str
    title: str
    est: bool = False   # BBC gave no usable start time: this one is worked out by spread()


@dataclass
class Mix:
    episode_pid: str
    version_pid: str
    brand: str          # e.g. "Essential Mix"
    episode_title: str  # e.g. "The Guest Mix: Plump DJs"
    artist: str         # album PERFORMER
    date: str           # YYYY-MM-DD
    duration: int
    synopsis: str
    image_url: str
    comments: str = ""
    tracks: list = field(default_factory=list)

    @property
    def page_url(self):
        return f"https://www.bbc.co.uk/sounds/play/{self.episode_pid}"

    @property
    def media_selector_url(self):
        # Returns the HLS/DASH stream list. UK IPs only.
        return ("https://open.live.bbc.co.uk/mediaselector/6/select/version/2.0/"
                f"mediaset/pc/vpid/{self.version_pid}/format/json")

    @property
    def album_title(self):
        return f"{self.brand} ({self.date})"

    @property
    def mp3_name(self):
        return f"01 {self.brand} ({self.date}).mp3"


def _next_data(html):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise ValueError("No __NEXT_DATA__ block: is this a saved BBC Sounds /play/ page?")
    return json.loads(m.group(1))


def _modules(nd):
    for q in nd["props"]["pageProps"]["dehydratedState"]["queries"]:
        data = (q.get("state") or {}).get("data") or {}
        for mod in data.get("data") or []:
            yield mod


def _artist_from(title):
    # "The Guest Mix: Plump DJs" -> "Plump DJs"; "Maribou State" -> "Maribou State"
    return title.rsplit(":", 1)[-1].strip() if title else ""


def _track_title(t):
    title = (t.get("secondary") or "").strip()
    tert = (t.get("tertiary") or "").strip()
    m = re.match(r"Remix Artist:\s*(.+)", tert)
    if m and m.group(1).lower() not in title.lower():
        title += f" ({m.group(1)} Remix)"
    return title


def spread(starts, end):
    """Give tracks without a time of their own an even share of the gap they sit in.

    starts: seconds in track order, None where unknown. A track that starts at the same second as
    the one before it counts as unknown too. Such a run, plus the timed track before it, is divided
    equally up to the next known start (or `end`, the length of the mix). Unknown tracks before the
    first known one share the time from 0. Returns [(start, estimated)].
    """
    out, i, n = [], 0, len(starts)
    while i < n:
        known = starts[i] is not None
        a = starts[i] if known else 0
        j = i + 1
        while j < n and (starts[j] is None or known and starts[j] == a):
            j += 1
        b = max(a, starts[j] if j < n else int(end or 0))
        out += [(a + (b - a) * k // (j - i), not known or k > 0) for k in range(j - i)]
        i = j
    return out


def _in_order(segs):
    """[(start or None, segment)]: timed ones by start; one without a time stays after the track BBC lists it after."""
    keyed, last = [], -1
    for s in segs:
        start = (s.get("offset") or {}).get("start")
        if start is not None:
            start = last = int(start)
        keyed.append((last, start, s))
    keyed.sort(key=lambda k: k[0])   # stable
    return [(start, s) for _, start, s in keyed]


def parse(html, intro_label="Intro"):
    nd = _next_data(html)
    mods = {m.get("id"): m for m in _modules(nd)}
    play = (mods.get("aod_play_area") or {}).get("data") or []
    if not play:
        raise ValueError("No player module found in the page")
    ep = play[0]
    titles = ep.get("titles") or {}
    brand = (ep.get("container") or {}).get("title") or titles.get("primary") or ""
    secondary = titles.get("secondary") or ""
    date = ((ep.get("release") or {}).get("date") or "")[:10]
    img = (ep.get("image_url") or "").replace("{recipe}", ART_RECIPE)
    mix = Mix(
        episode_pid=ep.get("urn", "").rsplit(":", 1)[-1],
        version_pid=ep.get("id", ""),
        brand=brand,
        episode_title=secondary,
        artist=_artist_from(secondary) or brand,
        date=date,
        duration=(ep.get("duration") or {}).get("value") or 0,
        synopsis=(ep.get("synopses") or {}).get("short") or "",
        comments=((ep.get("synopses") or {}).get("medium") or (ep.get("synopses") or {}).get("short") or "").strip(),
        image_url=img,
    )
    segs = _in_order([s for s in (mods.get("aod_tracks") or {}).get("data") or []
                      if s.get("segment_type") == "music"])
    if segs and (segs[0][0] or 0) > 0 and intro_label:
        mix.tracks.append(Track(0, brand, intro_label))
    times = spread([start for start, _ in segs], mix.duration)
    for (_, s), (start, est) in zip(segs, times):
        t = s.get("titles") or {}
        mix.tracks.append(Track(start, (t.get("primary") or "").strip(), _track_title(t), est))
    return mix


def _q(s):
    return '"' + s.replace('"', "'") + '"'


def cue_time(sec):
    whole = int(sec)
    return f"{whole // 60:02d}:{whole % 60:02d}:{min(74, round((sec - whole) * 75)):02d}"   # minutes run past 60 (common cue-sheet convention for long mixes)


def to_cue(mix):
    out = [f"PERFORMER {_q(mix.artist)}", f"TITLE {_q(mix.album_title)}",
           f"FILE {_q(mix.mp3_name)} MP3"]
    for i, t in enumerate(mix.tracks, 1):
        out += [f"  TRACK {i:02d} AUDIO", f"    PERFORMER {_q(t.performer)}",
                f"    TITLE {_q(t.title)}", f"    INDEX 01 {cue_time(t.start)}"]
    return "\n".join(out) + "\n"


def from_cue(mix, cue_text):
    """Apply an edited cue sheet back onto a Mix (album fields + tracks)."""
    tracks, cur = [], None
    for line in cue_text.splitlines():
        line = line.strip()
        m = re.match(r'(PERFORMER|TITLE)\s+"?(.*?)"?$', line)
        if m:
            key, val = m.groups()
            if cur is None:
                if key == "PERFORMER":
                    mix.artist = val
                else:
                    mt = re.fullmatch(r"(.*?)\s*\((\d{4}-\d{2}-\d{2})\)", val)       # "Show (date)"
                    mo = re.fullmatch(r"\((\d{4}-\d{2}-\d{2})\)\s*(.*)", val)       # older "(date) Show"
                    if mt:
                        mix.brand, mix.date = mt.groups()
                    elif mo:
                        mix.date, mix.brand = mo.groups()
            else:
                cur["performer" if key == "PERFORMER" else "title"] = val
        elif line.startswith("TRACK"):
            cur = {"performer": "", "title": ""}
            tracks.append(cur)
        elif line.startswith("INDEX 01") and cur is not None:
            mm, ss, _ff = line.split()[2].split(":")
            cur["start"] = int(mm) * 60 + int(ss)
    mix.tracks = [Track(t["start"], t["performer"], t["title"]) for t in tracks if "start" in t]
    return mix


UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def http_get(url, timeout=30, tries=6, log=print, ua=None):
    """GET with retry + exponential backoff (2,4,8,16,32s): the VPN can drop for ~30s
    while the watchdog switches servers. 4xx other than 403/429 fails at once."""
    import time, urllib.request, urllib.error
    delay = 2
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua or UA})
            return urllib.request.urlopen(req, timeout=timeout).read()
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code not in (403, 429) or attempt == tries:
                raise
            err = e
        except Exception as e:  # URLError, timeouts, resets
            if attempt == tries:
                raise
            err = e
        log(f"Network error ({err}); retry {attempt}/{tries - 1} in {delay}s")
        time.sleep(delay)
        delay *= 2


PID_RE = re.compile(r"[bcdfghjklmnpqrstvwxyz][0-9bcdfghjklmnpqrstvwxyz]{7}")   # BBC programme ids
BBC_HOSTS = {"www.bbc.co.uk", "bbc.co.uk", "www.bbc.com", "bbc.com"}


def episode_pid(text):
    """The episode id from a pasted BBC Sounds link or a bare id, or None.

    Only https?://(www.)bbc.co.uk|bbc.com/sounds/play/<id> is accepted, with no
    credentials or port. Nothing else from the text is ever used: the app only
    requests URLs it builds itself from the id.
    """
    from urllib.parse import urlsplit
    t = str(text or "").strip()
    if not t or len(t) > 300 or any(ord(c) < 33 or ord(c) == 127 for c in t):
        return None
    if PID_RE.fullmatch(t):
        return t
    try:
        u = urlsplit(t if "://" in t else "https://" + t)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or u.username or u.password or port or host not in BBC_HOSTS:
        return None
    m = re.fullmatch(r"/sounds/play/([0-9a-z]{8})/?", u.path)
    return m.group(1) if m and PID_RE.fullmatch(m.group(1)) else None


def fetch_page(pid_or_url, log=print):
    """Direct mode: needs the server's traffic to exit in the UK."""
    pid = episode_pid(pid_or_url)
    if not pid:
        raise ValueError("Use a BBC Sounds episode link like https://www.bbc.co.uk/sounds/play/m0034bt8")
    return http_get(f"https://www.bbc.co.uk/sounds/play/{pid}", log=log).decode("utf-8")


def _refusal(result):
    """Plain words for media selector refusals."""
    if result == "geolocation":
        return "BBC thinks this server is outside the UK. Check the VPN is connected to a UK server."
    if result in ("selectionunavailable", "notfound"):
        return "BBC no longer offers this episode (it has probably expired), so it can't be downloaded."
    return f"BBC refused the download ({result}). Is traffic going through the UK VPN?"


def stream_url(version_pid, log=print):
    """Ask BBC media selector for the HLS stream (UK only). Returns the best https HLS href.
    The signed link is valid ~6h, so call this right before downloading."""
    url = ("https://open.live.bbc.co.uk/mediaselector/6/select/version/2.0/"
           f"mediaset/pc/vpid/{version_pid}/format/json")
    import urllib.error
    try:
        j = json.loads(http_get(url, tries=3, log=log))
    except urllib.error.HTTPError as e:   # it answers 403/404 with a JSON reason
        try:
            j = json.loads(e.read())
        except Exception:
            raise e
    if "media" not in j:
        raise RuntimeError(_refusal(j.get("result")))
    best = max(j["media"], key=lambda m: int(m.get("bitrate") or 0))
    conns = [c for c in best["connection"] if c["protocol"] == "https" and c["transferFormat"] == "hls"]
    conns.sort(key=lambda c: int(c.get("priority") or 99))
    return conns[0]["href"]


if __name__ == "__main__":
    import sys
    m = parse(open(sys.argv[1], encoding="utf-8").read())
    print(to_cue(m))
