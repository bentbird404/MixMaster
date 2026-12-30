"""Drop folder: old mixes copied into <MIXES_DIR>/import are added to the library.

Each folder (or loose audio file, with files of the same name beside it) is one mix:
  - a mix with a .cue file, or a text tracklist where every track has a time: split straight away
  - a mix with a tracklist without (all the) times, or without one: added, but left for the
    admin to finish in Advanced mode. Unknown start times are spaced evenly (bbcparse.spread)
  - a mix that is already split into tracks: joined (no re-encode when the files match) so it
    plays as one mix, and its own track files are kept instead of being cut again
A folder of mixes is a show, and its name is the show's name: import/<Show>/<mix>. That's how a series
of mixes is kept together. Other mixes go under the show their name mentions, or else under Mix CDs.
A mix with a full date is a broadcast and is named "Show (date)", like the ones from BBC; without one
it's a release and keeps its title. Each disc of a release is its own mix; parts of a broadcast are joined.

The originals are never changed. They're copied into the library, then moved to import/imported.
The folder is on a network share as often as not, so it's polled, and a mix is only touched once
nothing in it has changed for QUIET seconds.
"""
import json, logging, os, re, shutil, subprocess, threading, time
from datetime import date as Date

import bbcparse, catalog, jobs, settings

LOG = logging.getLogger("mixmaster")
ROOT = os.path.join(settings.DATA, "import")
DONE = os.path.join(ROOT, "imported")
CDS = os.path.join(ROOT, jobs.CD_SHOW)
COVERS = os.path.join(ROOT, "Covers")     # artwork.py takes covers from here; they stay where they are
EVERY, QUIET = 30, 60     # seconds
LONG = 20 * 60            # an audio file at least this long is a mix (or a part of one), not a track

AUDIO = {".mp3", ".m4a", ".m4b", ".mp4", ".aac", ".flac", ".wav", ".aif", ".aiff", ".ogg", ".opus", ".wma", ".ape", ".wv"}
TEXT = {".txt", ".nfo", ".rtf", ".md", ".text"}
IMAGE = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
PART = r"(?:cd|disc|disk|part|pt|side|hour)[\W_]*(\d{1,2}|[ab]|one|two|three)"
PART_DIR = re.compile(rf"^(?:.*[\W_])?{PART}(?![a-z0-9])", re.I)
SPLIT_DIR = re.compile(r"^(split|tracks?|individual|separate|mp3s?|flac)$", re.I)
PART_NAME = re.compile(rf"[\W_]*(?<![a-z]){PART}(?![a-z0-9])\W*", re.I)
VARIOUS = {"", "va", "various", "various artists", "unknown artist", "unknown"}

STATUS = dict(items=[], checked=None, error=None)   # for the Maintenance page
_held = {}      # item key -> (signature, why it can't be imported)
_seen = {}      # item key -> (signature, first seen like this)
_probes = {}    # (path, size, mtime) -> probe()
_wake = threading.Event()


NO_LIST = "There's no tracklist"      # review notes that cuenation.py can clear
SPACED = "spaced evenly"


class Hold(Exception):
    """This can't be imported as it is. The message says why."""


# ---------- reading files ----------

def _ext(p):
    return os.path.splitext(p)[1].lower()


def _stem(p):
    return os.path.splitext(os.path.basename(p))[0]


def _norm(s):
    return " ".join(re.findall(r"[^\W_]+", str(s or "").lower().replace("'", "").replace("’", "")))


def _natural(s):
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", s.lower()) if x]


def read_text(path):
    return decode(open(path, "rb").read(512 * 1024))


def decode(data):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        t = data.decode("utf-16", "replace")
    else:
        try:
            t = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            t = data.decode("cp1252", "replace")
    if t.startswith("{\\rtf"):   # TextEdit's default format
        t = re.sub(r"\{\\\*?\\?(fonttbl|colortbl|expandedcolortbl|stylesheet|info)(?:[^{}]|\{[^{}]*\})*\}", "", t)
        t = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes([int(m[1], 16)]).decode("cp1252", "replace"), t)
        t = re.sub(r"\\u(-?\d+) ?\??", lambda m: chr(int(m[1]) % 65536), t)
        t = re.sub(r"\\(par|line)\b ?|\\\n", "\n", t)
        t = re.sub(r"\\tab\b ?", "\t", t)
        t = re.sub(r"\\[a-zA-Z]+-?\d* ?|\\\*|[{}]", "", t)
    return t.replace("\r\n", "\n").replace("\r", "\n")


def probe(path):
    """duration, codec, rate, channels, tags (lower-case names), art (has a picture)."""
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime)
    if key in _probes:
        return _probes[key]
    r = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path],
                       capture_output=True, text=True, timeout=120)
    try:
        j = json.loads(r.stdout or "{}")
    except ValueError:
        j = {}
    a = next((s for s in j.get("streams", []) if s.get("codec_type") == "audio"), None)
    f = j.get("format") or {}
    out = None
    if a:
        tags = {k.lower(): str(v).strip() for d in (a.get("tags") or {}, f.get("tags") or {}) for k, v in d.items()}
        out = dict(duration=float(f.get("duration") or a.get("duration") or 0), codec=a.get("codec_name"),
                   rate=a.get("sample_rate"), channels=a.get("channels"), tags=tags,
                   art=any(s.get("codec_type") == "video" for s in j["streams"]))
    if len(_probes) > 5000:
        _probes.clear()
    _probes[key] = out
    return out


def _exact(path, p):
    """Duration by counting frames: header durations of old VBR mp3s are guesses, and errors would add up."""
    size = {"mp3": 1152 if int(p["rate"] or 44100) >= 32000 else 576, "aac": 1024}.get(p["codec"])
    if not size:
        return p["duration"]
    try:
        n = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-count_packets", "-show_entries",
                            "stream=nb_read_packets", "-of", "default=nw=1:nk=1", path],
                           capture_output=True, text=True, timeout=300).stdout.split()[0]
        return int(n) * size / int(p["rate"])
    except Exception:
        return p["duration"]


# ---------- cue files ----------

