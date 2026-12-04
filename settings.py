"""App settings, VPN settings (control/vpn.env) and gluetun status.

VPN changes: the app writes /control/vpn.env and creates /control/restart.
A systemd path unit on the host (deploy/) sees that file and recreates the
containers, so the app never needs the Docker socket.
"""
import json, os, re, time, urllib.request

DATA = os.environ.get("MIXMASTER_DATA", "/data/mixes")
HOST_DIR = os.environ.get("MIXES_HOST_DIR", "").rstrip("/") or DATA
DEPLOY_DIR = os.environ.get("DEPLOY_DIR", "") or "the folder with compose.yaml"
CONTROL = os.environ.get("MIXMASTER_CONTROL", "/control")
PATH = os.path.join(DATA, ".mixmaster", "settings.json")
GLUETUN = os.environ.get("GLUETUN_CONTROL", "http://127.0.0.1:8000")  # shared netns with gluetun
GLUETUN_KEY = os.environ.get("GLUETUN_API_KEY", "")

DEFAULTS = dict(
    split_format="mp3",      # mp3 (320k) or m4a (no re-encode)
    default_mode="split",    # split | raw | both
    default_genre="Electronic",
    save_dir="",             # subfolder of the mixes folder; "" = the folder itself
    latest_url="https://www.bbc.co.uk/sounds/category/music-danceandelectronica?sort=latest",
    latest_pages="2",        # how many pages of that list to read
    require_approval="on",
    approve_requests="on",   # on: the admin approves each episode request; off: requests are queued at once   # on: new users wait for the admin; off: confirming their email is enough
)

_cache = None


def get():
    global _cache
    if _cache is None:
        _cache = dict(DEFAULTS)
        try:
            _cache.update({k: v for k, v in json.load(open(PATH, encoding="utf-8")).items() if k in DEFAULTS})
        except Exception:
            pass
    return _cache


def clean_subdir(v):
    """Keep save_dir inside the mounted mixes folder."""
    parts = [p for p in str(v).replace("\\", "/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("The save folder can't go above the mixes folder")
    return "/".join(re.sub(r'[:*?"<>|]', "_", p).strip() for p in parts)


def update(values):
    s = dict(get())
    for k in DEFAULTS:
        if k in values:
            v = str(values[k]).strip()
            if k == "save_dir":
                v = clean_subdir(v)
            elif k == "latest_pages":
                if not v.isdigit() or not 1 <= int(v) <= 5:
                    raise ValueError("Pages to read should be 1 to 5")
            elif k in ("require_approval", "approve_requests") and v not in ("on", "off"):
                raise ValueError("Approval is on or off")
            elif k == "latest_url" and not re.match(r"https://www\.bbc\.co\.uk/sounds/", v):
                raise ValueError("The latest list must be a https://www.bbc.co.uk/sounds/ page")
            s[k] = v
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=1)
    get().update(s)
    return s


def save_root():
    """(container path, host path) where finished mixes go."""
    sub = get()["save_dir"]
    return (os.path.join(DATA, sub) if sub else DATA,
            f"{HOST_DIR}/{sub}" if sub else HOST_DIR)


def host_path(container_path):
    if container_path and container_path.startswith(DATA):
        return HOST_DIR + container_path[len(DATA):]
    return container_path


# ---------- VPN settings file ----------

VPN_FILE = os.path.join(CONTROL, "vpn.env")
SECRET_VARS = {"WIREGUARD_PRIVATE_KEY", "WIREGUARD_PRESHARED_KEY", "OPENVPN_PASSWORD"}
ALLOWED = SECRET_VARS | {"VPN_SERVICE_PROVIDER", "VPN_TYPE", "WIREGUARD_ADDRESSES", "OPENVPN_USER", "SERVER_COUNTRIES"}


def control_ok():
    return os.path.isdir(CONTROL) and os.access(CONTROL, os.W_OK)


def helper_installed():
    return os.path.exists(os.path.join(CONTROL, ".helper-installed"))


def read_vpn():
    out = {}
    try:
        for line in open(VPN_FILE, encoding="utf-8"):
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.rstrip("\n").split("=", 1)
                out[k.strip()] = v
    except FileNotFoundError:
        pass
    return out


def vpn_summary():
    """vpn.env without secrets: secrets become '…abcd' (last 4) or ''."""
    v = read_vpn()
    return {k: (("…" + val[-4:]) if val and len(val) > 8 else ("set" if val else "")) if k in SECRET_VARS else val
            for k, val in v.items()}


def write_vpn(values):
    """values: provider, type, vars{NAME: value}, country. Empty secret = keep the current one."""
    cur = read_vpn()
    new = {"VPN_SERVICE_PROVIDER": values["provider"], "VPN_TYPE": values["type"],
           "SERVER_COUNTRIES": values.get("country") or "United Kingdom"}
    same_provider = cur.get("VPN_SERVICE_PROVIDER") == new["VPN_SERVICE_PROVIDER"]
    for k, val in (values.get("vars") or {}).items():
        if k not in ALLOWED:
            raise ValueError(f"Unknown setting {k}")
        val = str(val).strip()
        if "\n" in val or "\r" in val:
            raise ValueError(f"{k} can't contain line breaks")
        if not val and k in SECRET_VARS and same_provider and cur.get(k):
            val = cur[k]                     # left blank: keep the saved secret
        if not val:
            raise ValueError(f"{k} is empty")
        new[k] = val
    tmp = VPN_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("# Written by the Mixmaster Settings page\n")
        for k, val in new.items():
            f.write(f"{k}={val}\n")
    os.replace(tmp, VPN_FILE)


def request_restart():
    open(os.path.join(CONTROL, "restart"), "w").write(str(time.time()))


def restart_pending():
    return os.path.exists(os.path.join(CONTROL, "restart"))


def apply_log():
    try:
        return open(os.path.join(CONTROL, "apply.log"), encoding="utf-8").read()[-2000:]
    except FileNotFoundError:
        return ""


# ---------- gluetun control server ----------

def _gluetun(path, method="GET", body=None):
    req = urllib.request.Request(GLUETUN + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-API-Key": GLUETUN_KEY, "Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=8).read() or b"{}")


def vpn_status():
    out = dict(available=bool(GLUETUN_KEY), settings=vpn_summary(), control=control_ok(),
               helper=helper_installed(), pending=restart_pending(), apply_log=apply_log())
    if not GLUETUN_KEY:
        out["error"] = "GLUETUN_API_KEY is not set for the mixmaster container"
        return out
    try:
        out["status"] = _gluetun("/v1/vpn/status").get("status")
        ip = _gluetun("/v1/publicip/ip")
        out.update(ip=ip.get("public_ip"), country=ip.get("country"), city=ip.get("city"))
    except Exception as e:
        out["error"] = str(e)
    return out


def vpn_reconnect():
    """Stop and start the tunnel: gluetun picks another random server in SERVER_COUNTRIES."""
    _gluetun("/v1/vpn/status", "PUT", {"status": "stopped"})
    _gluetun("/v1/vpn/status", "PUT", {"status": "running"})
