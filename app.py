"""Mixmaster web app: BBC Sounds mix -> tagged raw file and/or split tracks."""
import io, logging, os, re, sys, time, zipfile

from flask import Flask, Response, abort, g, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.exceptions import HTTPException

logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(asctime)s %(message)s")

import applog, artwork, auth, auto, bbcparse, catalog, cuenation, feeds, importer, jobs, mailer, requests_store, settings, stream, telegram, version, welcome

applog.install()
LOG = logging.getLogger("mixmaster")

AUDIO_CHUNK = 4 * 1024 * 1024   # bytes per audio Range reply (about 100 s of 320k AAC)
ALLOW_FETCH = os.environ.get("MIXMASTER_ALLOW_FETCH", "1") == "1"
app = Flask(__name__)
app.jinja_env.filters["hostpath"] = settings.host_path
app.jinja_env.filters["datetime"] = lambda ts: auto.datetime.fromtimestamp(ts, auto._tz()).strftime("%a %d %b, %H:%M")
app.jinja_env.filters["edition"] = lambda j: ("Imported" if j.get("import") else
                                              "Modified" if jobs.modified(j) else "Original")
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1 GB uploads
jobs.load_all()
jobs.start_queue()


def _done(jid):
    j = jobs.get(jid or "")
    return bool(j and j["process"]["state"] == "done")


auth.init(app, _done)


def _tg_parts(job):
    """(listen link, cover bytes, duration) for a Telegram post."""
    link = mailer.link(f"/job/{job['id']}/listen") if mailer.PUBLIC_URL else ""
    art = jobs.art_path(job)
    return link, (open(art, "rb").read() if art else None), jobs.duration(job)


def _did(what, once=0):
    """Log what the person making this request did (Settings → Logs, by user)."""
    applog.activity(_me(), what, once)


def _mix_name(job):
    return " · ".join(x for x in (job["mix"].get("artist"), job["mix"].get("album")) if x) or job["id"]


def _episode_name(pid):
    e = next((e for e in _known_episodes() if e["pid"] == pid), None)
    return f"{e['show']} · {e['title']} ({pid})" if e else pid


def _done_pids():
    return [j["source"].get("episode_pid") or j["id"] for j in jobs.library() if j["process"]["state"] == "done"]


jobs.ON_PROCESS_DONE.append(lambda job: job.get("import") or telegram.post_new(job, *_tg_parts(job)))   # not old mixes from the drop folder
jobs.ON_PROCESS_DONE.append(lambda job: feeds._load() and feeds.ensure([job]))   # chapters for podcast feeds
telegram.seed(_done_pids())   # set up from .env: only mixes finished from now on are posted
auto.start()
version.start()
importer.start()
cuenation.start()
artwork.start()

MIX_FIELDS = ("album", "artist", "year", "genre", "comments")


def _job(jid):
    return jobs.get(jid) or abort(404)


def _view(job):
    """Job JSON for the browser, plus computed fields."""
    if not auth.is_admin():   # viewers get what the listen page needs
        return dict(id=job["id"], mix=job["mix"], tracks=job["tracks"], duration=jobs.duration(job),
                    edition=app.jinja_env.filters["edition"](job))
    d = dict(job)
    d["duration"] = jobs.duration(job)
    d["cue"] = jobs.cue_text(job)
    d["has_art"] = bool(jobs.art_path(job))
    d["outdir_host"] = settings.host_path(job["process"].get("outdir"))
    d["now"] = __import__("time").time()
    return d


@app.errorhandler(Exception)
def _api_error(e):
    """Page scripts expect JSON, also when something goes wrong."""
    http = isinstance(e, HTTPException)
    if not request.path.startswith("/api/"):
        if http:
            return e
        raise e
    if http:
        return jsonify(error={404: "Not found: it may have been deleted", 413: "That file is too big"}.get(e.code, e.description)), e.code
    LOG.exception("%s %s failed", request.method, request.path)
    return jsonify(error=f"Something went wrong in Mixmaster: {type(e).__name__}: {e}"), 500


# ---------- pages ----------

def _lib_rows(lib):
    """Library rows: album, artist and date as edited, and whether a user asked for it
    (for a standard user: whether they did)."""
    requests_store.reconcile()
    reqs = requests_store.all_() if auth.is_admin() else requests_store.for_user(g.user)
    asked = {r["pid"] for r in reqs if r["status"] in ("pending", "approved", "done")}
    favs = set(auth.favourites())
    liked, me = auth.likes(), g.get("user") or "admin"
    rows = []
    for j in lib:
        m = j["mix"]
        # what the cue says (with any edits): album as the title, minus the "(date)" shown on its own line
        show = re.sub(r"\s*\(\d{4}-\d\d-\d\d\)$", "", m.get("album") or "") or m.get("brand")
        bbc_show = m.get("brand") or show or ""
        if j.get("import"):
            show = bbc_show
        pid = j["source"].get("episode_pid") or j["id"]
        who = liked.get(pid, [])
        rows.append(dict(j=j, show=show or "Episode", artist=jobs.episode_name(j), bbc_show=bbc_show,
                         date=m.get("date") or "", requested=j["source"].get("episode_pid") in asked,
                         fav=bbc_show in favs, pid=pid, likes=len(who), liked=me in who))
    return rows


def _lib_json(rows):
    """Library rows for the Episodes list on the home page (rendered in the browser)."""
    out = []
    for r in rows:
        j = r["j"]
        a, p = j["audio"]["state"], j["process"]["state"]
        state = "split" if p == "done" else "processing" if p in ("waiting", "running") else \
            "downloading" if a == "downloading" else "downloaded" if a == "ready" else "notdl"
        out.append(dict(id=j["id"], pid=r["pid"], show=r["show"], bbc_show=r["bbc_show"], title=r["artist"],
                        rel=r["date"], dl=j["process"].get("finished") or j["audio"].get("finished") or j["created"],
                        state=state, todo=bool(j.get("import")) and p != "done", audio=a == "ready", requested=r["requested"], likes=r["likes"], liked=r["liked"],
                        edition=app.jinja_env.filters["edition"](j), progress=j["audio"].get("progress") or 0,
                        out=(settings.host_path(j["process"].get("outdir")) or "") if auth.is_admin() else "",
                        album=j["mix"].get("album", "") if auth.is_admin() else ""))
    return out