def parse_cue(text):
    """{title, performer, genre, date, comment, files: [{name, tracks: [{artist, title, start}]}]}"""
    cue = dict(title="", performer="", genre="", date="", comment="", files=[])
    cur = None
    for line in text.splitlines():
        m = re.match(r'\s*(REM\s+(?:GENRE|DATE|COMMENT)|PERFORMER|TITLE|FILE|TRACK|INDEX)\s+(.*?)\s*$', line, re.I)
        if not m:
            continue
        key, val = m[1].upper(), m[2]
        if key == "FILE":
            q = re.match(r'"(.*)"|(.*?)(?:\s+(?:MP3|WAVE|AIFF|BINARY|MP4|FLAC|AAC|M4A))?$', val, re.I)
            cue["files"].append(dict(name=(q[1] if q[1] is not None else q[2]).replace("\\", "/").rsplit("/", 1)[-1], tracks=[]))
            continue
        if key == "TRACK":
            cur = dict(artist="", title="", start=None)
            if not cue["files"]:
                cue["files"].append(dict(name="", tracks=[]))
            cue["files"][-1]["tracks"].append(cur)
            continue
        if key == "INDEX":
            t = re.match(r"0?1\s+(\d+):(\d+)(?::(\d+))?", val)
            if t and cur is not None:
                s = int(t[1]) * 60 + int(t[2]) + int(t[3] or 0) / 75
                cur["start"] = int(s) if s == int(s) else round(s, 3)
                # EAC cues can name the next file between a track's INDEX 00 and INDEX 01: it plays from that file
                here = cue["files"][-1]["tracks"]
                if not any(x is cur for x in here):
                    for f in cue["files"]:
                        f["tracks"] = [x for x in f["tracks"] if x is not cur]
                    here.append(cur)
            continue
        val = val.strip().strip('"').strip()
        if key.startswith("REM"):
            cue[key.split()[1].lower()] = val
        elif cur is None:
            cue[key.lower()] = val
        else:
            cur["artist" if key == "PERFORMER" else "title"] = val
    for f in cue["files"]:
        f["tracks"] = [t for t in f["tracks"]]
        for t in f["tracks"]:
            if _norm(t["artist"]) in VARIOUS | {_norm(cue["performer"])} and re.search(r"\S\s+[-–—]\s+\S", t["title"]):
                a, b = re.split(r"\s+[-–—]\s+", t["title"], maxsplit=1)
                if _norm(t["artist"]) in VARIOUS or _norm(a) != _norm(t["artist"]):
                    t["artist"], t["title"] = a.strip(), b.strip()
            t["artist"] = t["artist"] or ("" if _norm(cue["performer"]) in VARIOUS else cue["performer"])
    cue["files"] = [f for f in cue["files"] if f["tracks"]]
    return cue


# ---------- text tracklists ----------

TIME = r"(\d{1,3}:\d{2}(?::\d{2})?)"
LEAD = re.compile(rf"^\W*(?:(\d{{1,3}})\s*[.)\]:-]*\s+(?=[\[(]?\d+:\d\d))?[\[(<]*{TIME}(?:\s*[-–—]\s*\d{{1,3}}:\d\d(?::\d\d)?)?[\])>]*\s*[-–—:|.]*\s*(?:(\d{{1,2}})[.)]\s+)?(.+)$")
TAIL = re.compile(rf"^(.+?)\s*[-–—|]*\s*[\[(<]*{TIME}[\])>]*\s*$")
NUM = re.compile(r"^\W*(\d{1,3})\s*(?:[.)\]:-]+\s*|\s+)(\S.*)$")
BRACKET = re.compile(r"^\s*\[(\d{1,3}|\?+)\]\s*(\S.*)$")     # MixesDB: [minutes] Artist - Title
SEP = re.compile(r"\s+[-–—~]+\s+|\t+|\s+[-–—]|(?<=[^\s\d])[–—]\s*")


def _split_name(s):
    s = re.sub(r"^\W*(?:w/|\+)\s*", "", s.strip())
    m = re.match(r'^(.+?)\s*[-–—]?\s*["“](.+?)["”](.*)$', s)
    if m and not SEP.search(m[1]):
        return m[1].strip(), (m[2] + (" " + m[3].strip() if m[3].strip() else "")).strip()
    p = SEP.split(s, maxsplit=1)
    return (p[0].strip(), p[1].strip()) if len(p) == 2 and p[0].strip() and p[1].strip() else ("", s.strip())


def _clock(t):
    n = [int(x) for x in t.split(":")]
    return n[0] * 3600 + n[1] * 60 + n[2] if len(n) == 3 else n[0] * 60 + n[1]


CREDIT = re.compile(r"\([\d.,]+[km]?\)", re.I)      # 1001Tracklists: who added the track, then their points
OWN_LINE = re.compile(r"\d{1,3}|w/|(\d{1,3}:)?\d{1,3}:\d\d", re.I)
CAPS = {"ID", "VIP", "EP", "LP", "DJ", "MC", "UK", "US", "USA", "NYC", "TV", "II", "III", "IV", "VI", "VII", "VIII", "IX"}


def _unlabel(title):
    """"Title LABEL" without the record label, which is in capitals. A title all in capitals is left alone."""
    words = title.split()
    i = len(words)
    while i > 1 and not re.search(r"[a-z]", words[i - 1]) and words[i - 1] not in CAPS:
        i -= 1
    while i < len(words) and re.fullmatch(r"0\d+|\w|\W+", words[i]):   # "Untitled 01 LABEL", "Side A LABEL"
        i += 1
    label = " ".join(words[i:])
    return title if title.upper() == title or not re.search(r"[^\W\d]", label) else " ".join(words[:i])


