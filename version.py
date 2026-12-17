"""Which commit this build runs, and whether GitHub has newer commits on its branch.

The image has no .git, so the Dockerfile runs `python version.py <repo dir>` in a build
stage that has git, and copies the JSON it prints to /app/version.json.
"""
from datetime import datetime
from zoneinfo import ZoneInfo
import json, logging, os, re, subprocess, sys, threading, time, urllib.request

LOG = logging.getLogger("mixmaster")
HERE = os.path.dirname(os.path.abspath(__file__))
CHECK_EVERY = 15 * 60          # GitHub allows 60 unauthenticated calls an hour per IP
_lock = threading.Lock()
_check = {"at": 0, "result": None}


# ---------- build time ----------

def _git(repo, *args):
    try:
        return subprocess.run(["git", "-C", repo, "-c", "safe.directory=*", *args],
                              capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception:
        return ""


def _slug(url):
    """owner/name for a GitHub remote, without any credentials in the URL."""
    m = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url or "")
    return f"{m.group(1)}/{m.group(2)}" if m else ""


def build_info(repo):
    sha = _git(repo, "rev-parse", "HEAD")
    if not sha:
        return {}
    upstream = _git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")   # e.g. origin/main
    remote, _, branch = upstream.partition("/") if upstream else ("origin", "", "")
    branch = branch or _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    return dict(sha=sha, date=_git(repo, "log", "-1", "--format=%cI"), subject=_git(repo, "log", "-1", "--format=%s"),
                branch="" if branch == "HEAD" else branch, repo=_slug(_git(repo, "remote", "get-url", remote)),
                built=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


# ---------- run time ----------

def _tz():
    try:
        return ZoneInfo(os.environ.get("TZ") or "UTC")
    except Exception:
        return None


def info():
    try:
        with open(os.path.join(HERE, "version.json")) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d = d if d.get("sha") else {}
    d["short"] = d.get("sha", "")[:7]
    try:
        d["date_label"] = datetime.fromisoformat(d["date"]).astimezone(_tz()).strftime("%-d %b %Y, %H:%M")
    except (KeyError, ValueError):
        d["date_label"] = ""
    return d


def cached():
    """The last update check, or None; never calls GitHub (for the page footer)."""
    return _check["result"]


def check(force=False):
    """Compare this build with the tip of its branch on GitHub (public repos only)."""
    v = info()
    if not (v.get("sha") and v.get("repo") and v.get("branch")):
        return dict(state="unknown", error="This build doesn't know its commit or GitHub branch.")
    with _lock:
        if not force and _check["result"] and time.time() - _check["at"] < CHECK_EVERY:
            return _check["result"]
        url = f"https://api.github.com/repos/{v['repo']}/compare/{v['sha']}...{v['branch']}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mixmaster", "Accept": "application/vnd.github+json"})
            d = json.load(urllib.request.urlopen(req, timeout=10))
            commits = [dict(sha=c["sha"][:7], subject=c["commit"]["message"].split("\n")[0],
                            date=c["commit"]["committer"]["date"]) for c in d.get("commits", [])][::-1]
            behind = d.get("ahead_by", 0)   # commits on the branch that this build lacks
            res = dict(state="behind" if behind else ("diverged" if d.get("behind_by") else "current"),
                       behind=behind, commits=commits[:20], url=d.get("html_url", ""))
        except urllib.error.HTTPError as e:
            res = dict(state="unknown", error=f"GitHub said {e.code}" + (
                " (this commit isn't on GitHub's branch)" if e.code == 404 else ""))
        except Exception as e:
            res = dict(state="unknown", error=f"Couldn't reach GitHub: {e}")
        res["checked"] = time.time()
        if res["state"] != "unknown" or not _check["result"]:
            _check.update(at=time.time(), result=res)
        if res["state"] == "unknown":
            LOG.warning("Update check: %s", res["error"])
        return res


def start():
    """Check GitHub soon after start-up and then hourly, so the page footer can say when an update is waiting."""
    def loop():
        time.sleep(30)   # let the VPN settle
        while True:
            check(force=True)
            time.sleep(3600)
    threading.Thread(target=loop, daemon=True, name="update-check").start()


if __name__ == "__main__":
    print(json.dumps(build_info(sys.argv[1] if len(sys.argv) > 1 else "."), indent=1))