def _my_lib():
    lib = jobs.library()
    return lib if auth.is_admin() else [j for j in lib if j["process"]["state"] == "done"]


@app.get("/api/episodes/library")
def api_lib_rows():
    """The library part of the home page's Episodes list, to refresh it without reloading the page."""
    return jsonify(_lib_json(_lib_rows(_my_lib())))


def _welcome():
    me, w = g.get("user") or "admin", welcome.get()
    return dict(html=welcome.html(w["text"]), version=w["version"], open=welcome.is_open(me)) if w["text"] else None


@app.get("/")
def index():
    return render_template("index.html", lib=_lib_json(_lib_rows(_my_lib())), favs=auth.favourites(),
                           picker=catalog.shows(), allow_fetch=ALLOW_FETCH, welcome=_welcome(),
                           me=g.get("user") or "")


@app.get("/maintenance")
def maintenance(error=None, status=200):
    """Admin: the queue, old mixes from the drop folder, and Add unlisted."""
    return render_template("maintenance.html", allow_fetch=ALLOW_FETCH, error=error,
                           import_host=settings.host_path(importer.ROOT)), status


@app.context_processor
def _stuck_ctx():
    """How many things on the Maintenance page have gone wrong, for the count on its tab."""
    if not auth.is_admin():
        return dict(stuck=0)
    return dict(stuck=sum(q["state"] == "failed" for q in list(jobs.QUEUE)) + bool(importer.STATUS["error"])
                + sum(i["state"] == "held" for i in list(importer.STATUS["items"])))


@app.post("/new")
def new():
    f = request.files.get("html")
    url = (request.form.get("url") or "").strip()
    a = request.files.get("audio")
    auto = request.form.get("auto") == "1"
    if auto and url and ALLOW_FETCH and not (f and f.filename) and not (a and a.filename):
        # same as "Queue selected": the queue fetches the page, downloads and splits
        pid = bbcparse.episode_pid(url)
        if not pid:
            return maintenance(error="Use a BBC Sounds episode link like https://www.bbc.co.uk/sounds/play/m0034bt8", status=400)
        return _queue_and_show(pid)
    try:
        if f and f.filename:
            html = f.read().decode("utf-8", "replace")
        elif url and ALLOW_FETCH:
            html = bbcparse.fetch_page(url)
        else:
            return maintenance(error="Upload the saved BBC Sounds page or paste its link.", status=400)
        mix = bbcparse.parse(html)
    except Exception as e:
        return maintenance(error=f"Couldn't read that page: {e}", status=400)
    existing = jobs.find_by_pid(mix.episode_pid)
    if existing and not auto:   # one version per episode: open the one we have
        return redirect(url_for("job_page", jid=existing["id"], existing=1))
    if not existing:
        existing = jobs.create(mix, (a.filename, a) if a and a.filename else None)
    if auto:
        return _queue_and_show(mix.episode_pid, f"{mix.brand}: {mix.episode_title}")
    return redirect(url_for("job_page", jid=existing["id"]))


def _known_episodes():
    """The latest list plus any show pages read for the show picker."""
    return (catalog.load_cache() or {}).get("episodes", []) + [x for _, eps in list(catalog._brand_cache.values()) for x in eps]


def _queue_and_show(pid, title=""):
    j = jobs.find_by_pid(pid)
    if j and j["process"]["state"] == "done":
        return redirect(url_for("job_page", jid=j["id"], existing=1))
    if not title:
        e = next((e for e in _known_episodes() if e["pid"] == pid), None)
        title = f"{e['show']}: {e['title']}" if e else pid
    jobs.queue_add([dict(pid=pid, title=title)], True)
    return redirect("/maintenance#queue")


@app.get("/job/<jid>")
def job_page(jid):
    job = _job(jid)
    mine = [t["key"] for t in auth.liked_tracks() if t["job"] == job["id"]]
    return render_template("job.html", job=job, settings=settings.get(), liked_tracks=mine,
                           lookup=cuenation.wants(job),
                           shows=_all_show_names(jobs.library()) if job.get("import") else [],
                           pid_key=job["source"].get("episode_pid") or job["id"])


@app.get("/job/<jid>/listen")
def listen_page(jid):
    job = _job(jid)
    if job["audio"]["state"] != "ready":
        return redirect(url_for("job_page", jid=jid))
    pid = job["source"].get("episode_pid") or job["id"]
    who = auth.likes().get(pid, [])
    mine = [t["key"] for t in auth.liked_tracks() if t["job"] == job["id"]]
    show = feeds.show_of(job)
    return render_template("listen.html", job=job, pid=pid, show=show, show_slug=feeds.slug(show), likes=len(who), liked=(g.get("user") or "admin") in who,
                           liked_tracks=mine, pid_key=pid or job["id"])


@app.get("/job/<jid>/process")
def process_page(jid):
    return render_template("process.html", job=_job(jid))


@app.get("/about")
def about():
    return render_template("about.html", save_host=settings.save_root()[1],
                           work_host=settings.host_path(jobs.WORK), import_host=settings.host_path(importer.ROOT))


@app.route("/settings", methods=["GET", "POST"])
def settings_page():
    saved, error = False, None
    tg = session.pop("tg_flash", None) or {}
    if request.method == "POST":
        try:
            settings.update(request.form.to_dict())
            saved = True
        except ValueError as e:
            error = str(e)
    return _settings(saved=saved, error=error, tg_msg=tg.get("msg"), tg_error=tg.get("error"),
                     tg_chats=tg.get("chats"))


@app.get("/api/logs")
def api_logs():
    n = max(50, min(int(request.args.get("n") or 500), 2000))
    lines, names = applog.recent(request.args.get("level", "INFO"), request.args.get("q", ""), n, request.args.get("user", ""))
    return jsonify(lines=lines, users=sorted(names | {auth.ADMIN_USER, *auth.load_users()}, key=str.lower))


def _settings(**kw):
    return render_template("settings.html", s=settings.get(), host_dir=settings.HOST_DIR,
                           deploy_dir=settings.DEPLOY_DIR, auto=auto.load(), next_auto=auto.next_run(),
                           tz=os.environ.get("TZ") or "UTC",
                           approve_requests=requests_store.needs_approval(), picker=catalog.shows(),
                           tg=telegram.summary(), public_url=mailer.PUBLIC_URL,
                           **{"wel_text": welcome.get()["text"], "feedback_to": mailer.configured() and mailer.ADMIN_EMAIL, **kw})


