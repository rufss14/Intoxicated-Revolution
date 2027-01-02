"""Reads and edits Roblox's files for Intoxicated: settings, account names, usage, logs, avatars."""
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    # A name of its own, or two saving at once would take the file from under each other.
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


# --- frame rate ---

# The choices in Roblox's own "Maximum Frame Rate" menu. -1 is its default, 60.
FPS_CHOICES = (-1, 120, 144, 240)
FPS_FILE = "GlobalBasicSettings_13.xml"
_FPS = re.compile(r'(<int name="FramerateCap">)(-?\d+)(</int>)')


def read_fps(app_data):
    """Roblox's frame-rate cap, or None if it has not saved its settings yet."""
    try:
        found = _FPS.findall((app_data / FPS_FILE).read_text())
    except (OSError, UnicodeDecodeError):
        return None
    return int(found[0][1]) if len(found) == 1 else None


def write_fps(app_data, fps):
    """Set the cap. Returns False if Roblox has not saved its settings yet."""
    if read_fps(app_data) is None:
        return False
    path = app_data / FPS_FILE
    write_atomic(path, _FPS.sub(rf"\g<1>{int(fps)}\g<3>", path.read_text()))
    return True


_QUALITY = re.compile(r'(<(?:token|int) name="(?:Saved|Graphics)QualityLevel">)(-?\d+)(</)')


def read_quality(app_data):
    """Roblox's own graphics quality, 1 to 21 or 0 for automatic. None if not saved yet."""
    try:
        found = re.search(r'name="SavedQualityLevel">(-?\d+)<', (app_data / FPS_FILE).read_text())
    except (OSError, UnicodeDecodeError):
        return None
    return int(found[1]) if found else None


def write_quality(app_data, level):
    if read_quality(app_data) is not None:
        path = app_data / FPS_FILE
        write_atomic(path, _QUALITY.sub(rf"\g<1>{int(level)}\g<3>", path.read_text()))


# --- account ---

def account(app_data):
    """Names of the logged-in account, or None. Only three fields are used; never cookies."""
    try:
        data = json.loads((app_data / "LocalStorage/appStorage.json").read_text())
        user_id = str(data.get("UserId") or "")
        username = str(data.get("Username") or "")
        display = str(data.get("DisplayName") or "") or username
    except (OSError, ValueError, AttributeError):
        return None
    if not username or not user_id.isdigit() or int(user_id) <= 0:
        return None
    return {"id": user_id, "username": username, "display": display}


# --- usage ---

def usage(pid):
    """(CPU seconds used, memory bytes) for an instance's systemd scope, or None."""
    try:
        group = Path(f"/proc/{pid}/cgroup").read_text().strip().rpartition("::")[2]
        if not group.rpartition("/")[2].startswith("intoxicated-"):
            return None  # started without systemd: the cgroup would include other programs
        base = Path("/sys/fs/cgroup" + group)
        cpu = int((base / "cpu.stat").read_text().split()[1]) / 1e6
        return cpu, int((base / "memory.current").read_text())
    except (OSError, ValueError, IndexError):
        return None


# --- logs ---

SECRETS = (
    (re.compile(r"_\|WARNING:.*?\|_[\w.\-]*"), "<hidden>"),
    (re.compile(r"\b(?:roblox-player:|roblox://)\S+"), "<Roblox link hidden>"),
    (re.compile(r"\beyJ[\w\-]+(?:\.[\w\-]+)*"), "<hidden>"),
    (re.compile(r"""((?:ticket|token|cookie|authorization|roblosecurity|gameinfo|accesscode|linkcode|"""
                r"""password|secret)[\w\-]*["']?\s*[=:]\s*)(?:bearer\s+)?["']?[^\s"'&,;}]+""", re.I),
     r"\1<hidden>"),
    (re.compile(r"(?<![\w/.])[A-Za-z0-9+_\-]{40,}={0,2}"), "<hidden>"),
)

def redact(text):
    for pattern, replacement in SECRETS:
        text = pattern.sub(replacement, text)
    return text


def tail(path, size=512 * 1024):
    """The end of a log file. Not redacted."""
    try:
        with open(path, "rb") as f:
            start = max(0, f.seek(0, os.SEEK_END) - size)
            f.seek(start)
            data = f.read().decode(errors="replace")
    except OSError:
        return ""
    return data.partition("\n")[2] if start else data


def problems(text, known):
    """Known problems in a log, as unique (title, advice) pairs. known is a program's PROBLEMS."""
    known += (("No space left on device", "Your disk is full",
               "Free some space, then start it again."),)
    # Roblox's own chatter is prefixed and may quote anything, so skip it.
    own = "\n".join(line for line in text.splitlines()
                    if not line.startswith("[I/Roblox]") and " Roblox: " not in line)
    return list(dict.fromkeys((title, advice) for needle, title, advice in known if needle in own))


# --- links ---

def clean_link(link):
    """Turn a Roblox link into one that carries no login.

    Links from the website contain a ticket for the browser's account. Only the place
    and server details are kept, so the instance joins as its own account.
    """
    bad = ValueError("That is not a Roblox game link Intoxicated understands")
    if len(link) > 8192 or re.search(r"[\s\x00-\x1f]", link):
        raise bad
    if link.startswith("roblox://"):
        if re.search(r"ticket|gameinfo", link, re.I):
            raise bad
        return link
    if not link.startswith("roblox-player:"):
        raise bad
    fields = dict(p.split(":", 1) for p in link.removeprefix("roblox-player:").split("+") if ":" in p)
    target = urllib.parse.unquote(fields.get("placelauncherurl", ""))
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(target).query))
    if query.get("placeId", "").isdigit():
        names = {"placeId": "placeId", "gameId": "gameInstanceId", "accessCode": "accessCode",
                 "linkCode": "linkCode", "launchData": "launchData"}
    elif query.get("userId", "").isdigit():
        names = {"userId": "userId"}
    else:
        raise bad
    kept = {new: query[old] for old, new in names.items() if query.get(old)}
    return "roblox://experiences/start?" + urllib.parse.urlencode(kept)


# --- avatars ---

AVATAR_MAX_AGE = 7 * 24 * 3600
AVATAR_MAX_BYTES = 2 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def _get(url, limit):
    with urllib.request.build_opener(_NoRedirect).open(url, timeout=10) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("response too large")
    return data


def avatar_url(reply):
    url = json.loads(reply)["data"][0]["imageUrl"]
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not (parts.hostname or "").endswith(".rbxcdn.com"):
        raise ValueError("unexpected avatar address")
    return url


def avatar_file(user_id):
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "intoxicated/avatars" / f"{int(user_id)}.png"


def avatar_is_fresh(path):
    try:
        return time.time() - path.stat().st_mtime < AVATAR_MAX_AGE
    except OSError:
        return False


def fetch_avatar(user_id):
    """Download one account's headshot into the cache. Blocks; may raise."""
    path = avatar_file(user_id)
    image = _get(avatar_url(_get(
        "https://thumbnails.roblox.com/v1/users/avatar-headshot"
        f"?userIds={int(user_id)}&size=150x150&format=Png&isCircular=false", 65536)),
        AVATAR_MAX_BYTES)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(image)
    os.replace(tmp, path)
