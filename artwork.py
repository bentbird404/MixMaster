"""Find artwork for imported mixes that came without any.

A mix CD gets its front cover: from MusicBrainz and the Cover Art Archive (good for discs that
aren't sold any more), else from iTunes. An episode of a dated show (an Essential Mix, say) has no cover, so it
gets a photo of the artist from Deezer. A picture is only used when the names match; with no match
the mix is left as it is, and isn't looked up again unless asked to. None of these need an account.
Artwork that came with a mix, or was chosen by hand, is never replaced.

Covers in the drop folder's "Covers" folder come first, and replace a picture found online. They're
named after the artist and the broadcast date: "2016-12-03 DJ Zinc.jpg".
"""
import json, logging, os, re, threading, time, urllib.error
from datetime import date as Date
from urllib.parse import urlencode

import bbcparse, importer, jobs, splitter

LOG = logging.getLogger("mixmaster")
UA = "Mixmaster/1.0 (self-hosted mix library)"
GAP = 1.5            # seconds between requests (MusicBrainz allows one a second)
FILLER = {"the", "a", "an", "and", "dj", "vs", "with", "feat", "ft", "mixed", "by", "cd", "disc", "disk", "mix", "compiled", "various", "artists", "va", "unknown"}
FOLDER = "your Covers folder"
SEARCHES = {}        # job id: {running, message or error}, for searches started from a mix's page
_lock = threading.Lock()       # one change to artwork at a time
_turn = threading.Lock()       # one request at a time gets its turn
_last = [0.0]
_pause = [0.0]       # after a failure, wait until then


def _get(url):
    with _turn:
        wait = _last[0] + GAP - time.time()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
    try:
        return bbcparse.http_get(url, tries=2, log=LOG.info, ua=UA)
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):      # no such cover
            return b""
        raise


def _json(url):
    return json.loads(_get(url) or b"{}")


def _words(s):
    return set(importer._norm(s).split()) - FILLER


def _picture(url, tmp):
    """The image at url as a JPEG of a modest size, or None."""
    data = _get(url)
    if len(data) < 3000:      # nothing there, or a placeholder
        return None
    with open(tmp, "wb") as f:
        f.write(data)
    try:
        return importer._art_bytes(tmp, tmp)
    finally:
        os.remove(tmp)


# ---------- sources: each yields (picture address, what it is) ----------

def _title(m):
    """The CD's own title: no "(1996)" or disc number, and with its series if the title is only a volume."""
    t = re.sub(r"\s*\((\d{4}(-\d\d-\d\d)?|(cd|disc|disk) ?\d+)\)\s*", " ", m.get("album") or "", flags=re.I).strip()
    brand = m.get("brand") or ""
    if brand not in ("", jobs.CD_SHOW) and not _words(brand) <= _words(t):
        t = f"{brand} {t}"
    return t


def _same_cd(m, title, artist):
    """Is this release that CD? Every word of the shorter title is in the other, numbers agree, and so does the artist."""
    want, have, who = _words(_title(m)), _words(title), _words(m.get("artist"))
    want, have = (want - who or want), (have - who or have)
    nums = lambda ws: {w.lstrip("0") for w in ws if w.isdigit() and not re.fullmatch(r"(19|20)\d\d", w)}
    if not want or not have or nums(want) != nums(have) or not (want <= have or have <= want):
        return False
    if len(want & have) * 2 < max(len(want), len(have)):
        return False
    by = _words(artist) | _words(title)
    return bool(who & by) if who else len(want & have) > 1      # the DJ is often only in the title


def _musicbrainz(m):
    esc = lambda s: re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", s)
    q = " AND ".join(f"release:{esc(w)}" for w in sorted(_words(_title(m)) - _words(m.get("artist")) or _words(_title(m))))
    if not q:
        return
    found = _json("https://musicbrainz.org/ws/2/release?" + urlencode(dict(query=q, fmt="json", limit=25))).get("releases") or []
    hits = [r for r in found if _same_cd(m, r.get("title") or "", " ".join(a.get("name") or "" for a in r.get("artist-credit") or [] if isinstance(a, dict)))]
    year = m.get("year") or ""
    hits.sort(key=lambda r: not (year and (r.get("date") or "").startswith(year)))
    for r in hits[:4]:
        yield f"https://coverartarchive.org/release/{r['id']}/front-1200", "the Cover Art Archive"