@app.get("/settings/<path:sub>")
def settings_sub(sub):
    """The Settings forms post to /settings/...; a reload or Back there shouldn't show an error."""
    return redirect(url_for("settings_page") + "#" + sub.split("/")[0])


def _tg_done(msg=None, error=None, chats=None):
    """Post/redirect/get: the result is shown on /settings, so a reload never re-posts."""
    session["tg_flash"] = dict(msg=msg, error=error, chats=chats)
    return redirect(url_for("settings_page") + "#telegram")


@app.post("/settings/telegram")
def settings_telegram():
    f, act = request.form, request.form.get("action", "save")
    try:
        if act == "save":
            telegram.update(dict(token=f.get("token", ""), chat_id=f.get("chat_id", ""),
                                 enabled=f.get("enabled", "off"), tracklist=f.get("tracklist", "off")))
            telegram.seed(_done_pids())
            return _tg_done("Saved")
        if act == "pick":
            telegram.update(dict(chat_id=f.get("chat_id", "")))
            telegram.seed(_done_pids())
            return _tg_done("Chat chosen. Press Send test to check it")
        if act == "find":
            tok = f.get("token", "").strip() or telegram.token()
            if not tok:
                raise ValueError("Paste the bot token first")
            if f.get("token", "").strip():
                telegram.update(dict(token=tok))
            chats = telegram.find_chats(tok)
            return _tg_done(chats=chats, error=None if chats else
                            "The bot hasn't seen any chats yet. In your group send /start (or any message "
                            "that mentions the bot), then press Find chats again within a day.")
        if act == "test":
            done = [j for j in jobs.library() if j["process"]["state"] == "done"]
            if f.get("sample") and done:
                telegram.send_test(done[0], *_tg_parts(done[0]))
                return _tg_done(f"Sent {done[0]['mix'].get('album')} as a sample")
            telegram.send_test()
            return _tg_done("Test message sent")
    except Exception as e:
        return _tg_done(error=str(e))
    return _tg_done()


@app.post("/settings/welcome")
def settings_welcome():
    text = request.form.get("text", "")
    try:
        changed = welcome.update(text)
    except ValueError as e:
        return _settings(wel_error=str(e), wel_text=text), 400
    if not changed:
        return _settings(wel_msg="No changes")
    return _settings(wel_msg="Saved. Everyone will see it next time" if text.strip() else "Saved. The panel is off")


@app.post("/settings/requests")
def settings_requests():
    on = request.form.get("value") == "on"
    n = requests_store.set_approval(on)
    msg = ("Requests wait for your approval" if on else "Requests are queued straight away"
           + (f"; queued {n} that were waiting" if n else ""))
    return _settings(req_msg=msg)


@app.route("/account", methods=["GET", "POST"])
def account():
    msg = err = None
    if request.method == "POST" and auth.ENABLED:
        f = request.form
        keys = (auth._ip(), "user:" + (g.user or "").lower())
        if auth.locked(*keys):
            err = "Too many wrong tries. Try again in 15 minutes."
        else:
            try:
                auth.change_password(g.user, f.get("old", ""), f.get("new", ""), f.get("new2", ""))
                _did("changed their password")
                msg = "Password changed. You've been logged out everywhere else."
            except ValueError as e:
                if "current password" in str(e):
                    auth.failed(*keys)
                err = str(e)
    me = g.get("user") or "admin"
    liked_pids = [p for p, who in auth.likes().items() if me in who]
    lib = [j for j in (jobs.find_by_pid(p) for p in liked_pids) if j and j["process"]["state"] == "done"]
    return render_template("account.html", msg=msg, error=err,
                           email=auth.user_email(g.user) if g.get("user") else "",
                           favs=auth.favourites(), all_shows=_all_show_names(jobs.library()),
                           liked_rows=_lib_rows(lib), tracks=auth.liked_tracks(), feed=_feed_urls()), (400 if err else 200)


@app.get("/account/liked-tracks.csv")
def liked_tracks_csv():
    """Your liked tracks as a CSV that playlist importers (TuneMyMusic, Soundiiz) understand."""
    import csv
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Title", "Artist", "Album", "Mix", "Date"])
    for t in auth.liked_tracks():
        w.writerow([t.get("title", ""), t.get("artist", ""), "", f"{t.get('show', '')} · {t.get('mix', '')}".strip(" ·"), t.get("date", "")])
    return app.response_class("\ufeff" + out.getvalue(), mimetype="text/csv",
                              headers={"Content-Disposition": 'attachment; filename="liked-tracks.csv"'})


@app.route("/users", methods=["GET", "POST"])
def users_page():
    msg = err = None
    if request.method == "POST":
        f, name = request.form, request.form.get("username", "").strip()
        try:
            act = f.get("action")
            if act == "approve":
                auth.approve(name); msg = f"Approved {name}"
            elif act == "type":
                auth.set_type(name, f.get("value", "")); msg = f"{name} is now a {f.get('value')}"
            elif act == "disable":
                auth.disable(name); msg = f"Turned off {name}"
            elif act == "delete":
                auth.delete_user(name); feeds.drop(name); msg = f"Removed {name}"
            elif act == "password":
                auth.set_password(name, f.get("password", "")); msg = f"Changed {name}'s password"
            elif act == "approval":
                on = f.get("value") == "on"
                let_in = auth.set_approval(on)
                msg = ("Approval is on: new users wait for you here" if on else
                       "Approval is off: new users can log in once they confirm their email"
                       + (f". Let in {', '.join(let_in)}, who were waiting" if let_in else ""))
            elif act == "add":
                auth.add_user(name, f.get("email", "").strip(), f.get("password", "")); msg = f"Added {name}"
            if msg:
                _did(f"changed users: {msg}")
        except ValueError as e:
            err = str(e)
    users = sorted(auth.load_users().items(), key=lambda kv: ({"pending": 0, "unconfirmed": 1, "active": 2}.get(kv[1].get("status"), 3), kv[0].lower()))
    return render_template("users.html", users=users, msg=msg, error=err, admin_user=auth.ADMIN_USER,
                           mail_ok=mailer.configured(), admin_email=mailer.ADMIN_EMAIL,
                           signup_on=auth.SIGNUP, approval_on=auth.approval_on()), (400 if err else 200)