def _listing(text):
    """Tracks from text copied off a 1001Tracklists page, [] if it isn't from there.
    There each track is a run of lines: number (or w/), start, name and label, plays, who added it, their points."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if sum(bool(CREDIT.fullmatch(l)) for l in lines) < 2:
        return []
    out = []
    for i, line in enumerate(lines):
        if not SEP.search(line):
            continue
        lead = []
        for l in reversed(lines[max(0, i - 2):i]):
            if not OWN_LINE.fullmatch(l):
                break
            lead.insert(0, l)
        if lead or any(CREDIT.fullmatch(l) for l in lines[i + 1:i + 5]):
            artist, title = _split_name(line)
            time = next((l for l in lead if ":" in l), None)
            out.append(dict(artist=artist, title=_unlabel(title), start=_clock(time) if time else None))
    return out


def pasted(text, duration):
    """Tracks from a pasted cue sheet or tracklist, untimed ones spaced evenly."""
    ts = [t for f in parse_cue(text)["files"] for t in f["tracks"]] if re.search(r"^\s*INDEX 0?1 ", text, re.M | re.I) else []
    ts = ts or _listing(text)
    if not ts:
        # copied from a web page, the number or the time can be on a line of its own above the track
        out, lead = [], ""
        for line in text.splitlines():
            line = line.strip()
            if re.fullmatch(r"\W*(\d{1,3}|(\d{1,3}:)?\d{1,3}:\d\d)\W*", line):
                lead = (lead + " " + line).strip()
            elif line:
                own = SEP.search(line) and lead and not LEAD.match(line)
                out.append(f"{lead} {line}" if own else line)
                lead = "" if own else lead
        ts, _ = parse_tracklist("\n".join(out), duration)
    if not ts:
        return []
    if ts[0]["start"] is None:
        ts[0]["start"] = 0
    for t, (s, _) in zip(ts, bbcparse.spread([None if t["start"] is None else int(t["start"]) for t in ts], duration)):
        if t["start"] is None:
            t.update(start=s, est=True)
    return ts


def parse_tracklist(text, duration=0):
    """([{artist, title, start or None}], [lines above the list]) from a typed tracklist."""
    rows = []
    for raw in text.splitlines():
        line = raw.strip()
        if not re.search(r"\w", line) or re.match(r"https?://\S+$", line):
            continue
        row = dict(line=line, no=None, time=None, mins=None, name=line)
        b, l, n = BRACKET.match(line), LEAD.match(line), NUM.match(line)
        if b:
            row.update(mins=int(b[1]) if b[1].isdigit() else None, bracket=True, name=b[2])
        elif l:
            row.update(no=l[1] or l[3], time=l[2], name=l[4])
        else:
            if n:
                row.update(no=n[1], name=n[2], bare=not re.match(r"\W*\d+\s*[.)\]:-]", line))
            t = TAIL.match(row["name"])
            if t:
                row.update(time=t[2], name=t[1])
        row["sep"] = bool(_split_name(row["name"])[0])
        rows.append(row)
    bare = [r for r in rows if r.get("bare")]
    if len(bare) < 2 or [int(r["no"]) for r in bare] != list(range(int(bare[0]["no"]), int(bare[0]["no"]) + len(bare))):
        for r in bare:     # "808 State - Pacific": part of the name, not a track number
            t = TAIL.match(r["line"])
            r.update(no=None, name=t[1] if t and r["time"] else r["line"])
    br = [r for r in rows if r.get("bracket")]
    nums = [r["mins"] for r in br]
    if br and nums == list(range(nums[0] or 0, (nums[0] or 0) + len(nums))) and nums[0] in (0, 1) and len(nums) > 1 \
            and not (duration and duration < len(nums) * 90):
        for r in br:     # [1] [2] [3]… are track numbers, not minutes
            r.update(no=r["mins"], mins=None)
    marked = [r for r in rows if r["time"] or r["no"] is not None or r.get("bracket")]
    if len(marked) >= 2 and len(marked) * 2 >= sum(r["sep"] for r in rows):
        first = rows.index(marked[0])
        # inside a numbered or timed list, unmarked "Artist - Title" lines are tracks too ("w/ …")
        tracks = [r for i, r in enumerate(rows) if r in marked or (i > first and r["sep"])]
        head = [r["line"] for r in rows[:first]]
    else:
        tracks = [r for r in rows if r["sep"]]
        while tracks and (_dates(tracks[0]["line"])[0] or _known_show(tracks[0]["line"])[0]):   # "Sasha - Essential Mix 1999-05-16"
            tracks.pop(0)
        first = rows.index(tracks[0]) if tracks else len(rows)
        head = [r["line"] for r in rows[:first]]
    if len(tracks) < 2:
        return [], [r["line"] for r in rows[:3]]
    starts = [r["mins"] * 60 if r["mins"] is not None else _clock(r["time"]) if r["time"] else None for r in tracks]
    known = [s for s in starts if s is not None]
    short = [r["time"] for r in tracks if r["time"]]
    if duration > LONG and len(known) > 1 and short and all(t.count(":") == 1 for t in short):
        hm = max(known) * 60       # "1:05" can be an hour and five minutes
        if max(known) < duration * .1 and hm <= duration * 1.02 and known == sorted(known):
            starts = [None if s is None else s * 60 for s in starts]
    if len(known) == len(tracks) and known != sorted(known) and duration and abs(sum(known) - duration) < duration * .1:
        starts = [sum(known[:i]) for i in range(len(known))]   # track lengths, not start times
    out = []
    for r, s in zip(tracks, starts):
        a, t = _split_name(r["name"])
        out.append(dict(artist=a, title=t, start=s))
    return out, head


# ---------- what is it: show, artist, date ----------

MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
DATE_RES = [
    (re.compile(r"(?<!\d)((?:19|20)\d\d)[-_. /]?(\d\d)[-_. /]?(\d\d)(?!\d)"), "ymd"),
    (re.compile(r"(?<!\d)(\d{1,2})[-_. /](\d{1,2})[-_. /]((?:19|20)\d\d|\d\d)(?!\d)"), "dmy"),
    (re.compile(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?[\W_]+(?:of[\W_]+)?{_MON}[\W_]+((?:19|20)\d\d)(?!\d)", re.I), "dMy"),
    (re.compile(rf"(?<![a-z]){_MON}[\W_]+(\d{{1,2}})(?:st|nd|rd|th)?[\W_]+((?:19|20)\d\d)(?!\d)", re.I), "Mdy"),
]


def _mk(y, m, d):
    try:
        x = Date(int(y), int(m), int(d))
        return x if 1970 <= x.year <= Date.today().year + 1 else None
    except ValueError:
        return None


def _dates(s):
    """(date "YYYY-MM-DD" or "", day/month order is a guess, the text without the date)"""
    s = str(s or "")
    for rx, kind in DATE_RES:
        for m in rx.finditer(s):
            a, b, c = m.groups()
            guess = False
            if kind == "ymd":
                x = _mk(a, b, c)
            elif kind == "dMy":
                x = _mk(c, MONTHS[b.lower()], a)
            elif kind == "Mdy":
                x = _mk(c, MONTHS[a.lower()], b)
            else:
                y = c if len(c) == 4 else ("19" if int(c) > 69 else "20") + c
                uk, us = _mk(y, b, a), _mk(y, a, b)
                x = uk or us
                if uk and us and uk != us:       # these shows go out at weekends: that usually settles it
                    wk = [d for d in (uk, us) if d.weekday() >= 4]
                    x, guess = (wk[0], False) if len(wk) == 1 else (uk, True)
            if x:
                return x.isoformat(), guess, s[:m.start()] + " - " + s[m.end():]
    return "", False, s


def _year(s):
    m = re.search(r"(?<!\d)(19[6-9]\d|20[0-4]\d)(?!\d)", str(s or ""))
    return m[1] if m else ""


def _show_key(name):
    k = re.sub(r"^(bbc )?(radio \d\w*|\d ?music|1xtra|asian network)s? ", "", _norm(name))
    return re.sub(r"^the ", "", k)


def _bbc_shows():
    """Radio shows: their mixes always have a broadcast date."""
    names = [x.get("title") for x in catalog.shows()] + [j["mix"].get("brand") for j in jobs.JOBS.values() if not j.get("import")]
    names += [e.get("show") for e in (catalog.load_cache() or {}).get("episodes", [])]
    if not any("essential mix" in _norm(n) for n in names):
        names.append("Radio 1's Essential Mix")
    return [n for n in dict.fromkeys(names) if n]


def _known_show(s):
    """(show name as the library has it, the text without it) if s names a show we know."""
    names = _bbc_shows() + [j["mix"].get("brand") for j in jobs.JOBS.values() if j.get("import")]
    best = None
    for n in dict.fromkeys(n for n in names if n and n not in (jobs.CD_SHOW, "Mix")):
        words = _show_key(n).split()
        if len("".join(words)) < 6:
            continue
        pre = r"(?:(?:bbc|radio|r|1|1['’]?s|one|the|6|music)[\W_]+)*"
        m = re.search(rf"(?<![a-z0-9]){pre}" + r"[\W_]+".join(r"['’]?".join(map(re.escape, w)) for w in words) + r"(?:e?s)?(?![a-z0-9])", str(s or ""), re.I)
        if m and (not best or len(words) > best[0]):
            best = (len(words), n, s[:m.start()] + " - " + s[m.end():])
    return (best[1], best[2]) if best else ("", s)


def _show_folder(name):
    """The show a folder is named after, if it's exactly one we know ("Essential Mixes" counts)."""
    show, left = _known_show(name)
    return show if show and not _norm(left) else ""


