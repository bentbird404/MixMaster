"""Job state + background work: download, raw save, split.

Each job lives in <WORK>/<id>/ with job.json, the source audio and cover art,
so jobs survive container restarts (anything mid-run is marked interrupted).
"""
import json, os, re, shutil, subprocess, threading, time, uuid, logging

import bbcparse, splitter, settings

LOG = logging.getLogger("mixmaster")
DATA = os.environ.get("MIXMASTER_DATA", "/data/mixes")
WORK = os.environ.get("MIXMASTER_WORK", os.path.join(DATA, ".work"))

CD_SHOW = "Mix CDs"   # what imported mixes with no radio show are filed under (as their "show")

_lock = threading.RLock()
JOBS = {}      # id -> dict (the job.json content)
PROCS = {}     # id -> running ffmpeg Popen (for cancel)
CANCEL = set() # ids asked to cancel
ON_PROCESS_DONE = []   # callbacks(job) after a job finishes splitting/saving


# ---------- persistence ----------

def wdir(jid):
    return os.path.join(WORK, jid)


def save(job):
    with _lock:
        path = os.path.join(wdir(job["id"]), "job.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(job, f, indent=1)
        os.replace(tmp, path)


OLD_ALBUM = re.compile(r"\((\d{4}-\d{2}-\d{2})\) (.+)")


def _new_album_name(job):
    """Album names used to be "(date) Show"; they are now "Show (date)"."""
    for m in (job["mix"], (job.get("orig") or {}).get("mix") or {}):
        o = OLD_ALBUM.fullmatch(m.get("album") or "")
        if o:
            m["album"] = f"{o.group(2)} ({o.group(1)})"


def load_all():
    os.makedirs(WORK, exist_ok=True)
    for jid in os.listdir(WORK):
        p = os.path.join(WORK, jid, "job.json")
        try:
            job = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        # anything that was running when the container stopped is not running now
        if job["audio"]["state"] == "downloading":
            job["audio"].update(state="failed", error="Interrupted by a restart; download again")
        if job["process"]["state"] in ("waiting", "running"):
            job["process"].update(state="failed", error="Interrupted by a restart; press Go again")
        _new_album_name(job)
        JOBS[jid] = job
        save(job)


def get(jid):
    return JOBS.get(jid)


def recent(n=30):
    return sorted(JOBS.values(), key=lambda j: j["created"], reverse=True)[:n]


# ---------- creating ----------

def _mix_fields(mix):
    return dict(album=mix.album_title, artist=mix.artist, year=mix.date[:4],
                genre=settings.get()["default_genre"], comments=mix.comments,
                date=mix.date, brand=mix.brand)


def create(mix, upload=None):
    """mix: bbcparse.Mix. upload: (filename, fileobj) or None."""
    jid = uuid.uuid4().hex[:10]
    os.makedirs(wdir(jid))
    mixd = _mix_fields(mix)
    tracks = [dict(artist=t.performer, title=t.title, start=t.start, **({"est": True} if t.est else {}))
              for t in mix.tracks]
    job = dict(
        id=jid, created=time.time(),
        source=dict(page_url=mix.page_url, episode_pid=mix.episode_pid,
                    version_pid=mix.version_pid, image_url=mix.image_url,
                    duration=mix.duration),
        mix=mixd, tracks=tracks,
        orig=dict(mix=dict(mixd), tracks=[dict(t) for t in tracks]),
        art=dict(state="fetching", custom=False),
        audio=dict(state="none", file=None, kind=None, duration=None, progress=0,
                   started=None, finished=None, error=None, log=[]),
        options=dict(mode=settings.get()["default_mode"]),
        process=dict(state="idle", step="", done=0, total=0, started=None,
                     finished=None, error=None, log=[], outdir=None, outputs=[]),
    )
    if upload:
        name, fobj = upload
        ext = os.path.splitext(name)[1].lower() or ".mp3"
        dest = os.path.join(wdir(jid), "source" + ext)
        fobj.save(dest)
        job["audio"].update(state="ready", file=os.path.basename(dest), kind="upload",
                            duration=probe_duration(dest), finished=time.time())
    JOBS[jid] = job
    save(job)
    threading.Thread(target=_fetch_art, args=(job,), daemon=True).start()
    LOG.info("job %s created: %s / %s (%d tracks)", jid, mixd["artist"], mixd["album"], len(tracks))
    return job


def create_local(mixd, tracks, stage, info):
    """A mix from the drop folder (importer.py). stage(dir) puts its audio in dir and returns
    (audio file name, parts, cover bytes or None). parts: tracks that were already split, as
    [{file, start, end}], used as they are instead of cutting the mix. info: see importer.py."""
    jid = uuid.uuid4().hex[:10]
    os.makedirs(wdir(jid))
    try:
        audio, parts, art = stage(wdir(jid))
        dur = probe_duration(os.path.join(wdir(jid), audio))
        if art:
            for n in ("cover.orig.jpg", "cover.jpg"):
                with open(os.path.join(wdir(jid), n), "wb") as f:
                    f.write(art)
        job = dict(
            id=jid, created=time.time(), parts=parts,
            source=dict(page_url="", episode_pid=None, version_pid=None, image_url="", duration=dur),
            mix=mixd, tracks=tracks, orig=dict(mix=dict(mixd), tracks=[dict(t) for t in tracks]),
            art=dict(state="ready" if art else "none", custom=False),
            audio=dict(state="ready", file=audio, kind="import", duration=dur, progress=1,
                       started=None, finished=time.time(), error=None, log=[]),
            options=dict(mode=settings.get()["default_mode"]),
            process=dict(state="idle", step="", done=0, total=0, started=None,
                         finished=None, error=None, log=[], outdir=None, outputs=[]),
        )
        job["import"] = info
        save(job)
    except BaseException:
        shutil.rmtree(wdir(jid), ignore_errors=True)
        raise
    JOBS[jid] = job
    return job


def _fetch_art(job):
    try:
        data = bbcparse.http_get(job["source"]["image_url"], log=LOG.info)
        open(os.path.join(wdir(job["id"]), "cover.orig.jpg"), "wb").write(data)
        if not job["art"]["custom"]:
            shutil.copyfile(os.path.join(wdir(job["id"]), "cover.orig.jpg"),
                            os.path.join(wdir(job["id"]), "cover.jpg"))
        job["art"]["state"] = "ready"
    except Exception as e:
        job["art"].update(state="failed", error=str(e))
    save(job)


def art_path(job):
    p = os.path.join(wdir(job["id"]), "cover.jpg")
    return p if os.path.exists(p) else None


def set_art(job, data):
    open(os.path.join(wdir(job["id"]), "cover.jpg"), "wb").write(data)
    job["art"].update(state="ready", custom=True)
    save(job)


def revert_art(job):
    orig = os.path.join(wdir(job["id"]), "cover.orig.jpg")
    cur = os.path.join(wdir(job["id"]), "cover.jpg")
    if os.path.exists(orig):
        shutil.copyfile(orig, cur)
    elif os.path.exists(cur):
        os.remove(cur)
    job["art"]["custom"] = False
    save(job)


# ---------- helpers ----------

def probe_duration(path):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", path],
                             capture_output=True, text=True, timeout=60).stdout.strip()
        return float(out)
    except Exception:
        return None