@app.post("/settings/auto")
def settings_auto():
    f = request.form
    try:
        act = f.get("action")
        if act == "add":
            auto.add_show(f.get("show", ""), f.get("brand", ""))
        elif act == "remove":
            auto.remove_show(f.get("show", ""))
        elif act == "time":
            auto.set_time(f.get("time", ""))
            auto.set_every(f.get("every", "24"))
        elif act == "run":
            return _settings(auto_msg=auto.run())
        return redirect(url_for("settings_page") + "#auto")
    except ValueError as e:
        return _settings(auto_error=str(e)), 400


@app.get("/api/shows")
def api_shows():
    """Show names (and BBC brand ids) from the latest list, for the auto-download picker."""
    seen = {}
    for e in (catalog.load_cache() or {}).get("episodes", []):
        seen.setdefault(e["show"], e.get("brand", ""))
    for sh in catalog.shows():
        if sh.get("title"):
            seen.setdefault(sh["title"], sh["brand"])
    return jsonify(sorted(([k, v] for k, v in seen.items() if k), key=lambda x: x[0].lower()))


@app.post("/api/tracklike")
def api_track_like():
    """Like (or unlike) one track of a finished mix. Only you see your liked tracks."""
    b = request.get_json(force=True)
    if b.get("key") and not b.get("on"):   # remove from the Account page list
        auth.set_track_like(dict(key=str(b["key"])), False)
        return jsonify(ok=True)
    j = jobs.get(str(b.get("job") or ""))
    if not j or (not auth.is_admin() and j["process"]["state"] != "done"):
        return jsonify(error="No such mix"), 404
    try:
        t = j["tracks"][int(b.get("i"))]
    except (ValueError, TypeError, IndexError):
        return jsonify(error="No such track"), 400
    pid = j["source"].get("episode_pid") or j["id"]
    m = j["mix"]
    entry = dict(key=f"{pid}:{int(t.get('start') or 0)}", pid=pid, job=j["id"], artist=t.get("artist", ""),
                 title=t.get("title", ""), start=int(t.get("start") or 0), show=m.get("brand") or m.get("album", ""),
                 date=m.get("date", ""), mix=m.get("artist", ""))
    auth.set_track_like(entry, bool(b.get("on")))
    return jsonify(ok=True, key=entry["key"])


@app.post("/api/like")
def api_like():
    b = request.get_json(force=True)
    pid = str(b.get("pid") or "")
    j = jobs.find_by_pid(pid)
    if not j or (not auth.is_admin() and j["process"]["state"] != "done"):
        return jsonify(error="No such episode"), 404
    return jsonify(likes=auth.set_like(pid, bool(b.get("on"))), liked=bool(b.get("on")))


def _all_show_names(lib):
    names = {j["mix"].get("brand") for j in lib}
    names |= {e.get("show") for e in (catalog.load_cache() or {}).get("episodes", [])}
    names |= {s.get("title") for s in catalog.shows()}
    return sorted((n for n in names if n), key=str.lower)


@app.post("/api/favourites")
def api_favourite():
    b = request.get_json(force=True)
    try:
        return jsonify(favourites=auth.set_favourite(b.get("show"), bool(b.get("on"))))
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.post("/api/welcome")
def api_welcome():
    """Remember whether this person has the welcome panel open or collapsed."""
    d = request.get_json(silent=True) or {}
    try:
        version_seen = int(d.get("version"))
    except (TypeError, ValueError):
        return jsonify(error="Reload the page and try again"), 400
    welcome.set_open(g.get("user") or "admin", version_seen, bool(d.get("open")))
    return jsonify(ok=True)


_feedback = {}   # user -> times of recent messages
FEEDBACK_MAX, FEEDBACK_WINDOW = 5, 3600


@app.route("/contact", methods=["GET", "POST"])
def contact():
    """Feedback, emailed to the admin. Sent while the person waits, so they're only thanked if it went."""
    me = g.get("user") or "admin"
    email, text, error = auth.user_email(me) or "", "", None
    if request.method == "POST":
        text = (request.form.get("message") or "").strip()
        recent = [t for t in _feedback.get(me, []) if time.time() - t < FEEDBACK_WINDOW]
        if not text:
            error = "Write a message first"
        elif len(text) > 5000:
            error = "Keep it under 5,000 characters"
        elif len(recent) >= FEEDBACK_MAX:
            error = "You've sent a few messages already. Try again in an hour."
        else:
            try:
                mailer.send_now(mailer.ADMIN_EMAIL, f"Mixmaster feedback from {me}",
                                f"{text}\n\n--\nFrom: {me}{f' <{email}>' if email else ''}\n"
                                f"Browser: {(request.user_agent.string or 'unknown')[:300]}\n", reply_to=email)
            except Exception as e:
                LOG.warning("feedback from %s wasn't sent: %s", me, e)
                error = "Your message couldn't be sent. It's still here, so please try again later."
            else:
                _feedback[me] = recent + [time.time()]
                _did("sent feedback")
                return redirect(url_for("contact", sent=1))
    return render_template("contact.html", sent=request.args.get("sent") == "1" and not error, email=email,
                           message=text, error=error), (400 if error else 200)


@app.get("/api/requests")
def api_requests():
    requests_store.reconcile()
    if auth.is_admin():
        return jsonify(_admin_requests())
    me = g.user
    return jsonify([dict(r, users=[me]) for r in requests_store.for_user(me)])


