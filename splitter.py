"""File naming and tagging (ID3 for mp3, iTunes-style atoms for m4a)."""
import os, re
from mutagen.id3 import (ID3, APIC, COMM, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK,
                         ID3NoHeaderError)
from mutagen.mp4 import MP4, MP4Cover


def safe(s):
    return re.sub(r'[\\/:*?"<>|]+', "_", str(s)).strip().rstrip(".") or "untitled"


def track_path(tdir, no, t, fmt, src_ext):
    ext = ".mp3" if (fmt == "mp3" or src_ext == ".mp3") else src_ext
    return os.path.join(tdir, f"{no:02d} {safe(t['artist'])} - {safe(t['title'])}{ext}")


def tag_file(path, mix, track, art, whole=False):
    """mix: album, artist, year, genre, comments, total. track: no, artist, title.
    whole=True tags the full-mix file as track 1/1 by the album artist."""
    if whole:
        track = dict(no=1, artist=mix["artist"], title=mix["album"])
        total = 1
    else:
        total = mix.get("total") or 1
    if path.lower().endswith(".mp3"):
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.add(TIT2(encoding=3, text=track["title"]))
        tags.add(TPE1(encoding=3, text=track["artist"]))
        tags.add(TPE2(encoding=3, text=mix["artist"]))
        tags.add(TALB(encoding=3, text=mix["album"]))
        tags.add(TRCK(encoding=3, text=f"{track['no']}/{total}"))
        if mix.get("year"):
            tags.add(TDRC(encoding=3, text=str(mix["year"])))
        if mix.get("genre"):
            tags.add(TCON(encoding=3, text=mix["genre"]))
        if mix.get("comments"):
            tags.add(COMM(encoding=3, lang="eng", desc="", text=mix["comments"]))
        if art:
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=art))
        tags.save(path, v2_version=3)
    else:
        f = MP4(path)
        f["\xa9nam"] = [track["title"]]
        f["\xa9ART"] = [track["artist"]]
        f["aART"] = [mix["artist"]]
        f["\xa9alb"] = [mix["album"]]
        f["trkn"] = [(int(track["no"]), int(total))]
        if mix.get("year"):
            f["\xa9day"] = [str(mix["year"])]
        if mix.get("genre"):
            f["\xa9gen"] = [mix["genre"]]
        if mix.get("comments"):
            f["\xa9cmt"] = [mix["comments"]]
        if art:
            f["covr"] = [MP4Cover(art, imageformat=MP4Cover.FORMAT_JPEG)]
        f.save()


def set_cover(path, art):
    """Replace a tagged file's cover (JPEG bytes, or None for no cover)."""
    if path.lower().endswith(".mp3"):
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.delall("APIC")
        if art:
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=art))
        tags.save(path, v2_version=3)
    else:
        f = MP4(path)
        f.pop("covr", None)
        if art:
            f["covr"] = [MP4Cover(art, imageformat=MP4Cover.FORMAT_JPEG)]
        f.save()
