"""Mixmaster web app: BBC Sounds mix -> tagged raw file and/or split tracks."""
import io, logging, os, re, sys, zipfile

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, url_for

logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(asctime)s %(message)s")

import bbcparse, jobs, settings

ALLOW_FETCH = os.environ.get("MIXMASTER_ALLOW_FETCH", "1") == "1"
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1 GB uploads
jobs.load_all()

MIX_FIELDS = ("album", "artist", "year", "genre", "comments")


def _job(jid):
    return jobs.get(jid) or abort(404)


def _view(job):
    """Job JSON for the browser, plus computed fields."""
    d = dict(job)
    d["duration"] = jobs.duration(job)
    d["cue"] = jobs.cue_text(job)
    d["has_art"] = bool(jobs.art_path(job))
    d["outdir_host"] = settings.host_path(job["process"].get("outdir"))
    d["now"] = __import__("time").time()
    return d


# ---------- pages ----------

@app.get("/")
def index():
    return render_template("index.html", jobs=jobs.recent(), allow_fetch=ALLOW_FETCH)


@app.post("/new")
def new():
    f = request.files.get("html")
    url = (request.form.get("url") or "").strip()
    try:
        if f and f.filename:
            html = f.read().decode("utf-8", "replace")
        elif url and ALLOW_FETCH:
            html = bbcparse.fetch_page(url)
        else:
            return render_template("index.html", jobs=jobs.recent(), allow_fetch=ALLOW_FETCH,
                                   error="Upload the saved BBC Sounds page or paste its link."), 400
        mix = bbcparse.parse(html)
    except Exception as e:
        return render_template("index.html", jobs=jobs.recent(), allow_fetch=ALLOW_FETCH,
                               error=f"Couldn't read that page: {e}"), 400
    a = request.files.get("audio")
    job = jobs.create(mix, (a.filename, a) if a and a.filename else None)
    return redirect(url_for("job_page", jid=job["id"]))


@app.get("/job/<jid>")
def job_page(jid):
    job = _job(jid)
    return render_template("job.html", job=job, settings=settings.get())


@app.get("/job/<jid>/process")
def process_page(jid):
    return render_template("process.html", job=_job(jid))


@app.get("/about")
def about():
    return render_template("about.html", save_host=settings.save_root()[1],
                           work_host=settings.host_path(jobs.WORK))


@app.route("/settings", methods=["GET", "POST"])
def settings_page():
    saved, error = False, None
    if request.method == "POST":
        try:
            settings.update(request.form.to_dict())
            saved = True
        except ValueError as e:
            error = str(e)
    return render_template("settings.html", s=settings.get(), saved=saved, error=error,
                           host_dir=settings.HOST_DIR, deploy_dir=settings.DEPLOY_DIR)


@app.get("/healthz")
def healthz():
    return {"ok": True}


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
    return send_file(p, mimetype=mt, conditional=True)  # Range requests for seeking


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
    data = f.read()
    if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"):
        return jsonify(error="Use a JPEG or PNG image"), 400
    if data[:4] == b"\x89PNG":  # tags and cover.jpg expect JPEG: convert with ffmpeg
        import subprocess
        data = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-f", "image2",
                               "-c:v", "mjpeg", "-q:v", "2", "pipe:1"], input=data,
                              capture_output=True, check=True).stdout
    jobs.set_art(job, data)
    return jsonify(_view(job))


@app.post("/api/job/<jid>/tracks")
def api_tracks(jid):
    job = _job(jid)
    tracks = []
    for t in request.get_json(force=True).get("tracks", []):
        tracks.append(dict(artist=str(t.get("artist", "")).strip(),
                           title=str(t.get("title", "")).strip(),
                           start=max(0, int(float(t.get("start", 0))))))
    job["tracks"] = tracks
    jobs.save(job)
    return jsonify(_view(job))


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