NOISE = re.compile(r"^(\d{1,3}|va|various( artists)?|bbc|(bbc )?radio ?(1|one)(['’]?s)?|r1|bbc ?r(adio ?)?1|live|fm|sat|sun|cable|dab|dvbs?|web|promo|cdr?|cdda|"
                   r"mp3|flac|aac|m4a|\d{2,3} ?k(bps|bit)?|vbr|v0|tracklist|tracks?|full|mix|complete|untagged|split|and|with|on|at|from|in|the)$", re.I)


def _pieces(s):
    """The meaningful parts of a file or folder name, e.g. ["Sasha & John Digweed", "Live at Space"]."""
    s = str(s or "")
    if " " not in s.strip():
        s = s.replace("_", " ")
    s = re.sub(r"[\[\]{}()]", " - ", s)
    parts = re.split(r"\s+[-–—|:]+\s*|\s*[-–—|]+\s+|[–—|]", s)
    if len([p for p in parts if p.strip()]) <= 1:
        parts = re.split(r"\s*[-–—|]\s*", s) if s == s.lower() else parts
    out = [p for p in (re.sub(r"^(0\d{0,2}[\s._-]+|\d{1,3}[.)_-]+\s*)(?=\D)", "", p).strip(" \t.,_-'\"") for p in parts) if p and not NOISE.match(p)]
    return [p.title() if p == p.lower() else p for p in out]


def describe(cue, tags, names, head, series=""):
    """Work out album, artist, date and show from the cue, the tags and the names. Returns (mix fields, review notes).
    series: the show folder it was in, which wins over anything found here."""
    review = []
    title = PART_NAME.sub(" ", (cue or {}).get("title") or "").strip()
    album = PART_NAME.sub(" ", tags.get("album", "")).strip()
    # "carl_cox-essential_mix-1999": underscores for spaces, hyphens between the parts
    names = [re.sub(r"(?<!\d)-|-(?!\d)", " - ", n.replace("_", " ")) if "_" in n and " " not in n else n for n in names]
    names = [PART_NAME.sub(" - ", n) for n in names]
    cands = [c for c in [title, album] + names + head[:4] + [tags.get("title", "") if tags.get("_single") else ""] if c]
    date, guess = "", False
    for c in cands + [(cue or {}).get("date", ""), tags.get("date", "")]:
        date, guess, _ = _dates(c)
        if date:
            break
    year = date[:4] or next((y for y in map(_year, [(cue or {}).get("date"), tags.get("date"), tags.get("year")] + cands) if y), "")
    show = _show_folder(series) or series or next((s for s in (_known_show(c)[0] for c in cands) if s), "")
    release = series == jobs.CD_SHOW or not date and show not in _bbc_shows()

    def rest(c):
        c = _known_show(_dates(c)[2])[1]
        return _pieces(re.sub(rf"(?<!\w){re.escape(show)}(?!\w)", " - ", c, flags=re.I) if show else c)
    people = [(cue or {}).get("performer", ""), tags.get("album_artist", ""), tags.get("artist", "") if tags.get("_single") else ""]
    artist = next((p for p in people if _norm(p) not in VARIOUS and _show_key(p) != _show_key(show or "-")), "")
    if release:
        clean = lambda s: re.sub(r"\s*[\[(](19|20)\d\d[\])]\s*$", "", s).strip(" -")
        p = next((x for x in (_pieces(re.sub(r"[\[(]?(?<!\d)(19|20)\d\d(?!\d)[\])]?", " - ", n)) for n in names) if x), [])
        if show and len(p) > 1 and _norm(p[0]) == _norm(show):     # "Global Underground - Sasha - Ibiza"
            p = p[1:]
        if show and show != jobs.CD_SHOW and len(p) == 1 and not (title or album or artist):
            artist, p = p[0], []       # "DJ-Kicks/Kruder & Dorfmeister (1996)"
        name = clean(title) or clean(album) or (show + (f" ({year})" if year else "") if show and show != jobs.CD_SHOW and not p else "") or (" ".join(p[1:]) if len(p) > 1 else p[0] if p else "")
        if len(p) > 1 and not artist and _norm(p[0]) != _norm(name):
            artist = p[0]
        if not artist and any(_norm(x) in VARIOUS - {""} for x in people + [re.split(r"\s*-", n)[0] for n in names]) or tags.get("_mixed") and not artist:
            artist = "Various Artists"
        if not name:
            review.append("There's no album name: fill it in")
        if not artist:
            review.append("There's no artist: fill it in")
        name = name or "Untitled mix"
        if show and show != jobs.CD_SHOW and _norm(show) not in _norm(name):
            n = re.match(r"\s*(\d{1,3})(?:[\s.)_-]+(?=\D)|$)", names[0]) if series else None    # its number in the series
            name = f"{show} {n[1]}: {name}" if n else f"{show}: {name}"
        return dict(album=name, artist=artist or "Unknown", year=year, date=year, brand=show or jobs.CD_SHOW), review
    host = lambda ps: [x for x in ps if _norm(x) != "pete tong"] or ps if "essential mix" in _norm(show) else ps
    if not artist:
        artist = next((host(p)[0] for p in map(rest, [title, album] + names + head[:4]) if p), "")
    if not show:
        show = next((x for c in cands for x in rest(c) if _norm(x) != _norm(artist)), "")
        if not show:
            review.append("I can't tell which show this is: fill in the show and the album")
    if not date:
        review.append("There's no full broadcast date: set the album to Show (YYYY-MM-DD)")
    elif guess:
        review.append(f"The date could be read two ways; I took it as {date}. Check the album name")
    if not artist:
        review.append("There's no artist: fill it in")
    when = date or year
    return dict(album=(show or "Mix") + (f" ({when})" if when else ""), artist=artist or "Unknown", year=year,
                date=when, brand=show or "Mix"), review