def duration(job):
    return job["audio"]["duration"] or job["source"]["duration"]


def audio_path(job):
    f = job["audio"]["file"]
    return os.path.join(wdir(job["id"]), f) if f else None


def raw_name(job, ext):
    album = job["mix"]["album"]
    m = re.match(r"\((\d{4}-\d{2}-\d{2})\)\s*(.+)", album)
    base = f"01 {m.group(2)} ({m.group(1)})" if m else f"01 {album}"
    return splitter.safe(base) + ext


def episode_name(job):
    """What a mix is called within its show: the guest, plus the title if it isn't just "Show (date)"."""
    m = job["mix"]
    artist, album, brand = m.get("artist") or "", m.get("album") or "", m.get("brand") or ""
    if not job.get("import") or re.search(r"\(\d{4}(-\d\d-\d\d)?\)$", album) and album.rsplit(" (", 1)[0].lower() == brand.lower():
        return artist
    if brand and re.match(re.escape(brand) + r"(:| \d+:) ", album, re.I):   # "Series: Title", "Series 13: Title"
        album = album[len(brand):].lstrip(": ")
    return " – ".join(x for x in (artist, album) if x)


def out_dir(job):
    m = job["mix"]
    album = re.sub(r"^\((\d{4}-\d{2}-\d{2})\)\s*(.+)$", r"\2 (\1)", m["album"])
    return os.path.join(settings.save_root()[0], splitter.safe(f"{m['artist']} - {album}"))


def busy():
    """Jobs that a container restart would interrupt."""
    return [j for j in JOBS.values()
            if j["audio"]["state"] == "downloading" or j["process"]["state"] in ("waiting", "running")]