@app.post("/api/requests")
def api_request_add():
    b = request.get_json(force=True)
    pid = bbcparse.episode_pid(b.get("pid") or b.get("url"))
    if not pid:
        return jsonify(error="Use a BBC Sounds episode link like https://www.bbc.co.uk/sounds/play/m0034bt8"), 400
    if not auth.is_admin():
        if pid in catalog.hidden():
            return jsonify(error="That episode isn't available to request"), 400
        if len([r for r in requests_store.for_user(g.user) if r["status"] == "pending"]) >= 10:
            return jsonify(error="You have 10 requests waiting already"), 429
        if not requests_store.allowed(g.user):
            return jsonify(error="That's a lot of requests. Try again later."), 429
    requests_store.note_request(g.user or "admin")
    info = dict(title="", show="", image="", released="", expires="")   # never trust names sent by the browser
    e = next((e for e in _known_episodes() if e["pid"] == pid), None)
    if e:
        info.update(title=e["title"], show=e["show"], image=e["image"], released=e["released"],
                    expires=e.get("expires") or "")
    elif not jobs.find_by_pid(pid) and not any(r["pid"] == pid for r in requests_store.all_()):
        # a link that isn't in the latest list: read its BBC page once (one try, no retries)
        try:
            m = bbcparse.parse(bbcparse.http_get(f"https://www.bbc.co.uk/sounds/play/{pid}", tries=1).decode("utf-8", "replace"))
            if m.episode_pid != pid:
                raise ValueError("not an episode page")
            info.update(title=m.episode_title, show=m.brand, released=m.date,
                        image=m.image_url.replace(bbcparse.ART_RECIPE, catalog.THUMB))
        except Exception:
            return jsonify(error="Couldn't find that episode on BBC Sounds"), 400
    try:
        r, msg = requests_store.add(g.user or "admin", pid, **info)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    _did(f"requested {r['show'] or 'an episode'} · {r['title'] or pid} ({pid})")
    return jsonify(ok=True, message=msg)


def _admin_requests():
    """All requests, with where each approved one has got to in the queue."""
    queue = {q["pid"]: q for q in jobs.QUEUE}
    out = []
    for r in requests_store.all_():
        r = dict(r)
        if r["status"] == "approved":
            q = queue.get(r["pid"])
            r["progress"] = (("Failed: " + (q.get("error") or "")[:120]) if q["state"] == "failed" else q["state"]) \
                if q else "Not in the queue"
            r["stuck"] = not q or q["state"] == "failed"
        out.append(r)
    return out


@app.post("/api/requests/<rid>")
def api_request_decide(rid):
    b = request.get_json(force=True)
    a = b.get("action")
    r = next((r for r in requests_store.all_() if r["id"] == rid), None)
    if r and a in ("remove", "retry", "approve", "decline"):
        did = {"remove": "removed", "retry": "retried", "approve": "approved", "decline": "declined"}[a]
        _did(f"{did} the request for {r['show']} · {r['title'] or r['pid']} (from {', '.join(r['users'])})")
    if a == "remove":
        requests_store.remove(rid)
    elif a == "retry":
        requests_store.retry(rid)
    elif a in ("approve", "decline"):
        requests_store.decide(rid, a == "approve", b.get("note", ""))
    return jsonify(_admin_requests())


@app.get("/favicon.ico")
def favicon():   # browsers and feed readers ask for this at the root
    return send_file(os.path.join(app.static_folder, "icons", "favicon.ico"), mimetype="image/x-icon", max_age=86400)


@app.get("/apple-touch-icon.png")
@app.get("/apple-touch-icon-precomposed.png")
def apple_touch_icon():
    return send_file(os.path.join(app.static_folder, "icons", "apple-touch-icon.png"), mimetype="image/png", max_age=86400)


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/api/version")
def api_version():
    """This build's commit, and whether its branch on GitHub has newer commits."""
    return jsonify(running=version.info(), update=version.check(force=request.args.get("force") == "1"),
                   deploy_dir=os.environ.get("DEPLOY_DIR", ""))


@app.context_processor
def _version_ctx():
    return dict(build=version.info(), build_update=version.cached())


# ---------- shows and podcast feeds ----------

def _me():
    return g.get("user") or "admin"


def _shows():
    """{slug: show} for every show with a mix you can listen to, plus the shows in the picker."""
    lib = jobs.library()
    if not auth.is_admin():
        lib = [j for j in lib if j["process"]["state"] == "done"]
    picker = {s.get("title"): s["brand"] for s in catalog.shows() if s.get("title")}
    out = {}
    for name in {feeds.show_of(j) for j in lib} | set(picker):
        if not name:
            continue
        mixes = [j for j in lib if feeds.show_of(j) == name]
        ready = feeds.ready(mixes)
        out[feeds.slug(name)] = dict(name=name, slug=feeds.slug(name), brand=picker.get(name, ""), mixes=mixes,
                                     ready=len(ready), art=next((j["id"] for j in ready if jobs.art_path(j)), None),
                                     latest=ready[0]["mix"].get("date") if ready else "")
    return out


def _feed_base():
    return mailer.PUBLIC_URL or request.url_root.rstrip("/")


def _podcasts_ok(name=None):
    """Podcast feeds are for hosts (and the admin) only."""
    return auth.user_type(name or _me()) == "host"


def _feed_urls(show_slug=None):
    if not _podcasts_ok():
        return None
    tok = feeds.token_for(_me())
    base = f"{_feed_base()}/podcast/{tok}"
    from urllib.parse import quote
    urls = dict(all=f"{base}/all.xml", show=f"{base}/show/{show_slug}.xml" if show_slug else "")
    return dict(urls, overcast={k: "overcast://x-callback-url/add?url=" + quote(v, safe="") for k, v in urls.items() if v})


@app.get("/shows")
def shows_page():
    favs = set(auth.favourites())
    shows = sorted(_shows().values(), key=lambda s: (s["name"] not in favs, s["name"].lower()))
    return render_template("shows.html", shows=shows, favs=favs, feed=_feed_urls())


@app.get("/shows/<show_slug>")
def show_page(show_slug):
    sh = _shows().get(show_slug) or abort(404)
    rows = sorted(_lib_rows(sh["mixes"]), key=lambda r: (r["date"], r["j"]["created"]), reverse=True)
    return render_template("show.html", sh=sh, rows=rows, fav=sh["name"] in auth.favourites(),
                           feed=_feed_urls(show_slug), allow_fetch=ALLOW_FETCH)


@app.post("/api/subscribe")
def api_subscribe():
    """Subscribing to a show's feed: make it a favourite and download its new episodes automatically."""
    if not _podcasts_ok():
        return jsonify(error="Podcast feeds are for hosts"), 403
    sh = _shows().get(feeds.slug(str(request.get_json(force=True).get("show") or "")))
    if not sh:
        return jsonify(error="No such show"), 404
    auth.set_favourite(sh["name"], True)
    brand = sh["brand"] or next((e.get("brand") for e in (catalog.load_cache() or {}).get("episodes", [])
                                 if e.get("show") == sh["name"] and e.get("brand")), "")
    try:
        auto.add_show(sh["name"], brand, by=_me())
        msg = "Added to your favourites. New episodes will be downloaded automatically when BBC puts them out."
    except ValueError:   # already auto-downloaded
        msg = "Added to your favourites. New episodes of this show are already downloaded automatically."
    return jsonify(ok=True, message=msg)