# ---------- grouping the folder into mixes ----------

def _ls(d):
    files, dirs = [], []
    for e in sorted(os.scandir(d), key=lambda e: _natural(e.name)):
        if e.name.startswith((".", "@", "~$")) or e.name.lower() in ("thumbs.db", "desktop.ini", "__macosx") or e.is_symlink():
            continue
        (dirs if e.is_dir() else files).append(e.path)
    return files, dirs


def _tree(d):
    files, dirs = _ls(d)
    return files + [f for x in dirs for f in _tree(x)]


def _loose(files, stray):
    """One mix per audio file (numbered parts of the same mix together), with the files that go with it."""
    groups, side = {}, []
    for f in files:
        if _ext(f) in AUDIO:
            groups.setdefault(_norm(PART_NAME.sub(" ", _stem(f))), []).append(f)
        else:
            side.append(f)
    for f in side:
        k = _norm(PART_NAME.sub(" ", _stem(f)))
        hit = k if k in groups else None
        if not hit and _ext(f) == ".cue":
            want = {_norm(_stem(x["name"])) for x in parse_cue(read_text(f))["files"]}
            hit = next((g for g, fs in groups.items() if any(_norm(_stem(x)) in want for x in fs)), None)
        if not hit:       # "mix.mp3.cue", "mix tracklist.txt"
            hit = next((g for g in groups if g and (k.startswith(g + " ") or g.startswith(k + " ") and len(k) > 8)), None)
        if hit:
            groups[hit].append(f)
        elif _ext(f) in TEXT | {".cue"}:
            stray.append(f)
    return [dict(files=fs, loose=True, name=_stem(fs[0])) for fs in groups.values()]


def _is_collection(files):
    """A folder of separate mixes, rather than one mix in several files."""
    audio = [f for f in files if _ext(f) in AUDIO]
    stems = {_norm(PART_NAME.sub(" ", _stem(f))) for f in audio}
    if len(stems) < 2:
        return False
    sides = {_norm(PART_NAME.sub(" ", _stem(f))) for f in files if _ext(f) in TEXT | {".cue"}}
    if len(stems & sides) >= 2:
        return True
    return all((probe(f) or {}).get("duration", 0) >= LONG for f in audio)


def find(d=None, stray=None):
    """[{key, name, files, loose, show}] for everything in the drop folder."""
    top = d is None or os.path.dirname(d) == ROOT and (d == CDS or bool(_show_folder(os.path.basename(d))))
    d = d or ROOT
    files, dirs = _ls(d)
    out = []
    for x in dirs:
        if x in (DONE, COVERS):
            continue
        name, tree = os.path.basename(x), _tree(x)
        has = any(_ext(f) in AUDIO for f in tree)
        if not top and (not has or PART_DIR.match(name) or SPLIT_DIR.match(name)):
            files += tree      # discs, artwork…: part of this mix
        elif has or x == CDS:
            out += find(x, stray)
    audio = [f for f in files if _ext(f) in AUDIO]
    if not top and len(audio) == 1 and os.path.dirname(audio[0]) == d:   # "Series/Artist - Title.mp3": a show with one mix so far
        here = os.path.basename(d)
        top = bool(SEP.search(_stem(audio[0])) and not SEP.search(here) and not _year(here)
                   and _norm(here) not in _norm(_stem(audio[0])) and probe(audio[0]) and probe(audio[0])["duration"] >= LONG)
    if top or out or (audio and _is_collection([f for f in files if os.path.dirname(f) == d]) and all(os.path.dirname(f) == d for f in audio)):
        out += _loose(files, stray if stray is not None else [])
    elif audio:
        out.append(dict(files=files, loose=False, name=os.path.basename(d), dir=d))
    for it in out:
        it.setdefault("key", os.path.relpath(it.get("dir") or it["files"][0], ROOT))
        seg = it["key"].split(os.sep)
        it["show"] = seg[0] if len(seg) > 1 else ""
    return out


# ---------- planning one mix ----------

def _disc(f, base, p):
    """Which disc or part a file is from: its folder's name, else its disc tag."""
    rel = os.path.relpath(f, base)
    for seg in rel.split(os.sep)[:-1]:
        m = PART_DIR.match(seg)
        if m:
            return m[1].lower()
    return (p["tags"].get("disc") or "").split("/")[0].lstrip("0")


def _from_name(f):
    s = _stem(f).replace("_", " ") if " " not in _stem(f) else _stem(f)
    s = re.sub(r"^\s*(?:\(?\d{1,3}\)?|\[\d+\])(?:[\s.)-]+|(?=\D))", "", s)
    a, t = _split_name(s)
    if not a and s == s.lower() and "-" in s:
        a, t = [x.strip().title() for x in s.split("-", 1)]
    return a, t


def _name_part(f, p):
    a, t = p["tags"].get("artist", ""), p["tags"].get("title", "")
    if t and (_norm(a) in VARIOUS) and SEP.search(t):
        return _split_name(t)
    fa, ft = _from_name(f)
    return (a, t) if t and a else (a or fa, t or ft)