def cue_text(job, file_name=None):
    m, ext = job["mix"], ".m4a"
    if job["audio"]["file"]:
        ext = os.path.splitext(job["audio"]["file"])[1]
    file_name = file_name or raw_name(job, ext)
    ftype = "MP3" if file_name.lower().endswith(".mp3") else "MP4"
    q = lambda s: '"' + str(s).replace('"', "'") + '"'
    out = []
    if m.get("genre"):
        out.append(f"REM GENRE {q(m['genre'])}")
    if m.get("year"):
        out.append(f"REM DATE {m['year']}")
    if m.get("comments"):
        out.append(f"REM COMMENT {q(' '.join(m['comments'].split()))}")
    out += [f"PERFORMER {q(m['artist'])}", f"TITLE {q(m['album'])}", f"FILE {q(file_name)} {ftype}"]
    for i, t in enumerate(job["tracks"], 1):
        out += [f"  TRACK {i:02d} AUDIO", f"    PERFORMER {q(t['artist'])}",
                f"    TITLE {q(t['title'])}", f"    INDEX 01 {bbcparse.cue_time(t['start'])}"]
    return "\n".join(out) + "\n"


def _jlog(job, section, msg):
    job[section]["log"].append(time.strftime("%H:%M:%S ") + msg)
    job[section]["log"] = job[section]["log"][-200:]
    LOG.info("job %s %s: %s", job["id"], section, msg)


# ---------- download ----------

def start_download(job):
    with _lock:
        if job["audio"]["state"] in ("downloading", "ready"):
            return False
        CANCEL.discard(job["id"])
        job["audio"].update(state="downloading", progress=0, started=time.time(),
                            finished=None, error=None, log=[])
        save(job)
    threading.Thread(target=_download, args=(job,), daemon=True).start()
    return True


def _run_ffmpeg(job, args, on_progress=None):
    """Run ffmpeg with -progress; returns (returncode, stderr). Honours cancel."""
    cmd = ["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-progress", "pipe:1", "-nostats"] + args
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    PROCS[job["id"]] = p
    try:
        for line in p.stdout:
            if line.startswith("out_time_us=") and on_progress:
                try:
                    on_progress(int(line.split("=")[1]) / 1e6)
                except ValueError:
                    pass
        p.wait()
        return p.returncode, p.stderr.read()
    finally:
        PROCS.pop(job["id"], None)


def _download(job):
    a = job["audio"]
    dest = os.path.join(wdir(job["id"]), "source.m4a")
    part = dest + ".part.m4a"
    total = job["source"]["duration"] or 1
    last_save = [0]

    def prog(sec):
        a["progress"] = min(sec / total, 0.999)
        if time.time() - last_save[0] > 2:
            last_save[0] = time.time()
            save(job)

    delay = 15
    try:
        for attempt in range(1, 5):
            _jlog(job, "audio", "Asking BBC for the stream" + (f" (attempt {attempt})" if attempt > 1 else ""))
            href = bbcparse.stream_url(job["source"]["version_pid"], log=lambda m: _jlog(job, "audio", m))
            if job["id"] in CANCEL:
                raise InterruptedError
            _jlog(job, "audio", "Downloading 320k AAC stream (no re-encode)")
            rc, err = _run_ffmpeg(job, ["-reconnect", "1", "-reconnect_on_network_error", "1",
                                        "-reconnect_streamed", "1", "-reconnect_delay_max", "30",
                                        "-rw_timeout", "60000000", "-i", href, "-vn", "-c", "copy",
                                        "-movflags", "+faststart", part], prog)
            if job["id"] in CANCEL:
                raise InterruptedError
            if rc == 0:
                os.replace(part, dest)
                a.update(state="ready", file="source.m4a", kind="bbc", progress=1,
                         duration=probe_duration(dest), finished=time.time())
                _jlog(job, "audio", "Download complete")
                save(job)
                return
            _jlog(job, "audio", f"Download broke: {err.strip()[-200:]}")
            if attempt < 4:
                _jlog(job, "audio", f"Retrying in {delay}s with a fresh link")
                for _ in range(delay):
                    if job["id"] in CANCEL:
                        raise InterruptedError
                    time.sleep(1)
                delay *= 2
        raise RuntimeError("Download failed after 4 attempts")
    except InterruptedError:
        a.update(state="cancelled", progress=0, error=None)
        _jlog(job, "audio", "Download cancelled")
    except Exception as e:
        a.update(state="failed", error=str(e))
        _jlog(job, "audio", f"Download failed: {e}")
    finally:
        if os.path.exists(part):
            os.remove(part)
        save(job)


