"""Play an episode that isn't downloaded: the server fetches BBC's HLS stream (through the UK VPN)
and passes the audio straight on to the browser as it arrives. Nothing is saved.

Seeking restarts the stream at the asked-for second (?t=), so the browser's clock starts at 0 each
time and the player adds the offset itself.
"""
import logging, subprocess, threading, time

import bbcparse

LOG = logging.getLogger("mixmaster")
INFO_AGE = 6 * 3600     # episode details (tracks, version id) from its BBC page
HREF_AGE = 2 * 3600     # BBC's signed stream links last about 6 hours
MAX_STREAMS = 6         # at once, for the whole server
_info, _href = {}, {}
_lock = threading.Lock()
_live = threading.BoundedSemaphore(MAX_STREAMS)


def info(pid):
    """What the player needs for one episode: name, tracks, duration, art. Cached for 6 hours."""
    hit = _info.get(pid)
    if hit and time.time() - hit[0] < INFO_AGE:
        return hit[1]
    html = bbcparse.http_get(f"https://www.bbc.co.uk/sounds/play/{pid}", tries=2).decode("utf-8", "replace")
    m = bbcparse.parse(html)
    if m.episode_pid != pid or not m.version_pid:
        raise ValueError("Not an episode page")
    d = dict(pid=pid, vpid=m.version_pid, name=m.artist or m.episode_title or m.brand, show=m.brand,
             title=m.episode_title, date=m.date, duration=m.duration, art=m.image_url,
             tracks=[dict(start=t.start, artist=t.performer, title=t.title) for t in m.tracks])
    with _lock:
        _info[pid] = (time.time(), d)
        for k in [k for k, v in _info.items() if time.time() - v[0] > INFO_AGE]:
            _info.pop(k, None)
    return d


def _stream_href(vpid, fresh=False):
    hit = _href.get(vpid)
    if hit and not fresh and time.time() - hit[0] < HREF_AGE:
        return hit[1]
    href = bbcparse.stream_url(vpid, log=LOG.info)
    _href[vpid] = (time.time(), href)
    return href


def open_audio(pid, start=0):
    """Start ffmpeg on the episode's stream from `start` seconds. Returns an iterable of AAC (ADTS) bytes; close() it when done.
    Raises RuntimeError with plain words if BBC refuses or too many streams are playing."""
    if not _live.acquire(blocking=False):
        raise RuntimeError("Too many people are streaming right now. Try again in a minute.")
    try:
        d = info(pid)
        start = max(0, min(int(start), max(0, (d["duration"] or 0) - 5))) if d["duration"] else max(0, int(start))
        proc = None
        for fresh in (False, True):   # an old signed link can go stale: ask BBC once more
            href = _stream_href(d["vpid"], fresh)
            cmd = ["ffmpeg", "-nostdin", "-loglevel", "error",
                   "-reconnect", "1", "-reconnect_on_network_error", "1", "-reconnect_streamed", "1",
                   "-reconnect_delay_max", "10", "-rw_timeout", "30000000"]
            if start:
                cmd += ["-ss", str(start)]
            cmd += ["-i", href, "-vn", "-c:a", "copy", "-f", "adts", "pipe:1"]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
            first = proc.stdout.read(16384)
            if first:
                break
            err = proc.stderr.read().decode("utf-8", "replace").strip()[-200:]
            proc.wait()
            LOG.warning("stream %s: ffmpeg gave nothing (%s)", pid, err)
            proc = None
        if not proc:
            raise RuntimeError("BBC wouldn't stream this episode. Is the VPN connected?")
    except Exception:
        _live.release()
        raise
    LOG.info("stream %s from %ss", pid, start)

    return _Live(proc, first)


class _Live:
    """The response body. close() runs however the response ends, even if it never started,
    so ffmpeg always stops and the stream's place is given back."""
    def __init__(self, proc, first):
        self.proc, self.first, self.closed = proc, first, False

    def __iter__(self):
        yield self.first
        while True:
            chunk = self.proc.stdout.read(65536)
            if not chunk:
                break
            yield chunk

    def close(self):   # the listener stopped, seeked or left: stop fetching from BBC
        if self.closed:
            return
        self.closed = True
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        _live.release()