def plan(item):
    """What to add to the library for an item: a list, because each disc of a CD is its own mix."""
    base = item.get("dir") or os.path.dirname(item["files"][0])
    info, by_stem = {}, {}
    for f in item["files"]:
        if _ext(f) not in AUDIO:
            continue
        p = probe(f)
        if not p or not p["duration"]:
            raise Hold(f"{os.path.basename(f)} can't be read as audio. Is it complete?")
        k = os.path.splitext(f)[0]
        old = by_stem.get(k)
        if old and (_ext(old) in (".mp3", ".m4a") or _ext(f) not in (".mp3", ".m4a")):
            continue        # the same thing in two formats
        info.pop(old, None)
        by_stem[k] = f
        info[f] = p
    num = lambda s: int(re.match(r"\d*", str(s or ""))[0] or 0)
    disc = {f: _disc(f, base, p) for f, p in info.items()}
    audio = sorted(info, key=lambda f: (_natural(disc[f]), _natural(os.path.dirname(f)), num(info[f]["tags"].get("track")), _natural(os.path.basename(f))))
    if item["loose"] and len(audio) == 1 and info[audio[0]]["duration"] < LONG and not any(_ext(f) in TEXT | {".cue"} for f in item["files"]):
        raise Hold("It's short and has no tracklist. If it's a track from a mix, put that mix's tracks in a folder of their own")
    cues = [(f, parse_cue(read_text(f))) for f in item["files"] if _ext(f) == ".cue"]
    texts = sorted((f for f in item["files"] if _ext(f) in TEXT), key=lambda f: (_ext(f) == ".nfo", _natural(f)))

    # a release's discs are separate mixes; a broadcast's parts are one
    mix, _ = describe(cues[0][1] if cues else None, _album_tags(info, audio), _names(item, audio), [], item["show"])
    if _release(mix):
        groups = {}
        for f in audio:
            m = PART_NAME.search(_stem(f)) if info[f]["duration"] >= LONG else None
            groups.setdefault(disc[f] or (m and m[1].lower()) or "", []).append(f)
        if len(groups) > 1 and "" not in groups:
            out = []
            for d, fs in groups.items():
                mine = lambda f: _disc(f, base, dict(tags={})) == d or (lambda m: m and m[1].lower() == d)(PART_NAME.search(_stem(f)))
                pl = _plan_one(item, fs, info, [c for c in cues if mine(c[0]) or any(_match(s["name"], fs) for s in c[1]["files"])],
                               [t for t in texts if mine(t)])
                pl["mix"]["album"] += f" (Disc {d.upper()})"
                pl["key"] = f"{item['key']}#{d}"
                out.append(pl)
            return out
    return [dict(_plan_one(item, audio, info, cues, texts), key=item["key"])]


def _release(m):
    """A mix with no broadcast date, like a CD: it goes by its title."""
    return len(m["date"]) != 10 and m["brand"] not in _bbc_shows()


def _match(name, audio):
    n = _norm(_stem(name))
    return next((f for f in audio if os.path.basename(f).lower() == name.lower()), None) or \
        next((f for f in audio if n and _norm(_stem(f)) == n), None)


def _names(item, audio):
    return [item["name"]] + ([_stem(audio[0])] if len(audio) == 1 else [])


def _album_tags(info, audio):
    """Tags the files agree on, plus _single (one file) and _mixed (track artists differ)."""
    out = {k: v for k, v in info[audio[0]]["tags"].items() if all(info[f]["tags"].get(k) == v for f in audio)}
    if len(audio) == 1:
        out["_single"] = True
    elif "artist" not in out:
        out["_mixed"] = True
    elif "album_artist" not in out:
        out["album_artist"] = out["artist"]
    return out


def _plan_one(item, audio, info, cues, texts):
    dur = {f: _exact(f, info[f]) if len(audio) > 1 else info[f]["duration"] for f in audio}
    whole = max(audio, key=dur.get)
    others = [f for f in audio if f != whole]
    parts = []
    if len(audio) == 1:
        src = audio
    elif len(others) >= 3 and dur[whole] >= LONG and dur[whole] >= .8 * sum(dur[f] for f in others):
        src, parts = [whole], others       # the full mix and its tracks
        if abs(dur[whole] - sum(dur[f] for f in others)) > max(30, dur[whole] * .02):
            parts = []                     # they don't add up to it: cut it from the mix
    elif min(dur.values()) >= LONG:
        src = audio                        # part 1, part 2
    else:
        src = parts = audio                # already split
    total = sum(dur[f] for f in src)
    at = {}
    for f in src:
        at[f] = sum(dur[x] for x in at)
    cut, pos = [], 0
    for f in parts:
        cut.append(round(pos, 3))
        pos += dur[f]

    tracks, head, review, used = [], [], [], None
    listed = []     # names from the cue or text, for tracks that are already cut
    best = {}       # audio file -> cue tracks (the fullest cue wins)
    for f, c in sorted(cues, key=lambda c: _natural(c[0])):
        for i, sec in enumerate(c["files"]):
            a = _match(sec["name"], src) or (src[0] if len(src) == 1 and len(c["files"]) == 1 else
                                             src[i] if len(c["files"]) == len(src) else None)
            if a and len(sec["tracks"]) > len(best.get(a, [])):
                best[a], used = sec["tracks"], used or c
        ts = [t for s in c["files"] for t in s["tracks"]]
        if len(ts) > len(listed):
            listed, used = ts, used or c
    if src is not parts and best:
        for f in src:
            tracks += [dict(t, start=None if t["start"] is None else round(t["start"] + at[f], 3)) for t in best.get(f, [])]
    if not tracks or src is parts:
        for f in texts:
            ts, h = parse_tracklist(read_text(f), total)
            head = head or h
            if len(ts) > len(listed):
                listed = ts
    if src is parts:
        names = listed if len(listed) == len(parts) else None
        tracks = []
        for i, f in enumerate(parts):
            a, t = _name_part(f, info[f])
            tagged = info[f]["tags"].get("artist") and info[f]["tags"].get("title")
            if names and (names[i]["title"] and (used or not tagged)):
                a, t = names[i]["artist"] or a, names[i]["title"]
            tracks.append(dict(artist=a, title=t, start=cut[i]))
    elif not tracks:
        tracks = [dict(t) for t in listed]
        if parts and len(tracks) == len(parts) and not all(t["start"] is not None for t in tracks):
            for t, s in zip(tracks, cut):
                t["start"] = s
        elif parts and not tracks:
            tracks = [dict(zip(("artist", "title"), _name_part(f, info[f])), start=s) for f, s in zip(parts, cut)]

    mix, notes = describe(used, _album_tags(info, src if src is not parts else audio), _names(item, src if len(src) == 1 else audio), head, item["show"])
    review += notes
    if not tracks:
        review.append(f"{NO_LIST}: add the tracks and their start times")
        tracks = [dict(artist=mix["artist"], title=mix["album"], start=0)]
    unknown = sum(t["start"] is None for t in tracks[1:])
    known = [t["start"] for t in tracks if t["start"] is not None]
    if known != sorted(known):
        review.append("Some start times go backwards: check them")
    elif unknown:
        review.append(f"{'None of the' if unknown == len(tracks) - 1 else f'{unknown} of the {len(tracks)}'} tracks have a start time in the tracklist, so they're {SPACED}: "
                      "play the mix and press ⏱ on each track as it starts")
    if tracks[0]["start"] is None:
        tracks[0]["start"] = 0
    # exact times matter (cues are to 1/75 s), so only fill the gaps
    for t, (s, est) in zip(tracks, bbcparse.spread([None if t["start"] is None else int(t["start"]) for t in tracks], total)):
        if t["start"] is None:
            t.update(start=s, est=True)
    if known and max(known) >= total:
        review.append("The tracklist runs past the end of the audio: check it's the right one")
    if src is not parts and tracks[0]["start"] >= 1:
        tracks.insert(0, dict(artist=mix["artist"] if _release(mix) else mix["brand"], title="Intro", start=0))
    n = sum(not t["title"] or bool(re.fullmatch(r"(track|title|audiotrack)\W*\d*", t["title"], re.I)) for t in tracks)
    if n:
        review.append(f"{n} track{' has' if n == 1 else 's have'} no name")
        for i, t in enumerate(tracks, 1):
            t["title"] = t["title"] or f"Track {i}"
    for t in tracks:
        t["artist"] = t["artist"] or mix["artist"]
        t["start"] = int(t["start"]) if t["start"] == int(t["start"]) else t["start"]
    mix.update(genre=(used or {}).get("genre") or _album_tags(info, audio).get("genre") or settings.get()["default_genre"],
               comments=(used or {}).get("comment") or "")
    own = [dict(file=f, start=s, end=cut[i + 1] if i + 1 < len(cut) else None) for i, (f, s) in enumerate(zip(parts, cut))]
    # the tracks' own files stand in only where the tracklist follows them
    if own and [t["start"] for t in tracks] != [o["start"] for o in own]:
        own = []
    return dict(mix=mix, tracks=tracks, src=src, parts=own, info=info, total=total, review=review,
                art=_find_art([f for f in item["files"] if _ext(f) in IMAGE], audio, info))