def _itunes(m):
    who = "" if (m.get("artist") or "").lower() in importer.VARIOUS else m.get("artist") or ""
    found = _json("https://itunes.apple.com/search?" + urlencode(dict(term=f"{who} {_title(m)}".strip(), media="music", entity="album", limit=15))).get("results") or []
    for r in found:
        if r.get("artworkUrl100") and _same_cd(m, r.get("collectionName") or "", r.get("artistName") or ""):
            yield re.sub(r"/\d+x\d+bb\.", "/1200x1200bb.", r["artworkUrl100"]), "iTunes"
            return


def _deezer(m):
    """A photo of the artist, or of one of several."""
    name = m.get("artist") or ""
    if name.lower() in importer.VARIOUS:
        return
    each = re.split(r"\s*(?:,|&|\+|/|\band\b|\bvs\.?|\bb2b\b|\bft\.?|\bfeat\.?|\bwith\b)\s", name, flags=re.I)
    for who in dict.fromkeys([name, *(x.strip() for x in each if x.strip())]):
        found = _json("https://api.deezer.com/search/artist?" + urlencode(dict(q=who, limit=10))).get("data") or []
        same = [a for a in found if importer._norm(a.get("name") or "") == importer._norm(who)
                and "/artist//" not in (a.get("picture_xl") or "/artist//")]
        same.sort(key=lambda a: -(a.get("nb_fan") or 0))
        if same and (len(same) == 1 or (same[1].get("nb_fan") or 0) * 5 < (same[0].get("nb_fan") or 0)):
            yield same[0]["picture_xl"], "Deezer"      # else two well-known artists share the name: don't guess
            return


def _covers():
    """[(file, date or None, words of its name)] from the Covers folder."""
    out = []
    for f in importer._tree(importer.COVERS) if os.path.isdir(importer.COVERS) else []:
        st = os.stat(f)
        if importer._ext(f) in importer.IMAGE and time.time() - max(st.st_mtime, st.st_ctime) >= importer.QUIET:     # not one that's still being copied
            day, _, rest = importer._dates(importer._stem(f))
            out.append((f, day, _words(rest)))
    return out


def _cover_for(m, covers):
    """The cover for a dated mix: the same artist, and the same date or a day either side. Some broadcasts are
    listed a week out, so up to 8 days if the whole name matches. A cover without a date fits only by whole name."""
    who = _words(m.get("artist"))
    if not who or not re.fullmatch(r"\d{4}-\d\d-\d\d", m.get("date") or ""):
        return None
    best = []
    for f, day, name in covers:
        hit = len(who & name)
        off = abs((Date.fromisoformat(day) - Date.fromisoformat(m["date"])).days) if day else 99
        if off <= 1 and hit * 2 >= len(who) or off <= 8 and who <= name or not day and who == name:
            best.append((off, -hit, len(name), len(f), f))
    return min(best)[-1] if best else None


def _use_covers():
    """Give mixes their cover from the Covers folder."""
    covers = None
    for job in list(jobs.JOBS.values()):
        if not job.get("import") or job["import"].get("pending") or job["process"]["state"] in ("waiting", "running") \
                or job["art"].get("custom") or jobs.art_path(job) and job["art"].get("found") in (None, FOLDER):
            continue
        if covers is None:
            covers = _covers()
        _from_folder(job, covers)


def _from_folder(job, covers):
    f = _cover_for(job["mix"], covers)
    if not f or os.path.basename(f) == job["art"].get("refused"):
        return False
    try:
        data = importer._art_bytes(f, os.path.join(jobs.wdir(job["id"]), "art.cover"))
        if not data:
            return False
        _set(job, data, FOLDER, replace=True, file=os.path.basename(f))
    except OSError as e:
        LOG.warning("artwork: couldn't use %s: %s", os.path.basename(f), e)
        return False
    return True


def _sources(m):
    return [_deezer] if len(m.get("date") or "") == 10 else [_musicbrainz, _itunes]


# ---------- giving a mix its art ----------

def missing(job):
    return bool(job.get("import")) and not jobs.art_path(job)


def _apply(job):
    """Put the mix's art (or none) in the files that were already saved."""
    pr = job["process"]
    out = pr.get("outdir")
    if pr["state"] != "done" or not out or not os.path.isdir(out):
        return
    p = jobs.art_path(job)
    art = open(p, "rb").read() if p else None
    cover = os.path.join(out, "cover.jpg")
    if art:
        with open(cover, "wb") as f:
            f.write(art)
    elif os.path.exists(cover):
        os.remove(cover)
    for d in (out, os.path.join(out, "tracks")):
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if n.lower().endswith((".mp3", ".m4a", ".mp4")) and not n.startswith("."):
                splitter.set_cover(os.path.join(d, n), art)