# ---------- processing ----------

def _spread_times(job):
    """Mixes read before start times were estimated can hold tracks with no length: fix those from BBC's
    times. Times changed by hand are left alone."""
    if job.get("import"):   # estimated when it was imported
        return
    orig = (job.get("orig") or {}).get("tracks") or []
    starts = [int(t["start"]) for t in job["tracks"]]
    if starts != [int(t["start"]) for t in orig] or starts != sorted(starts):
        return
    n = 0
    for i, (start, est) in enumerate(bbcparse.spread(starts, duration(job))):
        if est and start != starts[i]:
            n += 1
            for t in (job["tracks"][i], orig[i]):
                t.update(start=start, est=True)
    if n:
        _jlog(job, "process", f"Estimated the start of {n} track{'' if n == 1 else 's'} with no time of {'its' if n == 1 else 'their'} own")
        save(job)


def start_process(job):
    with _lock:
        if job["process"]["state"] in ("waiting", "running"):
            return False
        CANCEL.discard(job["id"])
        job["process"].update(state="waiting", step="Starting", done=0, total=0,
                              started=time.time(), finished=None, error=None, log=[], outputs=[])
        save(job)
    if job["audio"]["state"] in ("none", "failed", "cancelled"):
        start_download(job)
    threading.Thread(target=_process, args=(job,), daemon=True).start()
    return True


def cancel(job):
    CANCEL.add(job["id"])
    p = PROCS.get(job["id"])
    if p and p.poll() is None:
        p.terminate()


def _process(job):
    pr = job["process"]
    try:
        if job["audio"]["state"] == "downloading":
            pr["step"] = "Downloading audio"
            _jlog(job, "process", "Waiting for the download to finish")
            while job["audio"]["state"] == "downloading":
                time.sleep(1)
        if job["id"] in CANCEL or job["audio"]["state"] == "cancelled":
            raise InterruptedError
        if job["audio"]["state"] != "ready":
            raise RuntimeError(f"No audio: {job['audio'].get('error') or job['audio']['state']}")
        pr["state"] = "running"
        _spread_times(job)
        src = audio_path(job)
        ext = os.path.splitext(src)[1].lower()
        mode = job["options"]["mode"]
        out = out_dir(job)
        os.makedirs(out, exist_ok=True)
        pr["outdir"] = out
        art = None
        if art_path(job):
            art = open(art_path(job), "rb").read()
            open(os.path.join(out, "cover.jpg"), "wb").write(art)
            pr["outputs"].append("cover.jpg")
        meta = dict(job["mix"])
        meta["total"] = len(job["tracks"])

        if mode in ("raw", "both"):
            pr["step"] = "Saving the raw mix"
            name = raw_name(job, ext)
            _jlog(job, "process", f"Saving {name} (untouched audio)")
            shutil.copyfile(src, os.path.join(out, name))  # copyfile: no chmod on SMB
            splitter.tag_file(os.path.join(out, name), meta, None, art, whole=True)
            cue = os.path.splitext(name)[0] + ".cue"
            open(os.path.join(out, cue), "w", encoding="utf-8").write(cue_text(job, name))
            pr["outputs"] += [name, cue]
            save(job)

        if mode in ("split", "both"):
            fmt = settings.get()["split_format"]
            tracks = job["tracks"]
            pr["total"] = len(tracks)
            tdir = os.path.join(out, "tracks")
            os.makedirs(tdir, exist_ok=True)
            end_all = duration(job)
            for i, t in enumerate(tracks):
                if job["id"] in CANCEL:
                    raise InterruptedError
                pr["step"] = f"Splitting track {i + 1} of {len(tracks)}"
                end = tracks[i + 1]["start"] if i + 1 < len(tracks) else None
                if end is not None and end <= t["start"]:
                    _jlog(job, "process", f"Skipping track {i + 1}: it has no length")
                    pr["done"] = i + 1
                    continue
                if end_all and t["start"] >= end_all:
                    _jlog(job, "process", f"Skipping track {i + 1}: starts after the end of the audio")
                    pr["done"] = i + 1
                    continue
                dest = splitter.track_path(tdir, i + 1, t, fmt, ext)
                own = next((p for p in job.get("parts") or [] if p["start"] == t["start"] and p["end"] == end), None)
                if own:   # it came already split: use that file, not a cut from the joined mix
                    one = os.path.join(wdir(job["id"]), own["file"])
                    dest = splitter.track_path(tdir, i + 1, t, fmt, os.path.splitext(one)[1])
                    args = ["-i", one]
                else:
                    args = ["-i", src, "-ss", str(t["start"])]
                    if end is not None:
                        args += ["-to", str(end)]
                args += ["-map", "0:a", "-map_metadata", "-1"]
                if fmt == "mp3" and os.path.splitext(args[1])[1] != ".mp3":
                    args += ["-c:a", "libmp3lame", "-b:a", "320k"]
                else:
                    args += ["-c", "copy"]
                rc, err = _run_ffmpeg(job, args + [dest])
                if job["id"] in CANCEL:
                    raise InterruptedError
                if rc != 0:
                    raise RuntimeError(f"ffmpeg failed on track {i + 1}: {err.strip()[-200:]}")
                splitter.tag_file(dest, meta, dict(t, no=i + 1), art)
                pr["done"] = i + 1
                save(job)
            pr["outputs"].append(f"tracks/ ({len(tracks)} files)")
        pr.update(state="done", step="Done", finished=time.time())
        _jlog(job, "process", f"Done. Saved to {out}")
        for cb in ON_PROCESS_DONE:
            try:
                cb(job)
            except Exception as e:
                LOG.warning("after-process hook failed: %s", e)
    except InterruptedError:
        pr.update(state="cancelled", step="Cancelled", finished=time.time())
        _jlog(job, "process", "Cancelled")
    except Exception as e:
        pr.update(state="failed", step="Failed", error=str(e), finished=time.time())
        _jlog(job, "process", f"Failed: {e}")
    finally:
        save(job)