@app.post("/account/feeds/reset")
def feeds_reset():
    if _podcasts_ok():
        feeds.token_for(_me(), reset=True)
        _did("reset their podcast links")
    return redirect(url_for("account") + "#podcasts")


def _feed_user(token):
    """The user behind a feed link, if they can still log in."""
    u = feeds.user_for(token)
    if not u:
        return None
    if u == auth.ADMIN_USER or not auth.ENABLED:
        return u
    ok = (auth.load_users().get(u) or {}).get("status") == "active" and _podcasts_ok(u)
    return u if ok else None   # listeners' links stop working; they work again if made a host


def _rss(body):
    return app.response_class(body, mimetype="application/rss+xml",
                              headers={"Cache-Control": "private, max-age=300", "X-Robots-Tag": "noindex"})


@app.route("/podcast/<token>/all.xml", methods=["GET", "HEAD"])
def podcast_all(token):
    _feed_user(token) or abort(404)
    lst = feeds.ready()
    feeds.ensure(lst[:30])
    base = _feed_base()
    return _rss(feeds.rss("Mixmaster: all mixes", "Every mix in Mixmaster, with a chapter for each track.",
                          lst, base, token, request.url, all_shows=True,
                          image_url=f"{base}/static/icons/podcast.png"))


@app.route("/podcast/<token>/show/<name>", methods=["GET", "HEAD"])
def podcast_show(token, name):
    _feed_user(token) or abort(404)
    show_slug, ext = os.path.splitext(name)
    lst = [j for j in feeds.ready() if feeds.slug(feeds.show_of(j)) == show_slug]
    if ext == ".jpg":   # the show's cover: its latest mix's art
        art = next((jobs.art_path(j) for j in lst if jobs.art_path(j)), None) or abort(404)
        return send_file(art, mimetype="image/jpeg", max_age=3600)
    if ext != ".xml":
        abort(404)
    known = {feeds.slug(s.get("title")) for s in catalog.shows() if s.get("title")}
    if not lst and show_slug not in known:
        abort(404)
    title = feeds.show_of(lst[0]) if lst else next(s["title"] for s in catalog.shows() if feeds.slug(s.get("title")) == show_slug)
    feeds.ensure(lst[:30])
    base = _feed_base()
    return _rss(feeds.rss(title, f"{title}, from Mixmaster, with a chapter for each track.", lst, base, token,
                          request.url, image_url=f"{base}/podcast/{token}/show/{show_slug}.jpg" if lst else f"{base}/static/icons/podcast.png"))


@app.route("/podcast/<token>/ep/<name>", methods=["GET", "HEAD"])
def podcast_ep(token, name):
    user = _feed_user(token) or abort(404)
    jid, _, kind = name.partition(".")
    job = jobs.get(jid)
    if not job or job["process"]["state"] != "done" or job["audio"]["state"] != "ready":
        abort(404)
    if kind == "jpg":
        p = jobs.art_path(job) or abort(404)
        return send_file(p, mimetype="image/jpeg", max_age=3600)
    if kind == "chapters.json":
        return jsonify(feeds.chapters_json(job))
    p, mime = feeds.enclosure(job)
    if kind not in ("m4a", "mp3") or not p:
        abort(404)
    if request.method == "GET":   # apps fetch a mix in many parts: one line per mix every 6 hours
        applog.activity(user, f"got {_mix_name(job)} in a podcast app", once=6 * 3600)
    resp = send_file(p, mimetype=mime, conditional=True, etag=True)   # whole file, with Range for seeking
    resp.headers["Cache-Control"] = "private, no-transform"
    return resp


# ---------- files ----------

@app.get("/job/<jid>/art.jpg")
def art(jid):
    p = jobs.art_path(_job(jid))
    return send_file(p, mimetype="image/jpeg", max_age=0) if p else abort(404)


@app.get("/job/<jid>/audio")
def audio(jid):
    job = _job(jid)
    if job["audio"]["state"] != "ready":
        abort(404)
    p = jobs.audio_path(job)
    mt = "audio/mpeg" if p.endswith(".mp3") else "audio/mp4"
    # Answer an open-ended Range ("bytes=N-", what players send) with at most AUDIO_CHUNK bytes; the
    # player asks again for the next part. One request then can't hold a server thread, and a long-lived
    # connection, for a whole mix while a phone sits locked: proxies, VPNs and mobile networks drop
    # those, and with nothing to fall back on playback stopped.
    m = re.fullmatch(r"bytes=(\d+)-", request.headers.get("Range", "").strip())
    if m:
        start = int(m.group(1))
        request.environ["HTTP_RANGE"] = f"bytes={start}-{start + AUDIO_CHUNK - 1}"
    resp = send_file(p, mimetype=mt, conditional=True)  # Range requests for seeking
    resp.headers["Cache-Control"] = "private, no-transform"
    return resp


@app.get("/job/<jid>/cue")
def cue(jid):
    job = _job(jid)
    name = os.path.splitext(jobs.raw_name(job, ".m4a"))[0] + ".cue"
    return send_file(io.BytesIO(jobs.cue_text(job).encode()), mimetype="text/plain",
                     as_attachment=request.args.get("dl") == "1", download_name=name)


@app.get("/job/<jid>/zip")
def zipped(jid):
    job = _job(jid)
    out = job["process"].get("outdir")
    if job["process"]["state"] != "done" or not out or not os.path.isdir(out):
        abort(409)
    _did(f"downloaded {_mix_name(job)}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for root, _, files in os.walk(out):
            for fn in files:
                p = os.path.join(root, fn)
                z.write(p, os.path.relpath(p, os.path.dirname(out)))
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=os.path.basename(out) + ".zip")


# ---------- API ----------

@app.get("/api/job/<jid>")
def api_job(jid):
    return jsonify(_view(_job(jid)))