def _find_art(images, audio, info):
    def rank(f):
        n = _norm(_stem(f))
        good = next((i for i, w in enumerate(("cover", "front", "folder", "album")) if w in n.split() or n.startswith(w)), 5)
        return (9 if re.search(r"back|inlay|inside|disc|cd|tray|thumb|small", n) else good), -os.path.getsize(f)
    if images:
        return min(images, key=rank)
    return next((f for f in audio if info[f]["art"]), None)


# ---------- copying it in ----------

def _ff(args):
    r = subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error"] + args, capture_output=True, text=True, timeout=3600)
    if r.returncode:
        raise RuntimeError(f"ffmpeg: {r.stderr.strip()[-200:]}")


MP3 = ["-map", "0:a:0", "-map_metadata", "-1", "-c:a", "libmp3lame", "-b:a", "320k"]


def _copy_audio(f, p, dest):
    """Copy an audio file as .mp3 or .m4a (the formats the player and the tags use); others become 320k mp3."""
    if p["codec"] == "mp3" and _ext(f) == ".mp3":
        shutil.copyfile(f, dest + ".mp3")
        return dest + ".mp3"
    if p["codec"] == "aac":
        if _ext(f) == ".m4a":
            shutil.copyfile(f, dest + ".m4a")
        else:
            _ff(["-i", f, "-map", "0:a:0", "-c", "copy", "-movflags", "+faststart", dest + ".m4a"])
        return dest + ".m4a"
    _ff(["-i", f] + MP3 + [dest + ".mp3"])
    return dest + ".mp3"


def _join(files, info, dest, tmp):
    same = {(info[f]["codec"], info[f]["rate"], info[f]["channels"]) for f in files}
    codec = next(iter(same))[0]
    if len(same) == 1 and codec in ("mp3", "aac"):
        lst = tmp + ".txt"
        with open(lst, "w", encoding="utf-8") as fh:
            fh.writelines("file '" + os.path.abspath(f).replace("'", "'\\''") + "'\n" for f in files)
        out = dest + (".mp3" if codec == "mp3" else ".m4a")
        try:
            _ff(["-f", "concat", "-safe", "0", "-i", lst, "-map", "0:a:0", "-map_metadata", "-1", "-c", "copy"]
                + (["-movflags", "+faststart"] if codec == "aac" else []) + [out])
        finally:
            os.remove(lst)
        return out
    n = len(files)
    graph = "".join(f"[{i}:a:0]aformat=sample_rates=44100:channel_layouts=stereo[a{i}];" for i in range(n))
    graph += "".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[o]"
    _ff([x for f in files for x in ("-i", f)] + ["-filter_complex", graph, "-map", "[o]", "-map_metadata", "-1",
                                                 "-c:a", "libmp3lame", "-b:a", "320k", dest + ".mp3"])
    return dest + ".mp3"


def _art_bytes(f, tmp):
    if not f:
        return None
    data = open(f, "rb").read() if _ext(f) in (".jpg", ".jpeg") else b""
    if data[:3] == b"\xff\xd8\xff" and len(data) < 1500000:
        return data
    out = tmp + ".jpg"
    try:       # a PNG, a huge scan, or the picture inside an audio file. It goes into every track, so keep it modest
        _ff(["-i", f, "-map", "0:v:0", "-frames:v", "1", "-vf", "scale='min(1200,iw)':-2", "-c:v", "mjpeg", "-q:v", "2", "-update", "1", out])
        return open(out, "rb").read()
    except Exception as e:
        LOG.warning("import: couldn't use the artwork in %s: %s", os.path.basename(f), e)
        return None
    finally:
        if os.path.exists(out):
            os.remove(out)


def _duplicate(m):
    for j in jobs.JOBS.values():
        o = j["mix"]
        same = _norm(o["artist"]) == _norm(m["artist"])
        if len(m["date"]) != 10 and same and _norm(o["album"]) == _norm(m["album"]):
            return j
        if same and len(m["date"]) == 10 and o.get("date") == m["date"] and _show_key(o.get("brand")) == _show_key(m["brand"]):
            return j
    return None


