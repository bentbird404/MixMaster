"""The welcome panel on the home page: its text (edited in Settings) and who has collapsed it.

Collapsed, it's a slim bar that opens again. Saving new text raises the version, so it opens for
everyone again, including people who collapsed it.
The text allows a little formatting: a blank line starts a paragraph, "- " starts a bullet,
**bold**, and [words](/page or https://link). Everything else is shown as typed.
"""
import json, os, re, threading

from markupsafe import Markup, escape

import settings

STATE = os.path.join(settings.DATA, ".mixmaster")
PATH, SEEN = os.path.join(STATE, "welcome.json"), os.path.join(STATE, "welcomed.json")
MAX = 4000
_lock = threading.Lock()

DEFAULT = """Listen to BBC electronic mixes here, without a VPN.

- **Best way to listen:** the Plexamp app, especially on Android. Every mix saved here is in the Plex music library too, so install Plexamp and sign in with your Plex account. If you can't see the library, [ask for access](/contact).
- **Play here:** find a mix in the list below and press ▶.
- **Request:** episodes marked Stream play straight from BBC Sounds and aren't in Plexamp. Press + to ask for one to be saved and split into tracks.
- **Track times:** mixes are split using the track times where they're known. Where a time is missing, it's estimated by sharing the gap evenly between the tracks around it, so some tracks won't start in exactly the right place.

Suggestions, problems or questions? [Send feedback](/contact)."""


def _load(path):
    try:
        d = json.load(open(path, encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(path, data):
    os.makedirs(STATE, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def get():
    d = _load(PATH)
    return dict(text=d.get("text", DEFAULT), version=int(d.get("version", 1)))


def update(text):
    """Save the text. True if it changed, which opens it for everyone again. Empty turns the panel off."""
    text = str(text or "").replace("\r\n", "\n").strip()
    if len(text) > MAX:
        raise ValueError(f"Keep the welcome message under {MAX} characters")
    with _lock:
        cur = get()
        if text == cur["text"]:
            return False
        _save(PATH, dict(text=text, version=cur["version"] + 1))
    return True


def is_open(name):
    return _load(SEEN).get(name) != get()["version"]


def set_open(name, version, on):
    """version: the one on the person's screen, so text saved since then still opens."""
    with _lock:
        d = _load(SEEN)
        if on:
            d.pop(name, None)
        else:
            d[name] = int(version)
        _save(SEEN, d)


def _inline(s):
    s = str(escape(s))
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    return re.sub(r"\[([^\]]+)\]\(((?:https?://|mailto:|/(?!/))[^\s()]*)\)", r'<a href="\2">\1</a>', s)


def html(text):
    out, items = [], []

    def flush():
        if items:
            out.append("<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>")
            items.clear()
    for block in re.split(r"\n\s*\n", text):
        para = []
        for line in block.split("\n"):
            if line.lstrip().startswith("- "):
                if para:
                    out.append("<p>" + "<br>".join(para) + "</p>")
                    para = []
                items.append(_inline(line.lstrip()[2:]))
            elif line.strip():
                flush()
                para.append(_inline(line.strip()))
        flush()
        if para:
            out.append("<p>" + "<br>".join(para) + "</p>")
    return Markup("".join(out))