# ---------- library: one entry per episode ----------

def modified(job):
    """True if the mix info, tracks or art were changed from what BBC gave."""
    o = job.get("orig") or {}
    return bool(job["art"].get("custom") or job["mix"] != o.get("mix", job["mix"])
                or job["tracks"] != o.get("tracks", job["tracks"]))


def _rank(j):
    """A finished copy of an episode beats a newer unfinished one."""
    return j["process"]["state"] == "done", j["created"]


def find_by_pid(pid):
    """The mix for an episode. Imported mixes have no episode id: their own id stands in for it."""
    if pid in JOBS and not JOBS[pid]["source"].get("episode_pid"):
        return JOBS[pid]
    hits = [j for j in JOBS.values() if pid and j["source"].get("episode_pid") == pid]
    return max(hits, key=_rank) if hits else None


def library():
    """One job per episode (the finished one if there is one), newest first."""
    best = {}
    for j in JOBS.values():
        pid = j["source"].get("episode_pid") or j["id"]
        if pid not in best or _rank(j) > _rank(best[pid]):
            best[pid] = j
    return sorted(best.values(), key=lambda j: j["created"], reverse=True)


def delete(job, files=False):
    """Remove a job (and, if asked, its saved output folder). Returns what was removed."""
    removed = []
    cancel(job)
    for _ in range(20):
        if job["id"] not in PROCS:
            break
        time.sleep(0.25)
    queue_remove(job["id"])
    shutil.rmtree(wdir(job["id"]), ignore_errors=True)
    removed.append("working files")
    out = job["process"].get("outdir")
    if files and out and os.path.isdir(out):
        root = os.path.realpath(settings.DATA)
        real = os.path.realpath(out)
        if real.startswith(root + os.sep) and real != root:
            shutil.rmtree(real, ignore_errors=True)
            removed.append(out)
    JOBS.pop(job["id"], None)
    LOG.info("job %s deleted (%s)", job["id"], ", ".join(removed))
    return removed


# ---------- queue: download (and optionally process) one after another ----------

QFILE = os.path.join(settings.DATA, ".mixmaster", "queue.json")
QUEUE = []        # [{"pid", "url", "title", "process", "job": id|None, "state", "error", "by"}]
_qwake = threading.Event()
ON_QUEUE_DONE = []   # callbacks(queue_item, job) after a queued episode finishes


_qsave_lock = threading.Lock()