def _add(pl):
    m = pl["mix"]
    if "Unknown" != m["artist"] or not pl["review"]:
        if _duplicate(m):
            raise Hold(f"{m['artist']} · {m['album']} is already in the library")
        out = jobs.out_dir(dict(mix=m))
        if os.path.isdir(out) and os.listdir(out):
            raise Hold(f"There's already a folder called {os.path.basename(out)} in the library. Rename or remove one of them")

    def stage(d):
        tmp = os.path.join(d, "tmp")
        parts = []
        if pl["parts"]:
            os.makedirs(os.path.join(d, "parts"))
            for i, p in enumerate(pl["parts"], 1):
                f = _copy_audio(p["file"], pl["info"][p["file"]], os.path.join(d, "parts", f"{i:03d}"))
                parts.append(dict(file=os.path.relpath(f, d), start=p["start"], end=p["end"]))
        dest = os.path.join(d, "source")
        src = pl["src"]
        f = _copy_audio(src[0], pl["info"][src[0]], dest) if len(src) == 1 else _join(src, pl["info"], dest, tmp)
        return os.path.basename(f), parts, _art_bytes(pl["art"], tmp)
    return jobs.create_local(m, pl["tracks"], stage, dict(key=pl["key"], review=pl["review"], pending=not pl["review"], moved=False))


def _retire(item):
    """Move an imported mix's files to import/imported, keeping their folders, and clear up empty ones."""
    top = os.path.relpath(item.get("dir") or item["files"][0], ROOT)
    to = lambda n: os.path.join(DONE, top if not item.get("dir") else top + n)
    n = 2
    suffix = ""
    if item.get("dir"):
        while os.path.exists(to(suffix)):
            suffix, n = f" ({n})", n + 1
    dirs = set()
    for f in item["files"]:
        dest = os.path.join(to(suffix), os.path.relpath(f, item["dir"])) if item.get("dir") else os.path.join(DONE, os.path.relpath(f, ROOT))
        base, ext = os.path.splitext(dest)
        k = 2
        while os.path.exists(dest):
            dest, k = f"{base} ({k}){ext}", k + 1
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        os.rename(f, dest)
        dirs.add(os.path.dirname(f))
    for d in sorted(dirs, key=len, reverse=True):
        while os.path.isdir(d) and d not in (ROOT, CDS, COVERS) and d.startswith(ROOT + os.sep):
            left = os.listdir(d)
            if any(not (x.startswith("._") or x in (".DS_Store", "Thumbs.db", "desktop.ini")) for x in left):
                break
            for x in left:
                if os.path.isdir(os.path.join(d, x)):
                    break
                os.remove(os.path.join(d, x))
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)


def import_item(item):
    plans = plan(item)
    have = {(j.get("import") or {}).get("key"): j for j in jobs.JOBS.values() if j.get("import") and not j["import"]["moved"]}
    made = [have.get(p["key"]) or _add(p) for p in plans]     # have: added before a restart, but not moved yet
    _retire(item)
    for j in made:
        j["import"]["moved"] = True
        jobs.save(j)
        LOG.info("import: added %s · %s%s", j["mix"]["artist"], j["mix"]["album"], " (needs finishing)" if j["import"]["review"] else "")


# ---------- the worker ----------

def _sig(item):
    return tuple(sorted((f, os.path.getsize(f), os.path.getmtime(f)) for f in item["files"]))


def scan():
    """One look at the folder: import what has settled. Returns the seconds to wait before the next look."""
    for d in (DONE, CDS, COVERS):
        os.makedirs(d, exist_ok=True)
    stray, view = [], []
    try:
        found = find(None, stray)
        sigs = {it["key"]: _sig(it) for it in found}
    except FileNotFoundError:      # something moved while we looked
        return 5
    for k in set(_seen) - set(sigs):
        _seen.pop(k)
        _held.pop(k, None)
    ready = []
    for it in found:
        k, s = it["key"], sigs[it["key"]]
        if _seen.get(k, (None,))[0] != s:
            _seen[k] = (s, time.time())
            _held.pop(k, None)
        row = dict(name=k, state="waiting", detail="Waiting for the copy to finish")
        if k in _held:
            row.update(state="held", detail=_held[k])
        elif time.time() - _seen[k][1] >= QUIET:
            row.update(detail="Next")
            ready.append((it, row))
        view.append(row)
    view += [dict(name=os.path.relpath(f, ROOT), state="held", detail="No mix with a matching name. Put it in a folder with its audio") for f in stray]
    STATUS.update(items=view, checked=time.time(), error=None)
    for it, row in ready:
        row.update(state="importing", detail="Copying it into the library")
        try:
            import_item(it)
            view.remove(row)
        except Hold as e:
            _held[it["key"]] = str(e)
            row.update(state="held", detail=str(e))
        except Exception as e:
            LOG.exception("import: %s failed", it["key"])
            _held[it["key"]] = f"Import failed: {e}"
            row.update(state="held", detail=_held[it["key"]])
        _split_pending()
    return EVERY


def _split_pending():
    """Split imported mixes that need nothing from the admin, one at a time."""
    for j in list(jobs.JOBS.values()):
        im = j.get("import")
        if not im or not im.get("pending"):
            continue
        if j["process"]["state"] != "done":
            jobs.start_process(j)
            while j["process"]["state"] in ("waiting", "running"):
                time.sleep(1)
        im["pending"] = False
        if j["id"] in jobs.JOBS:
            jobs.save(j)


def _loop():
    while True:
        wait = EVERY
        try:
            _split_pending()
            wait = scan()
        except Exception as e:      # never let the worker die (e.g. the NAS isn't there yet)
            LOG.warning("import: can't read the drop folder: %s", e)
            STATUS.update(error=f"Can't read the import folder: {e}")
        _wake.wait(wait)
        _wake.clear()


def start():
    threading.Thread(target=_loop, daemon=True, name="import").start()


def check_now():
    _held.clear()
    _wake.set()


def view():
    """For the Maintenance page: what's in the drop folder, and imported mixes that need finishing."""
    todo = [dict(id=j["id"], name=f"{j['mix']['artist']} · {j['mix']['album']}", review=j["import"]["review"],
                 ready=bool(j["import"].get("ready")),
                 error=j["process"].get("error") if j["process"]["state"] == "failed" else None)
            for j in sorted(jobs.JOBS.values(), key=lambda j: j["created"])
            if j.get("import") and not j["import"].get("pending") and j["process"]["state"] in ("idle", "failed", "cancelled")]
    return dict(folder=settings.host_path(ROOT), items=list(STATUS["items"]), error=STATUS["error"], todo=todo)