def _apply_later(job):
    """Update the saved files in the background: a long mix has many, and they can be on a slow disk."""
    def run():
        with _lock:
            try:
                _apply(job)
            except Exception as e:
                LOG.warning("artwork: couldn't update the saved files of %s: %s", job["id"], e)
    threading.Thread(target=run, daemon=True).start()


def _set(job, data, where, replace=False, file=None):
    """Save a found picture as the mix's art. False if it got art, or started splitting, in the meantime."""
    with _lock:
        if job["art"].get("custom") or jobs.art_path(job) and not replace or job["id"] not in jobs.JOBS or job["process"]["state"] in ("waiting", "running"):
            return False
        for n in ("cover.orig.jpg", "cover.jpg"):
            with open(os.path.join(jobs.wdir(job["id"]), n), "wb") as f:
                f.write(data)
        job["art"].update(state="ready", custom=False, found=where, file=file, looked=time.time())
        jobs.save(job)
    _apply_later(job)
    LOG.info("artwork: %s · %s: from %s", job["mix"]["artist"], job["mix"]["album"], where)
    return True


def look_up(job):
    """Find art for one mix. Returns a sentence saying what happened. Raises if a site can't be reached."""
    if not missing(job):
        return "This mix already has artwork"
    job["art"].pop("refused", None)      # asked for: a cover that was removed before is fine again
    if _from_folder(job, _covers()):
        return f"Found in {FOLDER}"
    m, tmp = dict(job["mix"]), os.path.join(jobs.wdir(job["id"]), f"art.{threading.get_ident()}.tmp")
    down = None
    for source in _sources(m):
        data = None
        try:
            for url, where in source(m):
                data = _picture(url, tmp)
                if data:
                    break
        except Exception as e:      # the next source may still have it
            down = e
        if data:
            return f"Found on {where}" if _set(job, data, where) else "The mix changed in the meantime, so nothing was added"
    if down:
        raise down
    job["art"]["looked"] = time.time()
    jobs.save(job)
    LOG.info("artwork: %s · %s: none found", m["artist"], m["album"])
    return "No artwork found for this artist and title"


def search(job):
    """Look for one mix's art in the background, for its page, which asks how it's going (SEARCHES).
    It can take minutes when a site is slow: longer than a web request may last behind a proxy."""
    jid = job["id"]
    if SEARCHES.get(jid, {}).get("running"):
        return
    SEARCHES[jid] = dict(running=True)

    def run():
        try:
            SEARCHES[jid] = dict(running=False, message=look_up(job))
        except Exception as e:
            LOG.warning("artwork: %s: %s", jid, e)
            SEARCHES[jid] = dict(running=False, error=f"Couldn't look for artwork: {e}")
    threading.Thread(target=run, daemon=True).start()


def remove(job):
    """Take away artwork that was found here, and don't look for it again by itself."""
    with _lock:
        for n in ("cover.orig.jpg", "cover.jpg"):
            p = os.path.join(jobs.wdir(job["id"]), n)
            if os.path.exists(p):
                os.remove(p)
        job["art"].update(refused=job["art"].pop("file", None))      # not that cover again
        job["art"].pop("found", None)
        job["art"].update(state="none", custom=False, looked=time.time())
        jobs.save(job)
    _apply_later(job)


def chosen(job, path):
    """Use the image at path, picked by hand. False if it can't be read."""
    data = importer._art_bytes(path, path)
    if not data:
        return False
    jobs.set_art(job, data)
    _apply_later(job)
    return True


def _pass():
    _use_covers()
    if time.time() < _pause[0]:
        return
    for job in list(jobs.JOBS.values()):
        im = job.get("import") or {}
        if not missing(job) or job["art"].get("looked") or im.get("pending") or job["process"]["state"] in ("waiting", "running") \
                or (job["mix"].get("artist") or "Unknown") == "Unknown":
            continue
        try:
            look_up(job)
        except Exception as e:
            _pause[0] = time.time() + 3600
            LOG.warning("artwork: can't look it up, trying again in an hour: %s", e)
            return


def _loop():
    while True:
        time.sleep(30)
        try:
            _pass()
        except Exception:     # never let the worker die
            LOG.exception("artwork: worker error; carrying on")


def start():
    threading.Thread(target=_loop, daemon=True, name="artwork").start()
