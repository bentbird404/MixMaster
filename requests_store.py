"""Episode requests from users: request -> admin approves (queued, then split) or declines.

The admin is emailed when a request comes in; requesters are emailed when the
mix is ready or the request is declined.
"""
import json, os, secrets, threading, time

import jobs, mailer, settings

PATH = os.path.join(settings.DATA, ".mixmaster", "requests.json")
_lock = threading.Lock()


def _load():
    try:
        return json.load(open(PATH, encoding="utf-8"))
    except Exception:
        return []


def _save(r):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    with open(PATH + ".tmp", "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1)
    os.replace(PATH + ".tmp", PATH)


def pid_from(text):
    import bbcparse
    return bbcparse.episode_pid(text)


_recent = {}    # user -> request timestamps (limits how much one account can ask for)
LIMITS = dict(per_hour=10, per_day=30)


def allowed(user):
    now = time.time()
    ts = _recent[user] = [t for t in _recent.get(user, []) if now - t < 86400]
    return sum(now - t < 3600 for t in ts) < LIMITS["per_hour"] and len(ts) < LIMITS["per_day"]


def note_request(user):
    _recent.setdefault(user, []).append(time.time())


def all_():
    return _load()


def for_user(user):
    return [r for r in _load() if user in r["users"]]


def add(user, pid, title="", show="", image="", released="", expires=""):
    """Returns (request, message). Joins an open request for the same episode."""
    if not pid:
        raise ValueError("That doesn't look like a BBC Sounds episode link")
    j = jobs.find_by_pid(pid)
    if j and j["process"]["state"] == "done":
        raise ValueError("That mix is already here")
    with _lock:
        reqs = _load()
        r = next((x for x in reqs if x["pid"] == pid and x["status"] in ("pending", "approved")), None)
        if r:
            if user not in r["users"]:
                r["users"].append(user)
                _save(reqs)
            return r, "Already requested; you'll get an email when it's ready."
        r = dict(id=secrets.token_hex(4), pid=pid, title=str(title or "")[:200], show=str(show or "")[:200],
                 url=f"https://www.bbc.co.uk/sounds/play/{pid}", users=[user],
                 image=str(image or "")[:300], released=str(released or "")[:10], expires=str(expires or "")[:40], status="pending",
                 created=time.time(), job=None, note="")
        reqs.append(r)
        _save(reqs)
    import auth
    host = auth.user_type(user) == "host"
    if host or not needs_approval():
        decide(r["id"], True, by="auto")
        why = f"{user} is a host" if host else "Request approval is off"
        mailer.to_admin(f"Mixmaster request (queued): {r['show'] or r['title'] or pid}",
                        f"{user} asked for:\n{r['show']}\n{r['title']}\n{r['url']}\n\n"
                        f"{why}, so it's been queued.\n{mailer.link('/maintenance#queue')}\n")
        return r, "Requested and queued. You'll get an email when it's ready."
    mailer.to_admin(f"Mixmaster request: {r['show'] or r['title'] or pid}",
                    f"{user} asked for:\n{r['show']}\n{r['title']}\n{r['url']}\n\n"
                    f"Approve or decline it here:\n{mailer.link('/#requests')}\n")
    return r, "Requested. You'll get an email when it's ready."


def needs_approval():
    return settings.get().get("approve_requests", "on") != "off"


def set_approval(on):
    """Turn request approval on or off. Turning it off approves (queues) everything waiting."""
    settings.update(dict(approve_requests="on" if on else "off"))
    waiting = [] if on else [r["id"] for r in _load() if r["status"] == "pending"]
    for rid in waiting:
        decide(rid, True, by="auto")
    return len(waiting)


def decide(rid, approve, note="", by="admin"):
    with _lock:
        reqs = _load()
        r = next((x for x in reqs if x["id"] == rid), None)
        if not r or r["status"] != "pending":
            return r
        r["status"], r["note"] = ("approved" if approve else "declined"), str(note or "")[:300]
        _save(reqs)
    if approve:
        jobs.queue_add([dict(pid=r["pid"], url=r["url"], title=f"{r['show']}: {r['title']}".strip(": ") or r["pid"])],
                       process=True, by="request: " + ", ".join(r["users"]))
    else:
        _tell(r, "Mixmaster: request declined",
              f"Your request for {': '.join(x for x in (r['show'], r['title']) if x) or r['url']} was declined.")
    return r


def retry(rid):
    """Queue an approved request again (its download or split failed, or it was taken off the queue)."""
    r = next((x for x in _load() if x["id"] == rid), None)
    if r and r["status"] == "approved":
        jobs.queue_add([dict(pid=r["pid"], url=r["url"], title=f"{r['show']}: {r['title']}".strip(": ") or r["pid"])],
                       process=True, by="request: " + ", ".join(r["users"]))
    return r


EXPIRE_DAYS = 30      # a request nobody acted on drops off after this
FORGET_DAYS = 90      # declined and expired requests are forgotten after this


def reconcile():
    """Tidy up requests: mark ones whose mix is ready (however it was made), expire stale
    pending ones (old, or past the episode's BBC availability) and forget old closed ones."""
    import catalog
    now, ready = time.time(), []
    with _lock:
        reqs, changed = _load(), False
        for r in reqs:
            if r["status"] in ("pending", "approved"):
                j = jobs.find_by_pid(r["pid"])
                if j and j["process"]["state"] == "done":
                    r.update(status="done", job=j["id"])
                    ready.append((r, j))
                    changed = True
                elif r["status"] == "pending" and (now - r["created"] > EXPIRE_DAYS * 86400
                                                   or (catalog.days_left(r.get("expires")) or 0) < 0):
                    r.update(status="expired", closed=now)
                    changed = True
            elif r["status"] == "declined" and not r.get("closed"):
                r["closed"] = now
                changed = True
        keep = [r for r in reqs if r["status"] not in ("declined", "expired")
                or now - r.get("closed", now) < FORGET_DAYS * 86400]
        if changed or len(keep) != len(reqs):
            _save(keep)
    for r, j in ready:
        _ready_mail(r, j)


def remove(rid):
    with _lock:
        _save([x for x in _load() if x["id"] != rid])


def _tell(r, subject, body):
    import auth
    for u in r["users"]:
        mailer.send(auth.user_email(u), subject, f"Hi {u},\n\n{body}\n")


def on_queue_done(q, job):
    """Hook from the queue: mark matching approved requests done and email the requesters."""
    if job["process"]["state"] != "done":
        return
    with _lock:
        reqs = _load()
        hit = [r for r in reqs if r["pid"] == q["pid"] and r["status"] in ("approved", "pending")]
        for r in hit:
            r.update(status="done", job=job["id"])
        if hit:
            _save(reqs)
    for r in hit:
        _ready_mail(r, job)


def _ready_mail(r, job):
    _tell(r, f"Mixmaster: {job['mix']['artist']} is ready",
          f"The mix you asked for is ready:\n{job['mix']['artist']} · {job['mix']['album']}\n\n"
          f"Listen or download it here:\n{mailer.link('/job/' + job['id'] + '/listen')}")


jobs.ON_QUEUE_DONE.append(on_queue_done)
