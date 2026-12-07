"""Recent app log for the admin Settings page.

Everything the app logs is kept in memory (last 2000 lines) and in
DATA/.mixmaster/logs/app.log (rotated at 1 MB, 2 old files), so it survives restarts.
Lines are scrubbed before they are stored: URL query strings (signed media links),
and anything that looks like a password, key or token.
"""
import collections, logging, os, re, threading

import settings

DIR = os.path.join(settings.DATA, ".mixmaster", "logs")
PATH = os.path.join(DIR, "app.log")
FMT = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
_buf = collections.deque(maxlen=2000)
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
        try:
            with open(PATH, encoding="utf-8", errors="replace") as f:
                _buf.extend(l.rstrip("\n") for l in collections.deque(f, maxlen=_buf.maxlen))
        except OSError:
            pass
        root.addHandler(_Handler())


LEVELS = {"INFO": 20, "WARNING": 30, "ERROR": 40}
_LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:,\d+)? (DEBUG|INFO|WARNING|ERROR|CRITICAL) ")


def recent(level="INFO", q="", n=500):
    """Newest first. Lines that don't start with a timestamp (tracebacks) stay with their entry."""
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
    out = [e for e in entries if LEVELS.get(e["lvl"], 40) >= want and (not q or q in e["text"].lower())]
    return out[::-1][:n]
