"""Login, accounts and roles.

- admin: everything. One account, from MIXMASTER_ADMIN_USER / MIXMASTER_ADMIN_PASSWORD
  in the server's .env (the password may be a werkzeug hash), plus a one-time code
  from an authenticator app (TOTP). The authenticator is enrolled at the first
  login; delete DATA/.mixmaster/admin_totp.json on the server to enrol again.
- viewer: may list finished mixes, listen to them, download their zip, and request
  episodes. Viewers sign up, confirm their email, then wait for the admin to approve.
  Kept in DATA/.mixmaster/users.json with hashed passwords.

Sessions are Flask's signed cookies. Every POST needs the session's CSRF token
(form field "csrf" or header X-CSRF; base.html adds the header to fetch calls).
MIXMASTER_AUTH=off turns all of this off (local development only).
"""
import base64, hashlib, hmac, json, os, re, secrets, struct, threading, time

from flask import abort, g, jsonify, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

import logging

import applog, mailer, settings

LOG = logging.getLogger("mixmaster")

ENABLED = os.environ.get("MIXMASTER_AUTH", "on").lower() not in ("off", "0", "false", "no")
ADMIN_USER = os.environ.get("MIXMASTER_ADMIN_USER", "admin").strip() or "admin"
ADMIN_PASSWORD = os.environ.get("MIXMASTER_ADMIN_PASSWORD", "")
SIGNUP = os.environ.get("MIXMASTER_SIGNUP", "on").lower() not in ("off", "0", "false", "no")
STATE = os.path.join(settings.DATA, ".mixmaster")
USERS = os.path.join(STATE, "users.json")
TOTP_FILE = os.path.join(STATE, "admin_totp.json")
SECRET_FILE = os.path.join(STATE, "secret_key")

# endpoints anyone may reach, and the ones a viewer may reach
PUBLIC = {"login", "login_otp", "signup", "confirm", "static", "healthz", "favicon", "apple_touch_icon",
          "podcast_all", "podcast_show", "podcast_ep"}   # podcast feeds check their own secret link
VIEWER = {"index", "logout", "account", "listen_page", "audio", "art", "zipped", "api_job",
          "api_latest", "api_show", "api_picker", "api_favourite", "api_like", "api_track_like", "liked_tracks_csv", "api_requests", "api_request_add",
          "shows_page", "show_page", "feeds_reset", "api_subscribe", "api_stream", "stream_audio", "api_lib_rows", "api_played", "api_welcome_hide"}
VIEWER_JOB = {"listen_page", "audio", "art", "zipped", "api_job"}   # only finished mixes

MAX_FAILS, WINDOW = 5, 15 * 60        # 5 wrong tries per 15 minutes, per IP and per name
CONFIRM_AGE = 48 * 3600               # email confirmation links last 2 days
_fails, _lock = {}, threading.Lock()
_ulock = threading.Lock()
USERNAME = re.compile(r"^[A-Za-z0-9._-]{2,32}$")
EMAIL = re.compile(r"^[^@\s<>,;\"]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,}$")
_signer = None


# ---------- setup ----------