@app.post("/api/job/<jid>/mix")
def api_mix(jid):
    job = _job(jid)
    body = request.get_json(force=True)
    for k in MIX_FIELDS:
        if k in body:
            job["mix"][k] = str(body[k]).strip()
    if job.get("import"):   # no BBC page to say which show and date it is: they follow the edits
        m = job["mix"]
        if "brand" in body:
            m["brand"] = str(body["brand"]).strip()
        d = re.search(r"\((\d{4}-\d\d-\d\d)\)$", m["album"])
        m["date"] = d.group(1) if d else m["year"]
        if d:
            m["year"] = d.group(1)[:4]
        job["art"].pop("looked", None)   # and for artwork
        if (job["import"].get("cuenation") or {}).get("state") == "none":
            del job["import"]["cuenation"]   # look it up again with the new details
    jobs.save(job)
    return jsonify(_view(job))


@app.post("/api/job/<jid>/mix/revert")
def api_mix_revert(jid):
    job = _job(jid)
    job["mix"] = dict(job["orig"]["mix"])
    jobs.save(job)
    jobs.revert_art(job)
    return jsonify(_view(job))


@app.post("/api/job/<jid>/art")
def api_art(jid):
    job = _job(jid)
    f = request.files.get("art")
    if not f:
        abort(400)
    tmp = os.path.join(jobs.wdir(jid), "art.upload")
    f.save(tmp)
    try:
        if not artwork.chosen(job, tmp):
            return jsonify(error="That image couldn't be read"), 400
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return jsonify(_view(job))


@app.route("/api/job/<jid>/art/find", methods=["GET", "POST"])
def api_art_find(jid):
    """POST starts looking; GET says how it's going."""
    job = _job(jid)
    if request.method == "POST":
        artwork.search(job)
    return jsonify(dict(_view(job), search=artwork.SEARCHES.get(jid) or dict(running=False)))


@app.post("/api/job/<jid>/art/remove")
def api_art_remove(jid):
    job = _job(jid)
    if not job["art"].get("found"):
        return jsonify(error="Only artwork that was found online can be removed"), 400
    if job["process"]["state"] in ("waiting", "running"):
        return jsonify(error="Wait until the mix has finished splitting"), 409
    artwork.remove(job)
    return jsonify(_view(job))


def _start(v):
    """Whole seconds, except times from an imported cue or track files, which are finer."""
    s = round(max(0.0, float(v)), 3)
    return int(s) if s == int(s) else s


@app.post("/api/job/<jid>/tracks")
def api_tracks(jid):
    job = _job(jid)
    tracks = []
    for t in request.get_json(force=True).get("tracks", []):
        tracks.append(dict(artist=str(t.get("artist", "")).strip(),
                           title=str(t.get("title", "")).strip(),
                           start=_start(t.get("start", 0)),
                           **({"est": True} if t.get("est") is True else {})))
    job["tracks"] = tracks
    jobs.save(job)
    return jsonify(_view(job))


@app.post("/api/job/<jid>/tracks/parse")
def api_tracks_parse(jid):
    """A pasted tracklist or cue sheet as tracks, for the editor. Nothing is saved."""
    job = _job(jid)
    ts = importer.pasted(str(request.get_json(force=True).get("text") or "")[:200000], jobs.duration(job) or 0)
    if not ts:
        return jsonify(error="I couldn't find a tracklist in that. It needs one track per line, like: 12:30 Artist - Title"), 400
    return jsonify(tracks=ts)


@app.post("/api/job/<jid>/cuenation")
def api_cuenation(jid):
    job = _job(jid)
    try:
        msg = cuenation.look_up(job)
    except Exception as e:
        LOG.warning("cuenation: %s", e)
        return jsonify(error=f"Couldn't reach CueNation: {e}"), 502
    return jsonify(dict(_view(job), message=msg, wants=cuenation.wants(job)))


@app.post("/api/import/split")
def api_import_split():
    """Split every mix whose times were filled in and that needs nothing else. One at a time, in the background."""
    n = 0
    for j in list(jobs.JOBS.values()):
        im = j.get("import")
        if im and im.get("ready") and not im.get("pending") and j["process"]["state"] == "idle":
            im["pending"] = True
            jobs.save(j)
            n += 1
    importer.check_now()
    return jsonify(ok=True, queued=n)


@app.post("/api/job/<jid>/tracks/revert")
def api_tracks_revert(jid):
    job = _job(jid)
    job["tracks"] = [dict(t) for t in job["orig"]["tracks"]]
    jobs.save(job)
    return jsonify(_view(job))


@app.post("/api/job/<jid>/options")
def api_options(jid):
    job = _job(jid)
    mode = request.get_json(force=True).get("mode")
    if mode in ("split", "raw", "both"):
        job["options"]["mode"] = mode
        jobs.save(job)
    return jsonify(_view(job))


@app.post("/api/job/<jid>/download")
def api_download(jid):
    job = _job(jid)
    jobs.start_download(job)
    return jsonify(_view(job))


@app.post("/api/job/<jid>/cancel")
def api_cancel(jid):
    job = _job(jid)
    jobs.cancel(job)
    return jsonify(_view(job))


@app.post("/api/job/<jid>/go")
def api_go(jid):
    job = _job(jid)
    jobs.start_process(job)
    return jsonify(_view(job))


@app.post("/api/job/<jid>/delete")
def api_delete(jid):
    job = _job(jid)
    _did(f"deleted {_mix_name(job)}")
    removed = jobs.delete(job, files=bool(request.get_json(force=True).get("files")))
    return jsonify(ok=True, removed=removed)


# ---------- streaming episodes that aren't downloaded ----------

def _streamable(pid):
    if not bbcparse.PID_RE.fullmatch(pid or "") or not ALLOW_FETCH:
        abort(404)
    if not auth.is_admin() and pid in catalog.hidden():
        abort(404)


@app.get("/api/stream/<pid>")
def api_stream(pid):
    """Name, tracks, duration and art of a BBC episode, for the player."""
    _streamable(pid)
    try:
        d = stream.info(pid)
    except Exception as e:
        LOG.warning("stream info %s: %s", pid, e)
        return jsonify(error="Couldn't read the episode from BBC Sounds"), 502
    return jsonify({k: d[k] for k in ("pid", "name", "show", "title", "date", "duration", "art", "tracks")})