def _qsave():
    # the worker and web requests both save; one at a time, or they trip over the same temp file
    with _qsave_lock:
        os.makedirs(os.path.dirname(QFILE), exist_ok=True)
        with open(QFILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(list(QUEUE), f)
        os.replace(QFILE + ".tmp", QFILE)


def queue_add(items, process, by=""):
    """items: [{"pid", "url", "title", "after"?: don't start before this time}]. Skips episodes already queued. by: who asked (shown in the queue)."""
    added = 0
    with _lock:
        queued = {q["pid"] for q in QUEUE}
        for it in items:
            pid = it.get("pid") or ""
            failed = next((q for q in QUEUE if q["pid"] == pid and q["state"] == "failed"), None)
            if failed:   # queueing a failed episode again retries it
                failed.update(state="waiting", error=None, process=bool(process) or failed["process"])
                added += 1
                continue
            if not bbcparse.PID_RE.fullmatch(pid) or pid in queued:
                continue
            QUEUE.append(dict(pid=pid, url=f"https://www.bbc.co.uk/sounds/play/{pid}",
                              title=str(it.get("title", ""))[:200], process=bool(process),
                              job=None, state="waiting", error=None, by=by,
                              after=float(it.get("after") or 0)))
            queued.add(pid)
            added += 1
        _qsave()
    _qwake.set()
    return added


def queue_remove(key):
    """key: episode pid or job id."""
    with _lock:
        QUEUE[:] = [q for q in QUEUE if q["pid"] != key and q.get("job") != key]
        _qsave()


def queue_view():
    out = []
    for q in QUEUE:
        d = dict(q)
        j = JOBS.get(q.get("job")) if q.get("job") else None
        if j:
            d["audio"] = j["audio"]["state"]
            d["progress"] = j["audio"]["progress"]
            d["process_state"] = j["process"]["state"]
        out.append(d)
    return out


def _queue_worker():
    while True:
        try:
            _queue_pass()
        except Exception:   # never let the worker die (e.g. the NAS not ready right after a restart)
            LOG.exception("queue: worker error; carrying on")
            time.sleep(10)


def _queue_pass():
    _qwake.wait(5)
    _qwake.clear()
    while True:
        q = next((x for x in QUEUE if x["state"] != "failed" and x.get("after", 0) <= time.time()), None)
        if not q:
            break   # nothing ready: _qwake.wait(5) re-checks soon
        try:
            q["state"] = "fetching page"
            _qsave()
            job = JOBS.get(q.get("job")) or find_by_pid(q["pid"])
            if not job:
                mix = bbcparse.parse(bbcparse.fetch_page(q["url"], log=LOG.info))
                job = create(mix)
            q["job"] = job["id"]
            if job["audio"]["state"] != "ready":
                q["state"] = "downloading"
                _qsave()
                start_download(job)
                while job["audio"]["state"] == "downloading":
                    time.sleep(2)
                if job["audio"]["state"] != "ready":
                    raise RuntimeError(job["audio"].get("error") or job["audio"]["state"])
            if q["process"] and job["process"]["state"] != "done":
                q["state"] = "processing"
                _qsave()
                start_process(job)
                while job["process"]["state"] in ("waiting", "running"):
                    time.sleep(2)
                if job["process"]["state"] != "done":
                    raise RuntimeError(job["process"].get("error") or job["process"]["state"])
            LOG.info("queue: finished %s", q["pid"])
            for cb in ON_QUEUE_DONE:
                try:
                    cb(q, job)
                except Exception as e:
                    LOG.warning("queue: after-finish hook failed: %s", e)
            with _lock:
                if q in QUEUE:
                    QUEUE.remove(q)
        except Exception as e:
            LOG.warning("queue: %s failed: %s", q["pid"], e)
            q.update(state="failed", error=str(e))
        _qsave()


def start_queue():
    try:
        QUEUE[:] = json.load(open(QFILE, encoding="utf-8"))
        for q in QUEUE:
            if q["state"] != "failed":
                q["state"] = "waiting"
    except Exception:
        pass
    _start_worker()


_qthread = None


def _start_worker():
    global _qthread
    if _qthread is None or not _qthread.is_alive():
        if _qthread is not None:
            LOG.info("queue: worker had stopped; starting it again")
        _qthread = threading.Thread(target=_queue_worker, daemon=True, name="queue")
        _qthread.start()
    _qwake.set()


def queue_kick():
    """The Start button: retry failed items and make sure the worker is running."""
    with _lock:
        for q in QUEUE:
            if q["state"] == "failed":
                q.update(state="waiting", error=None)
        _qsave()
    _start_worker()


def queue_running():
    return _qthread is not None and _qthread.is_alive()


def queue_retry(pid):
    with _lock:
        for q in QUEUE:
            if q["pid"] == pid and q["state"] == "failed":
                q.update(state="waiting", error=None)
        _qsave()
    _qwake.set()