def _secret_key():
    k = os.environ.get("MIXMASTER_SECRET_KEY", "").strip()
    if k:
        return k
    try:
        return open(SECRET_FILE, encoding="utf-8").read().strip()
    except FileNotFoundError:
        os.makedirs(STATE, exist_ok=True)
        k = secrets.token_hex(32)
        fd = os.open(SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(k)
        return k


def init(app, job_done):
    """job_done(jid) -> True if a viewer may see that job."""
    global _signer
    app.secret_key = _secret_key()
    _signer = URLSafeTimedSerializer(app.secret_key, salt="mixmaster-confirm")
    app.config.update(
        SESSION_COOKIE_NAME="mixmaster",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("MIXMASTER_SECURE_COOKIES", "0") == "1",
        PERMANENT_SESSION_LIFETIME=30 * 24 * 3600,
    )
    if os.environ.get("MIXMASTER_TRUST_PROXY", "0") == "1":   # behind cloudflared / a reverse proxy
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    for rule, fn, methods in (("/login", login_page, ["GET", "POST"]),
                              ("/login/code", login_otp, ["GET", "POST"]),
                              ("/logout", logout, ["POST"]),
                              ("/signup", signup, ["GET", "POST"]),
                              ("/confirm/<token>", confirm, ["GET"])):
        app.add_url_rule(rule, fn.__name__ if fn is not login_page else "login", fn, methods=methods)

    @app.before_request
    def _gate():
        g.user, g.role = current()
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            sent = request.headers.get("X-CSRF") or request.form.get("csrf") or ""
            if not hmac.compare_digest(sent, session.get("csrf", "")):
                return _deny(403, "Your session expired. Reload the page and try again.")
        ep = request.endpoint
        if ep in PUBLIC or not ENABLED:
            return None
        if not g.user:
            return _deny(401, "Please log in", login=True)
        if g.role == "admin":
            return None
        if ep not in VIEWER:
            return _deny(403, "Only the admin can do that")
        if ep in VIEWER_JOB and not job_done((request.view_args or {}).get("jid")):
            abort(404)

    @app.after_request
    def _headers(r):
        r.headers.setdefault("X-Frame-Options", "DENY")
        r.headers.setdefault("X-Content-Type-Options", "nosniff")
        r.headers.setdefault("Referrer-Policy", "same-origin")
        if request.endpoint not in ("static", "audio", "art", "zipped", "podcast_all", "podcast_show", "podcast_ep"):
            r.headers.setdefault("Cache-Control", "no-store")
        return r

    @app.context_processor
    def _ctx():
        admin = is_admin()
        return dict(user=g.get("user"), is_admin=admin, auth_on=ENABLED, csrf_token=csrf_token(),
                    **(_waiting() if admin else dict(pending_users=0, unconfirmed_users=0)))


def approval_on():
    return settings.get().get("require_approval", "on") != "off"


def set_approval(on):
    """Turn the approval step on or off. Turning it off lets in anyone already confirmed and waiting."""
    settings.update(dict(require_approval="on" if on else "off"))
    let_in = [] if on else [n for n, u in load_users().items() if u.get("status") == "pending"]
    for n in let_in:
        approve(n)
    return let_in


def _waiting():
    """Accounts the admin hasn't approved yet (confirmed, and still waiting on their email link)."""
    if not approval_on():   # nothing for the admin to do: confirming is enough
        return dict(pending_users=0, unconfirmed_users=0)
    st = [u.get("status") for u in load_users().values()]
    return dict(pending_users=st.count("pending") + st.count("unconfirmed"), unconfirmed_users=st.count("unconfirmed"))


def _deny(code, msg, login=False):
    if request.path.startswith("/api/"):
        return jsonify(error=msg), code
    if request.method != "GET":   # a form post: send them back to the page to try again
        if code == 403 and "expired" in msg:
            p = request.path
            return redirect(p if p in ("/login", "/signup", "/settings", "/users") else
                            "/users" if p.startswith("/users") else "/")
        return msg, code, {"Content-Type": "text/plain; charset=utf-8"}
    if login:
        return redirect(url_for("login", next=request.full_path.rstrip("?")))
    abort(code)


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def is_admin():
    return not ENABLED or g.get("role") == "admin"


def _next():
    n = request.values.get("next") or session.get("next") or "/"
    return n if n.startswith("/") and not n.startswith("//") and "\\" not in n else "/"


TRUST_PROXY = os.environ.get("MIXMASTER_TRUST_PROXY", "0") == "1"


def _ip():
    """Client IP for rate limits. Behind Cloudflare every visitor arrives from a few edge IPs,
    so use the address Cloudflare reports when the proxy is trusted."""
    cf = request.headers.get("CF-Connecting-IP", "").strip() if TRUST_PROXY else ""
    return "ip:" + (cf[:64] or request.remote_addr or "?")


# ---------- one-time codes (RFC 6238 TOTP: SHA-1, 30 s, 6 digits) ----------

def totp_code(secret, counter):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 15
    return "%06d" % ((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 1000000)


def totp_check(secret, code, last=-1):
    """The matching time step (to block reuse), or None. Allows ±1 step of clock drift."""
    code = re.sub(r"\D", "", code or "")
    if len(code) != 6:
        return None
    now = int(time.time() // 30)
    for c in (now - 1, now, now + 1):
        if c > last and hmac.compare_digest(totp_code(secret, c), code):
            return c
    return None


def _totp():
    try:
        return json.load(open(TOTP_FILE, encoding="utf-8"))
    except Exception:
        return {}


def totp_uri(secret):
    from urllib.parse import quote
    host = (mailer.PUBLIC_URL or request.host_url).split("//")[-1].strip("/")
    label = quote(f"Mixmaster ({host}):{ADMIN_USER}")
    return f"otpauth://totp/{label}?secret={secret}&issuer=Mixmaster&digits=6&period=30"


def qr_svg(text):
    import io, segno
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=5, border=2, dark="#000", light="#fff", xmldecl=False)
    return buf.getvalue().decode()


# ---------- users ----------

def _write_json(path, data):
    os.makedirs(STATE, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def load_users():
    try:
        u = json.load(open(USERS, encoding="utf-8"))
    except Exception:
        return {}
    stale = [n for n, v in u.items() if v.get("status") == "unconfirmed" and time.time() - v.get("ts", 0) > CONFIRM_AGE]
    if stale:   # unconfirmed signups expire with their link
        for n in stale:
            u.pop(n)
        _write_json(USERS, u)
    return u


def _stamp(pw_hash):
    """Changes when the password changes, so old sessions stop working."""
    return hashlib.sha256((pw_hash or "").encode()).hexdigest()[:12]


ADMIN_FILE = os.path.join(STATE, "admin_password.json")


def _env_hash():
    return ADMIN_PASSWORD if ADMIN_PASSWORD.startswith(("scrypt:", "pbkdf2:")) else "plain:" + ADMIN_PASSWORD


def _admin_hash():
    """The admin's password hash: one set on the Account page wins, until the .env password
    is changed (that's how to reset a forgotten admin password)."""
    try:
        d = json.load(open(ADMIN_FILE, encoding="utf-8"))
        if d.get("env") == _stamp(_env_hash()):
            return d["hash"]
    except Exception:
        pass
    return _env_hash()


def change_password(name, old, new, new2):
    """A logged-in user changes their own password. Returns the new hash."""
    r = check(name, old)
    if not r:
        raise ValueError("Your current password isn't right")
    if new != new2:
        raise ValueError("The two new passwords don't match")
    if len(new) < (12 if r[0] == "admin" else 8):
        raise ValueError(f"Use at least {12 if r[0] == 'admin' else 8} characters")
    if new == old:
        raise ValueError("That's the same as your current password")
    h = generate_password_hash(new)
    if r[0] == "admin":
        _write_json(ADMIN_FILE, dict(hash=h, env=_stamp(_env_hash()), changed=time.strftime("%Y-%m-%d")))
    else:
        with _ulock:
            u = load_users()
            u[name]["hash"] = h
            _write_json(USERS, u)
    _start_session(name, h)   # keeps this session; every other session is logged out
    return h


def current():
    name, stamp = session.get("user"), session.get("stamp")
    if not name:
        return None, None
    if name == ADMIN_USER and ADMIN_PASSWORD:
        return (name, "admin") if stamp == _stamp(_admin_hash()) else (None, None)
    u = load_users().get(name)
    if u and u.get("status") == "active" and stamp == _stamp(u["hash"]):
        return name, "viewer"
    return None, None


def check(name, password):
    """(role, hash, status) if the name and password are right, else None."""
    if name == ADMIN_USER and ADMIN_PASSWORD:
        h = _admin_hash()
        ok = hmac.compare_digest(password.encode(), h[6:].encode()) if h.startswith("plain:") else \
            check_password_hash(h, password)
        return ("admin", h, "active") if ok else None
    u = load_users().get(name)
    if u and check_password_hash(u["hash"], password):
        return "viewer", u["hash"], u.get("status", "active")
    check_password_hash(generate_password_hash("x"), password)   # same cost for unknown names
    return None


def locked(*keys):
    now = time.time()
    with _lock:
        for k in keys:
            _fails[k] = [t for t in _fails.get(k, []) if now - t < WINDOW]
        return any(len(_fails[k]) >= MAX_FAILS for k in keys)


def failed(*keys):
    with _lock:
        for k in keys:
            _fails.setdefault(k, []).append(time.time())


def cleared(*keys):
    with _lock:
        for k in keys:
            _fails.pop(k, None)


def _who(name):
    """A typed username, safe to log (anything odd, like a password in the wrong box, isn't)."""
    return name if USERNAME.match(name or "") else "(not a valid username)"


def _ip_log():
    return _ip()[3:]


def _start_session(name, pw_hash):
    LOG.info("login: %s signed in from %s", name, _ip_log())
    session.clear()
    session.permanent = True
    session.update(user=name, stamp=_stamp(pw_hash), csrf=secrets.token_urlsafe(24))


def _valid_new(name, email, password, password2, users):
    if not USERNAME.match(name):
        return "Usernames are 2 to 32 letters, numbers, dots, dashes or underscores"
    if name.lower() == ADMIN_USER.lower() or any(n.lower() == name.lower() for n in users):
        return "That username is taken"
    if not EMAIL.match(email):
        return "That email address doesn't look right"
    if any(u.get("email", "").lower() == email.lower() for u in users.values()):
        return "That email address already has an account"
    if len(password) < 8:
        return "Use a password of at least 8 characters"
    if password != password2:
        return "The two passwords don't match"
    return None


def user_email(name):
    return load_users().get(name, {}).get("email", "")


# admin actions (Users page)

def approve(name):
    with _ulock:
        u = load_users()
        if name not in u or u[name].get("status") == "active":
            return
        first = u[name].get("status") != "disabled"
        u[name]["status"] = "active"
        _write_json(USERS, u)
    if first:
        mailer.send(u[name].get("email"), "Your Mixmaster account is ready",
                    f"Hi {name},\n\nYour account has been approved. Log in here:\n"
                    f"{mailer.link('/login', request.host_url)}\n")


def disable(name):
    with _ulock:
        u = load_users()
        if name in u:
            u[name]["status"] = "disabled"
            _write_json(USERS, u)


TYPES = ("listener", "host")


def set_type(name, kind):
    """listener: requests wait for the admin (unless approval is off). host: requests are queued at once."""
    if kind not in TYPES:
        raise ValueError("Pick listener or host")
    with _ulock:
        u = load_users()
        if name not in u:
            raise ValueError("No such user")
        u[name]["type"] = kind
        _write_json(USERS, u)


def user_type(name):
    if name == ADMIN_USER or name == "admin" and not ENABLED:
        return "host"
    return (load_users().get(name) or {}).get("type") or "listener"


FAVS = os.path.join(os.path.dirname(USERS), "favourites.json")


def favourites(name=None):
    """Show names a user starred (BBC show names, e.g. "Radio 1's Essential Mix")."""
    name = name or g.get("user") or "admin"
    try:
        return json.load(open(FAVS, encoding="utf-8")).get(name, [])
    except Exception:
        return []


def set_favourite(show, on, name=None):
    name, show = name or g.get("user") or "admin", str(show or "").strip()[:200]
    if not show:
        raise ValueError("Pick a show")
    with _ulock:
        try:
            d = json.load(open(FAVS, encoding="utf-8"))
        except Exception:
            d = {}
        f = [x for x in d.get(name, []) if x != show]
        if on:
            f = (f + [show])[-50:]
        d[name] = f
        _write_json(FAVS, d)
    return f


WELCOMED = os.path.join(os.path.dirname(USERS), "welcomed.json")


def welcomed(name=None):
    """True once a user has hidden the welcome panel on the home page."""
    name = name or g.get("user") or "admin"
    try:
        return name in json.load(open(WELCOMED, encoding="utf-8"))
    except Exception:
        return False


def set_welcomed(name=None):
    name = name or g.get("user") or "admin"
    with _ulock:
        try:
            d = json.load(open(WELCOMED, encoding="utf-8"))
        except Exception:
            d = {}
        d[name] = time.strftime("%Y-%m-%d")
        _write_json(WELCOMED, d)


LIKES = os.path.join(os.path.dirname(USERS), "likes.json")


def likes():
    """{episode pid: [users]}. Only counts (and your own like) are ever shown."""
    try:
        return json.load(open(LIKES, encoding="utf-8"))
    except Exception:
        return {}


def set_like(pid, on, name=None):
    name = name or g.get("user") or "admin"
    with _ulock:
        d = likes()
        who = [u for u in d.get(pid, []) if u != name] + ([name] if on else [])
        if who:
            d[pid] = who
        else:
            d.pop(pid, None)
        _write_json(LIKES, d)
    return len(who)


TRACKS = os.path.join(os.path.dirname(USERS), "liked_tracks.json")


def liked_tracks(name=None):
    """A user's liked tracks, newest first: [{key, pid, job, artist, title, start, show, date, at}]."""
    name = name or g.get("user") or "admin"
    try:
        return json.load(open(TRACKS, encoding="utf-8")).get(name, [])
    except Exception:
        return []


def set_track_like(entry, on, name=None):
    name = name or g.get("user") or "admin"
    with _ulock:
        try:
            d = json.load(open(TRACKS, encoding="utf-8"))
        except Exception:
            d = {}
        lst = [x for x in d.get(name, []) if x["key"] != entry["key"]]
        if on:
            lst = ([dict(entry, at=time.time())] + lst)[:1000]
        d[name] = lst
        _write_json(TRACKS, d)


def delete_user(name):
    with _ulock:
        u = load_users()
        u.pop(name, None)
        _write_json(USERS, u)


def set_password(name, password):
    if len(password) < 8:
        raise ValueError("Use a password of at least 8 characters")
    with _ulock:
        u = load_users()
        if name not in u:
            raise ValueError("No such user")
        u[name]["hash"] = generate_password_hash(password)
        _write_json(USERS, u)


def add_user(name, email, password):
    """The admin adds an active user directly (no email confirmation)."""
    with _ulock:
        u = load_users()
        err = _valid_new(name, email, password, password, u)
        if err:
            raise ValueError(err)
        u[name] = dict(email=email, hash=generate_password_hash(password), status="active",
                       created=time.strftime("%Y-%m-%d"), ts=time.time())
        _write_json(USERS, u)


# ---------- pages ----------

def login_page():
    if not ENABLED:
        return redirect(_next())
    error = notice = None
    if request.method == "POST":
        name = (request.form.get("username") or "").strip()
        keys = (_ip(), "user:" + name.lower())
        if locked(*keys):
            error = "Too many wrong tries. Try again in 15 minutes."
            LOG.warning("login: %s locked out (too many wrong tries) from %s", _who(name), _ip_log())
        else:
            r = check(name, request.form.get("password") or "")
            if not r:
                failed(*keys)
                error = "Wrong username or password."
                LOG.warning("login: wrong username or password for %s from %s", _who(name), _ip_log())
            elif r[2] in ("unconfirmed", "pending", "disabled"):
                LOG.info("login: %s turned away (account %s) from %s", name, r[2], _ip_log())
                notice = {"unconfirmed": "Confirm your email first: open the link we sent you.",
                          "pending": "Your account is waiting for the admin to approve it. You'll get an email.",
                          "disabled": "This account has been turned off."}[r[2]]
            elif r[0] == "admin":
                nxt = _next()
                session.clear()
                session.update(otp_user=name, otp_stamp=_stamp(r[1]), otp_ts=time.time(),
                               next=nxt, csrf=secrets.token_urlsafe(24))
                return redirect(url_for("login_otp"))
            else:
                cleared(keys[1])
                _start_session(name, r[1])
                return redirect(_next())
    return render_template("login.html", error=error, notice=notice, next=_next(), signup_on=SIGNUP,
                           no_admin=not ADMIN_PASSWORD), (401 if error else 200)


def login_otp():
    """Second step for the admin: a code from the authenticator app (enrols it the first time)."""
    if not session.get("otp_user") or time.time() - session.get("otp_ts", 0) > 600 \
            or session.get("otp_stamp") != _stamp(_admin_hash()):
        session.pop("otp_user", None)
        return redirect(url_for("login"))
    t = _totp()
    enrol = not t.get("confirmed")
    if enrol and not session.get("otp_secret"):
        session["otp_secret"] = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    secret = session["otp_secret"] if enrol else t["secret"]
    error = None
    if request.method == "POST":
        keys = (_ip(), "otp:" + ADMIN_USER)
        if locked(*keys):
            error = "Too many wrong codes. Try again in 15 minutes."
        else:
            step = totp_check(secret, request.form.get("code"), -1 if enrol else t.get("last", -1))
            if step is None and not enrol and totp_check(secret, request.form.get("code")) is not None:
                error = "That code has already been used. Wait for the next one in your authenticator app."
            elif step is None:
                failed(*keys)
                LOG.warning("login: wrong one-time code for %s from %s", ADMIN_USER, _ip_log())
                error = "That code didn't match. Check the phone's clock is set automatically."
            else:
                cleared(*keys, "user:" + ADMIN_USER.lower())
                _write_json(TOTP_FILE, dict(secret=secret, confirmed=True, last=step,
                                            enrolled=time.strftime("%Y-%m-%d") if enrol else t.get("enrolled")))
                nxt = session.get("next") or "/"
                _start_session(ADMIN_USER, _admin_hash())
                return redirect(nxt)
    uri = totp_uri(secret) if enrol else None
    return render_template("login_otp.html", enrol=enrol, secret=secret if enrol else None,
                           qr=qr_svg(uri) if enrol else None, error=error), (401 if error else 200)


def logout():
    if session.get("user"):
        LOG.info("login: %s signed out", session["user"])
    session.clear()
    return redirect(url_for("login"))


def signup():
    if not ENABLED or not SIGNUP:
        abort(404)
    error = done = None
    f = request.form
    if request.method == "POST":
        if locked(_ip()):
            error = "Too many tries from here. Try again in 15 minutes."
        else:
            name, email = (f.get("username") or "").strip(), (f.get("email") or "").strip()
            with _ulock:
                users = load_users()
                error = _valid_new(name, email, f.get("password") or "", f.get("password2") or "", users)
                if not error:
                    users[name] = dict(email=email, hash=generate_password_hash(f["password"]),
                                       status="unconfirmed", created=time.strftime("%Y-%m-%d"), ts=time.time())
                    _write_json(USERS, users)
            if not error:
                applog.activity(name, f"signed up from {_ip_log()}")
                failed(_ip())    # counts toward the per-IP limit: 5 signups per 15 minutes
                tok = _signer.dumps(dict(u=name, e=email))
                mailer.send(email, "Confirm your Mixmaster account",
                            f"Hi {name},\n\nConfirm your email address to finish signing up:\n"
                            f"{mailer.link('/confirm/' + tok, request.host_url)}\n\n"
                            "The link works for 2 days. Then the admin approves your account "
                            "and you'll get another email.\n\nIf this wasn't you, ignore this email.\n")
                mailer.to_admin(f"Mixmaster: {name} signed up",
                                ((f"{name} <{email}> signed up and needs your approval.\n"
                                 "They've been sent a link to confirm their email. You'll get another email when they do, "
                                 "or approve them now if you know them.\n\n") if approval_on() else
                                (f"{name} <{email}> signed up. Approval is off, so they can log in as soon as "
                                 "they confirm their email.\n\n")) +
                                f"Users page:\n{mailer.link('/users', request.host_url)}\n")
                done = email
    return render_template("signup.html", error=error, done=done, form=f if error else {})


def confirm(token):
    try:
        d = _signer.loads(token, max_age=CONFIRM_AGE)
    except SignatureExpired:
        return render_template("message.html", title="Link expired",
                               text="That confirmation link has expired. Please sign up again."), 410
    except BadSignature:
        abort(404)
    with _ulock:
        u = load_users()
        me = u.get(d.get("u"))
        if not me or me.get("email") != d.get("e"):
            abort(404)
        fresh = me.get("status") == "unconfirmed"
        if fresh:
            me["status"] = "pending"
            _write_json(USERS, u)
    if fresh:
        applog.activity(d["u"], "confirmed their email")
    if fresh and not approval_on():
        approve(d["u"])
        mailer.to_admin(f"Mixmaster: {d['u']} joined",
                        f"{d['u']} <{d['e']}> confirmed their email and can now log in (approval is off).\n\n"
                        f"Turn them off or remove them here:\n{mailer.link('/users', request.host_url)}\n")
        return render_template("message.html", title="You're in",
                               text="Thanks, your email is confirmed and your account is ready.")
    if fresh:
        mailer.to_admin(f"Mixmaster: {d['u']} is waiting for approval",
                        f"{d['u']} <{d['e']}> signed up and confirmed their email.\n\n"
                        f"Approve or remove them here:\n{mailer.link('/users', request.host_url)}\n")
    text = ("Thanks, your email is confirmed. The admin will approve your account, and you'll get an email when you can log in."
            if me["status"] == "pending" else "Your email is already confirmed.")
    return render_template("message.html", title="Email confirmed", text=text)
