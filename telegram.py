"""Post each newly finished mix to a Telegram chat (group, channel or private chat).

Set up on the Settings page (Telegram card), or in the server's .env with
TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID (these win over the Settings page).
Kept in <DATA>/.mixmaster/telegram.json: the token, chat id, on/off, and the
episodes already posted, so an episode is posted once even if it is split again.
Posting runs on a background thread and retries for a few minutes (the VPN can
drop for ~30 s); failures are logged, never raised.
"""
import html, json, logging, os, threading, time, urllib.error, urllib.request, uuid

LOG = logging.getLogger("mixmaster")
DATA = os.environ.get("MIXMASTER_DATA", "/data/mixes")
PATH = os.path.join(DATA, ".mixmaster", "telegram.json")
ENV_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ENV_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
API = "https://api.telegram.org"
CAPTION_MAX = 1024
DESC_MAX = 450         # the episode description, before the tracklist

_lock = threading.RLock()
_cfg = None


def _load():
    global _cfg
    if _cfg is None:
        _cfg = dict(token="", chat_id="", enabled="on", tracklist="on", posted=[], seeded=False)
        try:
            _cfg.update(json.load(open(PATH, encoding="utf-8")))
        except Exception:
            pass
    return _cfg


def _save():
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(_load(), f, indent=1)
    os.replace(tmp, PATH)


def token():
    return ENV_TOKEN or _load()["token"]


def chat_id():
    return ENV_CHAT or _load()["chat_id"]


def configured():
    return bool(token() and chat_id())


def active():
    return configured() and _load()["enabled"] == "on"


def summary():
    """For the Settings page: never the whole token."""
    c, t = _load(), token()
    return dict(token=("…" + t[-4:]) if t else "", chat_id=chat_id(), enabled=c["enabled"] == "on",
                tracklist=c["tracklist"] == "on", token_from_env=bool(ENV_TOKEN),
                chat_from_env=bool(ENV_CHAT), configured=configured(), posted=len(c["posted"]))


# ---------- Bot API ----------

def _call(method, fields=None, files=None, tok=None, timeout=30):
    """POST to the Bot API. files: {name: (filename, bytes, mime)}. Returns 'result' or raises."""
    url = f"{API}/bot{tok or token()}/{method}"
    fields = {k: (json.dumps(v) if isinstance(v, (dict, list)) else str(v)) for k, v in (fields or {}).items()}
    if files:
        b = uuid.uuid4().hex
        parts = []
        for k, v in fields.items():
            parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k, (fn, data, mime) in files.items():
            parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{fn}"\r\n'
                         f'Content-Type: {mime}\r\n\r\n'.encode() + data + b"\r\n")
        parts.append(f"--{b}--\r\n".encode())
        body, ctype = b"".join(parts), f"multipart/form-data; boundary={b}"
    else:
        body, ctype = json.dumps(fields).encode(), "application/json"
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": ctype})
    try:
        out = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
    except urllib.error.HTTPError as e:
        try:
            out = json.loads(e.read())
        except Exception:
            raise RuntimeError(f"Telegram said HTTP {e.code}") from None
    if not out.get("ok"):
        raise RuntimeError(out.get("description") or "Telegram refused the request")
    return out["result"]


def find_chats(tok=None):
    """Chats the bot has seen lately (someone wrote in them, or it was added). Newest first."""
    seen = {}
    for u in _call("getUpdates", dict(allowed_updates=[]), tok=tok or token()):
        for key in ("message", "channel_post", "my_chat_member", "edited_message"):
            ch = (u.get(key) or {}).get("chat")
            if ch:
                name = ch.get("title") or " ".join(filter(None, [ch.get("first_name"), ch.get("last_name")])) \
                    or ch.get("username") or ""
                seen[str(ch["id"])] = dict(id=str(ch["id"]), name=name, type=ch.get("type", ""))
    return list(reversed(list(seen.values())))


# ---------- settings ----------

def update(values):
    """values from the Settings form. A blank token keeps the saved one."""
    with _lock:
        c = _load()
        tok = (values.get("token") or "").strip()
        if tok:
            if ":" not in tok or any(ch.isspace() for ch in tok):
                raise ValueError("That doesn't look like a bot token (it's like 123456789:AA…)")
            c["token"] = tok
        if "chat_id" in values:
            cid = (values.get("chat_id") or "").strip()
            if cid and not (cid.lstrip("-").isdigit() or cid.startswith("@")):
                raise ValueError("The chat id is a number like -1001234567890, or @channelname")
            c["chat_id"] = cid
        for k in ("enabled", "tracklist"):
            if k in values:
                c[k] = "on" if values[k] in ("on", True, "1") else "off"
        _save()