@app.get("/stream/<pid>/audio")
def stream_audio(pid):
    """The episode's audio, live from BBC through the server. ?t= starts that many seconds in."""
    _streamable(pid)
    try:
        body = stream.open_audio(pid, request.args.get("t", 0, type=int))
    except Exception as e:
        return jsonify(error=str(e)), 503
    return Response(body, mimetype="audio/aac", direct_passthrough=True,
                    headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.post("/api/played")
def api_played():
    """The player says playback really started (opening a page already fetches some audio, so that doesn't count)."""
    mid = str(request.get_json(force=True).get("id") or "")
    if mid.startswith("bbc:"):
        _streamable(mid[4:])
        _did(f"streamed {_episode_name(mid[4:])}", once=1800)
    else:
        job = _job(mid)
        if not auth.is_admin() and not _done(mid):
            abort(404)
        _did(f"played {_mix_name(job)}", once=1800)
    return jsonify(ok=True)


@app.get("/api/library")
def api_library():
    return jsonify([_summary(j) for j in jobs.library()])


def _summary(j):
    return dict(id=j["id"], pid=j["source"].get("episode_pid"), artist=j["mix"]["artist"],
                album=j["mix"]["album"], audio=j["audio"]["state"], process=j["process"]["state"],
                has_art=bool(jobs.art_path(j)), image=j["source"].get("image_url"),
                created=j["created"])


@app.get("/api/latest")
def api_latest():
    data = dict(catalog.fetch(force=request.args.get("refresh") == "1" and auth.is_admin()))
    return jsonify(_episode_list(data))


@app.get("/api/show/<brand>")
def api_show(brand):
    """One show's episodes, for the show picker in Request an Episode."""
    try:
        eps = catalog.brand_episodes(brand, force=request.args.get("refresh") == "1" and auth.is_admin())
        data = dict(fetched=time.time(), episodes=eps, errors=[])
    except ValueError:
        abort(404)
    except Exception as e:
        data = dict(fetched=time.time(), episodes=[], errors=[f"Couldn't read the show's page ({e})"])
    out = _episode_list(data)
    out["show"] = next((s.get("title", "") for s in catalog.shows() if s["brand"] == brand), "")
    return jsonify(out)


def _episode_list(data):
    """Mark episodes as saved/queued/hidden; a standard user gets a slim copy without hidden ones."""
    have = {j["source"].get("episode_pid"): j for j in jobs.library()}
    queued = {q["pid"]: q["state"] for q in jobs.QUEUE}
    hide = catalog.hidden()
    eps = []
    for e in data.get("episodes", []):
        e = dict(e, days_left=catalog.days_left(e.get("expires")))
        j = have.get(e["pid"])
        if j:
            e["job"] = dict(id=j["id"], audio=j["audio"]["state"], process=j["process"]["state"])
        if e["pid"] in queued:
            e["queued"] = queued[e["pid"]]
        e["hidden"] = e["pid"] in hide
        eps.append(e)
    if not auth.is_admin():
        eps = [e for e in eps if not e["hidden"]]
        mine = {r["pid"]: r["status"] for r in requests_store.for_user(g.user)}
        eps = [dict(pid=e["pid"], show=e["show"], title=e["title"], synopsis=e["synopsis"], image=e["image"],
                    released=e["released"], airs=e.get("airs", ""), duration=e["duration"], days_left=e["days_left"],
                    job=e["job"]["id"] if e.get("job") and e["job"]["process"] == "done" else None,
                    requested=mine.get(e["pid"]))
               for e in eps]
        data = dict(fetched=data.get("fetched"), errors=[])
    data = dict(data, episodes=eps)
    return data


@app.get("/api/picker")
def api_picker():
    catalog.name_missing()
    return jsonify(catalog.shows())


@app.post("/settings/shows")
def settings_shows():
    n = catalog.set_shows(request.form.get("shows", ""))
    return _settings(shows_msg=f"{n} show{'' if n == 1 else 's'} in the picker")


@app.post("/api/latest/hide")
def api_latest_hide():
    b = request.get_json(force=True)
    catalog.set_hidden(b.get("pids") or [], bool(b.get("hide")))
    return jsonify(ok=True)


@app.get("/api/import")
def api_import():
    """The drop folder for old mixes: what's in it, and imported mixes that need finishing."""
    return jsonify(importer.view())


@app.post("/api/import/check")
def api_import_check():
    importer.check_now()
    return jsonify(ok=True)


@app.get("/api/queue")
def api_queue():
    if jobs.QUEUE and not jobs.queue_running():
        jobs._start_worker()   # the worker stopped: start it again (failed items wait for Start)
    return jsonify(jobs.queue_view())


@app.post("/api/queue/start")
def api_queue_start():
    jobs.queue_kick()
    return jsonify(jobs.queue_view())


@app.post("/api/queue")
def api_queue_add():
    body = request.get_json(force=True)
    n = jobs.queue_add(body.get("items") or [], body.get("process"))
    if n:
        _did(f"added {n} episode{'' if n == 1 else 's'} to the queue")
    return jsonify(added=n, queue=jobs.queue_view())


@app.post("/api/queue/remove")
def api_queue_remove():
    key = request.get_json(force=True).get("key", "")
    for q in list(jobs.QUEUE):
        if q["pid"] == key and q.get("job") and q["state"] == "downloading":
            j = jobs.get(q["job"])
            if j:
                jobs.cancel(j)
    jobs.queue_remove(key)
    return jsonify(jobs.queue_view())


@app.post("/api/queue/retry")
def api_queue_retry():
    jobs.queue_retry(request.get_json(force=True).get("pid", ""))
    return jsonify(jobs.queue_view())


@app.get("/api/vpn")
def api_vpn():
    return jsonify(settings.vpn_status())


@app.post("/api/vpn/save")
def api_vpn_save():
    body = request.get_json(force=True)
    if not settings.control_ok():
        return jsonify(error="The app can't write its control folder. Mount ./control (see compose.yaml) and run deploy/install.sh."), 409
    running = jobs.busy()
    if running and not body.get("force"):
        return jsonify(error=f"{len(running)} download or processing job is running; saving restarts the app and stops it.",
                       busy=True), 409
    try:
        settings.write_vpn(body)
    except (KeyError, ValueError) as e:
        return jsonify(error=str(e)), 400
    settings.request_restart()
    return jsonify(ok=True, helper=settings.helper_installed())


@app.post("/api/vpn/reconnect")
def api_vpn_reconnect():
    try:
        settings.vpn_reconnect()
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8095)), threaded=True)
