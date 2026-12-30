"""Recent app log for the admin Settings page.

Everything the app logs is kept in memory (last 10000 lines) and in
DATA/.mixmaster/logs/app.log (rotated at 1 MB, 2 old files), so it survives restarts.
Lines are scrubbed before they are stored: URL query strings (signed media links),
and anything that looks like a password, key or token.

What people do (sign in, play, download, request…) is logged as "user: NAME did something", so the
page can show one person's activity. Likes and favourites are private and are never logged.
"""
import collections, logging, os, re, threading, time

import settings

DIR = os.path.join(settings.DATA, ".mixmaster", "logs")
PATH = os.path.join(DIR, "app.log")
FMT = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
_buf = collections.deque(maxlen=10000)
_lock = threading.Lock()
_SCRUB = [
    (re.compile(r"\x1b\[[0-9;]*m"), ""),
    (re.compile(r"(https?://[^\s?#'\"]+)\?[^\s'\"]*"), r"\1?…"),
    (re.compile(r"(?i)\b(password|passwd|pass|secret|token|api[_-]?key|key|auth|authorization|otp|code)(\s*[=:]\s*)\S+"), r"\1\2***"),
]


def scrub(s):
    for rx, rep in _SCRUB:
        s = rx.sub(rep, s)
    return s


class _Handler(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.file = None
        try:
            from logging.handlers import RotatingFileHandler
            os.makedirs(DIR, exist_ok=True)
            self.file = RotatingFileHandler(PATH, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
            self.file.setFormatter(logging.Formatter("%(message)s"))
        except OSError:
            self.file = None   # memory only

    def emit(self, record):
        if record.name.startswith(("werkzeug", "gunicorn.access", "urllib3")):
            return   # page hits would bury the useful lines
        try:
            line = scrub(FMT.format(record))
            with _lock:
                _buf.append(line)
            if self.file:
                try:
                    self.file.emit(logging.makeLogRecord({"msg": line, "levelno": record.levelno}))
                except Exception:
                    pass
        except Exception:
            self.handleError(record)


def install():
    root = logging.getLogger()
    if not any(isinstance(h, _Handler) for h in root.handlers):
        # start from what's on disk, so a restart doesn't blank the page
        for p in (PATH + ".1", PATH):
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    _buf.extend(l.rstrip("\n") for l in collections.deque(f, maxlen=_buf.maxlen))
            except OSError:
                pass
        root.addHandler(_Handler())


LOG = logging.getLogger("mixmaster")
_seen = {}   # (user, what) -> when, for things a browser or podcast app reports again and again


def activity(user, what, once=0):
    """Log something a person did. once: skip it if they did the same in the last `once` seconds."""
    if once:
        now = time.time()
        with _lock:
            for k in [k for k, until in _seen.items() if until < now]:
                del _seen[k]
            if (user, what) in _seen:
                return
            _seen[(user, what)] = now + once
    LOG.info("user: %s %s", user, " ".join(str(what).split()))


# whose activity a line is; anchored to the start of the message, so a mix title can't pass for one
_NAME = r"(?P<user>[A-Za-z0-9._-]{2,32})"
_WHO = [re.compile(r"^\S+ \S+ [A-Z]+ " + p) for p in (
    rf"user: {_NAME} ",
    rf"login: (?:wrong username or password for |wrong one-time code for )?{_NAME} (?:signed|turned|locked|from)\b",
    rf"auto-download: {_NAME} added .* \(podcast subscribe\)",
    r"login: ()",   # a login try with something that isn't a username
)]


def who(text):
    """The user a log entry is about, "" if it's a login try with no usable name, None if it's the app's own."""
    for rx in _WHO:
        m = rx.match(text)
        if m:
            return m.groupdict().get("user") or ""
    return None


LEVELS = {"INFO": 20, "WARNING": 30, "ERROR": 40}
_LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:,\d+)? (DEBUG|INFO|WARNING|ERROR|CRITICAL) ")


def recent(level="INFO", q="", n=500, user=""):
    """(entries, users seen in the log). user: a username, "*" for anyone's activity, "" for every line.
    Newest first. Lines that don't start with a timestamp (tracebacks) stay with their entry."""
    with _lock:
        lines = list(_buf)
    entries = []
    for l in lines:
        m = _LINE.match(l)
        if m or not entries:
            entries.append({"lvl": m.group(1) if m else "INFO", "text": l})
        else:
            entries[-1]["text"] += "\n" + l
    want, q = LEVELS.get(level, 20), (q or "").lower()
    for e in entries:
        e["user"] = who(e["text"])
    # failed logins (warnings) can carry any name a stranger typed, so they don't add names
    names = {e["user"] for e in entries if e["user"] and e["lvl"] == "INFO"}
    if user:
        entries = [e for e in entries if (e["user"] is not None if user == "*" else (e["user"] or "").lower() == user.lower())]
    out = [e for e in entries if LEVELS.get(e["lvl"], 40) >= want and (not q or q in e["text"].lower())]
    return out[::-1][:n], names