def seed(pids):
    """First time it's set up: count every mix already in the library as posted,
    so only mixes finished from now on go to the chat."""
    with _lock:
        c = _load()
        if c["seeded"] or not configured():
            return 0
        c["posted"] = sorted(set(c["posted"]) | set(pids))
        c["seeded"] = True
        _save()
        return len(pids)


def _mark(pid):
    with _lock:
        c = _load()
        if pid not in c["posted"]:
            c["posted"].append(pid)
            _save()


def was_posted(pid):
    return pid in _load()["posted"]


# ---------- the post ----------

def _hms(sec):
    sec = int(sec or 0)
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def caption(job, link="", duration=None):
    """HTML caption: show + date, presenter, length, the episode description, and as much of the tracklist as fits."""
    e = html.escape
    m = job["mix"]
    head = [f"🎛 <b>{e(m.get('album') or '')}</b>"]
    if m.get("artist"):
        head.append(e(m["artist"]))
    bits = [f"{len(job['tracks'])} tracks"] if job["tracks"] else []
    if duration:
        bits.append(_hms(duration))
    if bits:
        head.append(" · ".join(bits))
    desc = " ".join((m.get("comments") or "").split())
    if desc:
        if len(desc) > DESC_MAX:
            desc = desc[:DESC_MAX].rsplit(" ", 1)[0] + "…"
        head.append("\n<i>" + e(desc) + "</i>")
    if link and not link.startswith("https://"):
        head.append(f'<a href="{e(link)}">Listen</a>')   # buttons need https; plain link otherwise
    text = "\n".join(head)
    if _load()["tracklist"] == "on" and job["tracks"]:
        plain = len(text) - text.count("<b>") * 7 - text.count("<i>") * 7   # tags don't count
        lines, room = [], CAPTION_MAX - plain - 40
        if room < 80:
            return text
        for i, t in enumerate(job["tracks"], 1):
            ln = f"{i}. {t.get('artist') or ''} – {t.get('title') or ''}"
            if len(ln) + 1 > room - 20:
                lines.append(f"… and {len(job['tracks']) - i + 1} more")
                break
            lines.append(ln)
            room -= len(ln) + 1
        text += "\n<blockquote expandable>" + e("\n".join(lines)) + "</blockquote>"
    return text


def _send(job, link, art, duration, tok=None, chat=None):
    fields = dict(chat_id=chat or chat_id(), parse_mode="HTML")
    cap = caption(job, link, duration)
    if link.startswith("https://"):
        fields["reply_markup"] = dict(inline_keyboard=[[dict(text="▶️ Listen", url=link)]])
    if art:
        fields["caption"] = cap
        return _call("sendPhoto", fields, files=dict(photo=("cover.jpg", art, "image/jpeg")), tok=tok, timeout=60)
    fields.update(text=cap, link_preview_options=dict(is_disabled=True))
    return _call("sendMessage", fields, tok=tok)


def post_new(job, link, art, duration):
    """Post a finished mix once per episode, on a background thread."""
    pid = job["source"].get("episode_pid") or job["id"]
    if not active() or was_posted(pid):
        return False

    def run():
        for attempt in range(6):
            try:
                _send(job, link, art, duration)
                _mark(pid)
                LOG.info("telegram: posted %s", job["mix"].get("album"))
                return
            except Exception as ex:
                LOG.warning("telegram: post of %s failed (try %d): %s", job["mix"].get("album"), attempt + 1, ex)
                if "chat not found" in str(ex).lower() or "unauthorized" in str(ex).lower():
                    return
                time.sleep(30 * (attempt + 1))
    threading.Thread(target=run, daemon=True).start()
    return True


def send_test(job=None, link="", art=None, duration=None):
    """Synchronous, for the Settings page's Send test button. Doesn't mark anything posted."""
    if not configured():
        raise ValueError("Add the bot token and chat id first")
    if job:
        return _send(job, link, art, duration)
    return _call("sendMessage", dict(chat_id=chat_id(), text="✅ Mixmaster is connected. New mixes will be posted here."))
