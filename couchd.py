#!/usr/bin/env python3
"""Couch Command: a phone remote for the living room. Standard library only.

  couchd.py serve [--host ADDR] [--port N]  run the web server (default ::/0.0.0.0:8787)
  couchd.py pin                             show the PINs that sign in
  couchd.py pin --new                       new PIN; drops extra PINs, signs every phone out
  couchd.py pin --add NNNN                  also accept NNNN
  couchd.py pin --remove NNNN               stop accepting an extra PIN
  couchd.py devices                         list signed-in devices
  couchd.py devices --revoke ID|all         sign out one device (hash prefix) or all devices
  couchd.py pair                            show a QR code that signs a phone in, no PIN (5 minutes, once)
  couchd.py doctor                          check local integrations, permissions, and LAN URL

Optional environment overrides (defaults work out of the box):
  COUCH_TV_DESC       Hyprland monitor description prefix for HDMI TV mode
  COUCH_AUDIO_CARD    PipeWire/PulseAudio ALSA card name for TV/desk audio switching
  COUCH_STEAM_DIR     Steam data directory (default ~/.local/share/Steam)
  COUCH_LUTRIS_DIR    Lutris data directory (default ~/.local/share/lutris)

State lives in $XDG_STATE_HOME/couch-command/config.json.
"""

import atexit
import base64
import copy
import datetime
import errno
import fcntl
import functools
import glob
import hashlib
import hmac
import html
import http.client
import http.server
import ipaddress
import json
import math
import mimetypes
import os
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import socketserver
import ssl
import sqlite3
import stat
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib

VERSION = "2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
HOME = os.path.expanduser("~")
STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(HOME, ".local/state"), "couch-command")
CONFIG = os.path.join(STATE_DIR, "config.json")
CONFIG_LOCK = os.path.join(STATE_DIR, "config.lock")
RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
TV_FLAG = os.path.join(RUNTIME, "tv-display-enabled")
THEME = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(HOME, ".local/state"),
                     "omarchy/current/theme/colors.toml")
TV_BRIDGE = os.path.join(HOME, ".config/omarchy/plugins/auxxed.tvremote/bridge/tv.py")
STEAM = os.environ.get("COUCH_STEAM_DIR") or os.path.join(HOME, ".local/share/Steam")
LUTRIS = os.environ.get("COUCH_LUTRIS_DIR") or os.path.join(HOME, ".local/share/lutris")

# Matched by description, not port: the TV's connector name has changed before
# (HDMI-A-1 -> HDMI-A-2). Hyprland accepts "desc:" wherever it takes a monitor.
TV_DESC = os.environ.get("COUCH_TV_DESC") or "LG Electronics LG TV SSCR2"
TV_OUTPUT = f"desc:{TV_DESC}"
STREAM_OUTPUT = "BEDROOM"
AUDIO_CARD = os.environ.get("COUCH_AUDIO_CARD") or "alsa_card.pci-0000_01_00.1"
AUDIO = {
    "tv": ("output:hdmi-stereo", "alsa_output.pci-0000_01_00.1.hdmi-stereo"),
    "desk": ("output:hdmi-stereo-extra2", "alsa_output.pci-0000_01_00.1.hdmi-stereo-extra2"),
}
DEFAULTS = {"pc_input": "HDMI_2", "streamer_input": "HDMI_1", "ps5_input": "",
            "roku_host": "", "bedroom_input": "",
            # Game Night: "stream" (Sunshine -> Moonlight on the Streamer, no cable) or "hdmi".
            "game_night": "stream", "stream_app": "Steam",
            # The TV's picture on the Streamer's input during a stream, and the one to put back.
            "stream_picture": "game", "movie_picture": "filmMaker",
            # Agents tab: where Claude Code Remote Control runs, its permission mode (the same
            # one `omarchy agent` starts Claude with at the desk), and optional Gemini instance name.
            "claude_dir": "~/Work", "claude_mode": "auto", "gemini_name": "",
            # False hides the Remote Control switches (if you use something else, such as T3 Code)
            # and keeps the usage meters.
            "agent_switches": True,
            # What the phone calls the two rooms, and what drives the main TV: "auto" (the TV Remote
            # plugin when it's installed), "roku", "android" (Android TV or Fire TV over adb) or "none".
            "living_name": "Living room", "bedroom_name": "Bedroom", "tv_driver": "auto", "tv_host": ""}
# The LG names an HDMI input after the device on it (over HDMI-CEC): "PS5", "PlayStation 5".
PS5_LABEL = re.compile(r"\bps ?5\b|playstation", re.I)
KEYS = {"up", "down", "left", "right", "ok", "back", "home", "settings", "playpause", "next", "previous"}
TV_SOUND_MODES = ("aiSoundPlus", "standard", "movie", "news", "sports", "music", "game")
TV_PICTURE_MODES = ("vivid", "normal", "eco", "cinema", "sports", "game", "filmMaker", "expert1", "expert2")
HTTP_URL = re.compile(r"https?://[\x21-\x7e]{1,500}")
YOUTUBE_URL = re.compile(r"https?://(?:(?:www|m|music)\.)?(?:youtube\.com|youtu\.be)/\S*", re.I)
BROWSER_PKG = "com.tcl.browser"
FULLSCREEN_LABEL = re.compile(r"\bfull\s*screen\b", re.I)
EXIT_FULLSCREEN_LABEL = re.compile(r"\b(exit|leave|close|unfull)\b", re.I)
UI_BOUNDS = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
NOT_GAMES = re.compile(r"^(Proton|Steam Linux Runtime|Steamworks Common|SteamVR)|Redistributable", re.I)
COOKIE = "cc_token"
_COOKIE_RE = re.compile(rf"(?:^|;\s*){COOKIE}=([0-9a-f]{{64}})")
TOKEN_AGE = 365 * 24 * 3600


# --- config -----------------------------------------------------------------------------

class _ConfigLock:
    """Thread lock plus an OS file lock around one config read-modify-write.

    The server, `couchd.py pin`, and `couchd.py devices` are different processes.
    A threading.Lock does not cover that, so one of them can save a stale copy
    over the other's update. Hold this from the load through the save.
    """

    def __init__(self):
        self._thread = threading.Lock()
        self._local = threading.local()

    def __enter__(self):
        if getattr(self._local, "depth", 0):
            self._local.depth += 1
            return self
        self._thread.acquire()
        fd = None
        try:
            os.makedirs(os.path.dirname(CONFIG_LOCK), mode=0o700, exist_ok=True)
            fd = os.open(CONFIG_LOCK, os.O_CREAT | os.O_RDWR, 0o600)
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            if fd is not None:
                os.close(fd)
            self._thread.release()
            raise
        self._fd = fd
        self._local.depth = 1
        return self

    def __exit__(self, exc_type, exc, tb):
        self._local.depth -= 1
        if self._local.depth:
            return False
        fd, self._fd = self._fd, None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        finally:
            self._thread.release()
        return False


_cfg_lock = _ConfigLock()
_cfg_cache = {"key": None, "cfg": None}


def _clone_cfg(cfg):
    out = dict(cfg)
    tokens = out.get("tokens")
    if isinstance(tokens, dict):
        out["tokens"] = {k: (dict(v) if isinstance(v, dict) else v) for k, v in tokens.items()}
    extra = out.get("extra_pins")
    if isinstance(extra, list):
        out["extra_pins"] = list(extra)
    return out


def load_config():
    stat_key = None
    try:
        st = os.stat(CONFIG)
        stat_key = (CONFIG, st.st_ino, st.st_mtime_ns, st.st_size)
        if _cfg_cache["key"] == stat_key and _cfg_cache["cfg"] is not None:
            return _clone_cfg(_cfg_cache["cfg"])
        with open(CONFIG) as f:
            cfg = json.load(f)
    except FileNotFoundError:
        cfg = {}
    except ValueError:
        cfg = None
    # Any other OSError is raised: a file that can't be read just now must not be written over.
    if not isinstance(cfg, dict):
        # A typo from editing it by hand: keep it, so the settings in it aren't lost.
        os.chmod(CONFIG, 0o600)
        os.replace(CONFIG, CONFIG + ".bad")
        print(f"{CONFIG} couldn't be read; moved to {CONFIG}.bad and started fresh", file=sys.stderr, flush=True)
        cfg = {}
        stat_key = None
    changed = False
    if not re.fullmatch(r"\d{4}", str(cfg.get("pin", ""))):
        cfg["pin"] = f"{secrets.randbelow(10000):04d}"
        cfg["tokens"] = {}
        changed = True
    if not isinstance(cfg.get("tokens"), dict):
        cfg["tokens"] = {}
        changed = True
    for k, v in DEFAULTS.items():
        if not isinstance(cfg.get(k), str):
            cfg[k] = v
            changed = True
    if changed:
        save_config(cfg)
    elif stat_key is not None:
        _cfg_cache["key"] = stat_key
        _cfg_cache["cfg"] = _clone_cfg(cfg)
    return cfg


def save_config(cfg):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    tmp = f"{CONFIG}.{os.getpid()}.{threading.get_ident()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, CONFIG)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        st = os.stat(CONFIG)
        _cfg_cache["key"] = (CONFIG, st.st_ino, st.st_mtime_ns, st.st_size)
        _cfg_cache["cfg"] = _clone_cfg(cfg)
    except OSError:
        _cfg_cache["key"] = None
        _cfg_cache["cfg"] = None


def all_pins(cfg):
    """The main PIN plus any extra ones (couchd.py pin --add NNNN)."""
    extra = cfg.get("extra_pins") if isinstance(cfg.get("extra_pins"), list) else []
    return [cfg["pin"]] + [p for p in extra if isinstance(p, str) and re.fullmatch(r"\d{4}", p)]


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


# --- helpers ----------------------------------------------------------------------------

def run(cmd, timeout=10):
    """Run a command; returns (ok, stdout)."""
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return res.returncode == 0, res.stdout.strip()


def detach(cmd):
    """Start an app outside this service so stopping Couch Command never kills it."""
    if shutil.which("uwsm-app"):
        cmd = ["uwsm-app", "--", *cmd]
    elif os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
        # Not Omarchy: without this the app would sit in our own unit and die on a restart.
        cmd = ["systemd-run", "--user", "--quiet", "--collect", "--", *cmd]
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def tv(*args, timeout=5):
    driver = tv_driver()
    if driver in TV_DRIVERS:
        return TV_DRIVERS[driver]([str(a) for a in args])
    ok, out = run(["omarchy-shell", "tv", *map(str, args)], timeout)
    if not ok:
        raise RuntimeError("TV plugin not reachable (is the Omarchy shell running?)")
    return out


def tv_status():
    try:
        return json.loads(tv("status"))
    except (RuntimeError, ValueError):
        return {"online": False, "error": "TV plugin not reachable"}


def ps5_input(cfg, status=None):
    """The TV input the PS5 is on: the one the TV names after it right now, else the last
    one seen (kept as ps5_input in config.json, which can also be set by hand). "" if neither."""
    for d in (tv_status() if status is None else status).get("inputs") or []:
        if isinstance(d, dict) and PS5_LABEL.search(str(d.get("label", ""))) and d.get("id"):
            found = str(d["id"])
            if found != cfg.get("ps5_input"):
                with _cfg_lock:
                    saved = load_config()
                    saved["ps5_input"] = found
                    save_config(saved)
                cfg["ps5_input"] = found
            return found
    return cfg.get("ps5_input", "")


def wait_for(check, seconds, step=0.5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(step)
    return check()


# --- PC side: TV display, audio ----------------------------------------------------------

def tv_display_on():
    ok, out = run(["hyprctl", "monitors", "-j"])
    if not ok:
        return False
    try:
        return any(m.get("description", "").startswith(TV_DESC) for m in json.loads(out))
    except ValueError:
        return False


def tv_cable_connected(status=None):
    """True if the TV is physically wired over HDMI (even while disabled in Hyprland)."""
    if isinstance(status, dict):
        disp = status.get("display")
        if isinstance(disp, dict) and isinstance(disp.get("connected"), bool):
            return disp["connected"]
    ok, out = run(["hyprctl", "monitors", "all", "-j"])
    if not ok:
        return False
    try:
        return any(m.get("description", "").startswith(TV_DESC) for m in json.loads(out))
    except ValueError:
        return False


def set_tv_display(on):
    if on:
        open(TV_FLAG, "a").close()
        if not tv_display_on():
            run(["hyprctl", "reload"])
            if not wait_for(tv_display_on, 8):
                raise RuntimeError("the TV did not come up as a display")
    else:
        try:
            os.remove(TV_FLAG)
        except FileNotFoundError:
            pass
        if tv_display_on():
            run(["hyprctl", "eval", f"hl.monitor({{ output = '{TV_OUTPUT}', disabled = true }})"])


def audio_target():
    ok, out = run(["pactl", "list", "cards"])
    if not ok:
        return ""
    active, in_card = "", False
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("Name: "):
            in_card = line[6:] == AUDIO_CARD
        elif in_card and line.startswith("Active Profile:"):
            active = line.split(":", 1)[1].strip()
            break
    return next((k for k, (profile, _) in AUDIO.items() if profile == active), "")


def set_audio(target):
    profile, sink = AUDIO[target]
    if audio_target() != target:
        run(["pactl", "set-card-profile", AUDIO_CARD, profile])
        time.sleep(0.5)
    run(["pactl", "set-default-sink", sink])
    ok, out = run(["pactl", "list", "short", "sink-inputs"])
    for line in out.splitlines() if ok else []:
        run(["pactl", "move-sink-input", line.split("\t")[0], sink])


def pc_on_tv(on, cfg):
    """Display and sound together, like the desk keybinds."""
    if on:
        set_tv_display(True)
        set_audio("tv")
        # Enabling the output usually makes the TV jump to the PC, but not always
        # (not when it was on the PC moments ago). Ask the TV itself: the plugin's
        # cached input can be 30 s old.
        status = tv_direct_status()
        if not status.get("online"):
            # The new HDMI signal usually wakes the TV; give it a moment to join the network.
            wait_for(lambda: tv_direct_status().get("online"), 10, 1)
            status = tv_direct_status()
        if status.get("online") and status.get("input") != cfg["pc_input"]:
            switch_input(cfg["pc_input"])
        on_pc(cfg)
    else:
        off_pc()
        set_audio("desk")
        set_tv_display(False)
        close_big_picture()


def close_big_picture():
    """Big Picture would follow the PC to a desk monitor, fullscreen. Games stay open."""
    if any(c.get("title") == "Steam Big Picture Mode" for c in clients()):
        detach(["steam", "steam://close/bigpicture"])


def tv_direct_status():
    """Ask the LG TV itself (the plugin's own status refreshes only every 30 s).
    The TV takes any number of connections, unlike the Streamer."""
    ok, out = run(["python3", "-I", "-S", TV_BRIDGE, "status"], timeout=6)
    try:
        return json.loads(out) if out else {}
    except ValueError:
        return {}


# Last TV input the watcher knows about. Scenes that put the TV on the PC set it
# right away, so a quick switch back is not missed between two looks.
_watch_lock = threading.Lock()
_watch = {"last": "", "pc_at": 0.0}
# A Streamer that was asleep wakes when picked and, seconds later, claims the TV
# over HDMI-CEC. If that lands right after we put the TV on the PC, take it back.
CEC_GRACE = 8


def on_pc(cfg):
    with _watch_lock:
        _watch["last"] = cfg["pc_input"]
        _watch["pc_at"] = time.monotonic()


def off_pc():
    """The user picked the Streamer through us; the watcher has nothing to do."""
    with _watch_lock:
        _watch["last"] = ""
        _watch["pc_at"] = 0.0


def watch_input():
    """PC on the TV and the TV goes back to the Streamer (phone, bar plugin or the
    TV's own remote): put display and sound back on the desk."""
    while True:
        time.sleep(2)
        if JOB.snapshot()["running"]:
            continue
        if not tv_display_on():
            with _watch_lock:
                _watch["last"] = ""
            continue
        status = tv_direct_status()
        current = status.get("input", "") if status.get("online") else ""
        with _cfg_lock:
            cfg = load_config()
        with _watch_lock:
            last, pc_at = _watch["last"], _watch["pc_at"]
        left_for = {cfg["streamer_input"]: "Streamer"}
        if last == cfg["pc_input"] and current and current != cfg["streamer_input"]:
            ps5 = ps5_input(cfg, status)
            if ps5 and ps5 != cfg["pc_input"]:
                left_for[ps5] = "PS5"
        if last == cfg["pc_input"] and current in left_for:
            if time.monotonic() - pc_at < CEC_GRACE:
                print(f"{left_for[current]} grabbed the TV right after we picked the PC: back to the PC", flush=True)
                with _watch_lock:
                    _watch["pc_at"] = 0.0  # only once, so a real switch still wins
                try:
                    switch_input(cfg["pc_input"])
                except RuntimeError as e:
                    print(f"could not switch back: {e}", flush=True)
                continue
            print(f"TV went to the {left_for[current]}: PC off the TV", flush=True)
            with _watch_lock:
                _watch["last"] = ""
            pc_on_tv(False, cfg)
            continue
        if current:
            with _watch_lock:
                _watch["last"] = current


def focus_tv():
    run(["hyprctl", "dispatch", f'hl.dsp.focus({{ monitor = "{TV_OUTPUT}" }})'])


# --- games -----------------------------------------------------------------------------

_VDF_KV_RE = re.compile(r'^\s*"([^"]+)"\s+"([^"]*)"', re.M)
_VDF_U32 = struct.Struct("<I")
_VDF_U64 = struct.Struct("<Q")
_ACF_RE = re.compile(r"appmanifest_\d+\.acf")
_STEAM_ART_ORDER = ("library_600x900.jpg", "library_capsule.jpg", "library_header.jpg", "header.jpg")
_STEAM_ART_WANT = frozenset(_STEAM_ART_ORDER)


def read_vdf_text(path):
    """Flat key/value pairs from a text VDF (enough for appmanifest files)."""
    try:
        with open(path, errors="replace") as f:
            return dict(_VDF_KV_RE.findall(f.read()))
    except OSError:
        return {}


def read_vdf_binary(data, max_depth=32):
    """Parse Steam's binary VDF (shortcuts.vdf) into nested dicts."""
    pos = 0
    end_len = len(data)
    u32_unpack = _VDF_U32.unpack_from
    u64_unpack = _VDF_U64.unpack_from

    def node(depth):
        nonlocal pos
        if depth > max_depth:
            raise ValueError("VDF nested too deep")
        out = {}
        while pos < end_len:
            kind = data[pos]
            pos += 1
            if kind == 0x08:
                return out
            nul = data.find(b"\x00", pos)
            if nul < 0:
                raise ValueError("unterminated VDF key")
            key = data[pos:nul].decode("utf-8", "replace")
            pos = nul + 1
            if kind == 0x00:
                out[key] = node(depth + 1)
            elif kind == 0x01:
                nul = data.find(b"\x00", pos)
                if nul < 0:
                    raise ValueError("unterminated VDF string")
                out[key] = data[pos:nul].decode("utf-8", "replace")
                pos = nul + 1
            elif kind == 0x02:
                if pos + 4 > end_len:
                    raise ValueError("truncated VDF uint32")
                out[key] = u32_unpack(data, pos)[0]
                pos += 4
            elif kind == 0x07:
                if pos + 8 > end_len:
                    raise ValueError("truncated VDF uint64")
                out[key] = u64_unpack(data, pos)[0]
                pos += 8
            else:
                raise ValueError(f"unknown VDF type {kind:#x}")
        return out

    return node(0)


def steam_libraries():
    libs = [STEAM]
    vdf = os.path.join(STEAM, "steamapps/libraryfolders.vdf")
    try:
        with open(vdf, errors="replace") as f:
            libs += re.findall(r'"path"\s+"([^"]+)"', f.read())
    except OSError:
        pass
    seen, out = set(), []
    for lib in libs:
        real = os.path.realpath(lib)
        if real not in seen and os.path.isdir(os.path.join(real, "steamapps")):
            seen.add(real)
            out.append(real)
    return out


def steam_art(appid):
    """Portrait cover if Steam cached one, else the wide header."""
    base = os.path.join(STEAM, "appcache/librarycache")
    folder = os.path.join(base, str(appid))
    found = {}
    # Newer Steam nests each image in a hash-named folder: <appid>/<hash>/library_capsule.jpg
    stack = [folder]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    name = entry.name
                    if name in _STEAM_ART_WANT:
                        if name == "library_600x900.jpg" and entry.is_file():
                            return entry.path
                        if name not in found and entry.is_file():
                            found[name] = entry.path
                    elif entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
        except OSError:
            continue
    for name in _STEAM_ART_ORDER:
        if name in found:
            return found[name]
    legacy = os.path.join(base, f"{appid}_library_600x900.jpg")
    return legacy if os.path.isfile(legacy) else ""


def grid_art(grid, appid):
    """Custom art in Steam's userdata/<user>/config/grid: <appid>p is the portrait cover,
    <appid> the wide one. Non-Steam shortcuts have no other art."""
    for stem in (f"{appid}p", str(appid)):
        for ext in ("jpg", "png", "jpeg", "webp"):
            p = os.path.join(grid, f"{stem}.{ext}")
            if os.path.isfile(p):
                return p
    return ""


def _safe_int(val, default=0):
    if isinstance(val, bool):
        return default
    try:
        return int(val or 0)
    except (TypeError, ValueError):
        return default


_playtime_cache = {"key": None, "minutes": {}}


def steam_playtime():
    """Minutes played per Steam app id, from each user's localconfig.vdf."""
    paths = sorted(_glob(os.path.join(STEAM, "userdata"), "config/localconfig.vdf"))
    try:
        key = tuple((p, os.stat(p).st_mtime_ns) for p in paths)
    except OSError:
        return {}
    if key == _playtime_cache["key"]:
        return _playtime_cache["minutes"]
    minutes = {}
    for path in paths:
        stack, name = [], ""
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if line == "{":
                        stack.append(name.lower())
                    elif line == "}":
                        if stack:
                            stack.pop()
                    else:
                        m = re.match(r'"([^"]*)"(?:\s+"([^"]*)")?$', line)
                        if not m:
                            continue
                        if m.group(2) is None:
                            name = m.group(1)
                        elif m.group(1).lower() == "playtime" and len(stack) >= 2 and stack[-2] == "apps":
                            minutes[stack[-1]] = max(minutes.get(stack[-1], 0), _safe_int(m.group(2)))
        except OSError:
            continue
    _playtime_cache.update(key=key, minutes=minutes)
    return minutes


def steam_games():
    games = []
    playtime = steam_playtime()
    for lib in steam_libraries():
        apps = os.path.join(lib, "steamapps")
        for name in os.listdir(apps):
            if not _ACF_RE.fullmatch(name):
                continue
            m = read_vdf_text(os.path.join(apps, name))
            appid, title = m.get("appid", ""), m.get("name", "")
            if not appid.isdigit() or not title or NOT_GAMES.search(title):
                continue
            games.append({"id": f"steam:{appid}", "name": title, "source": "Steam",
                          "played": _safe_int(m.get("LastPlayed")), "art": steam_art(appid),
                          "minutes": playtime.get(appid, 0), "launch": ["steam", f"steam://rungameid/{appid}"]})
    for path in sorted(_glob(os.path.join(STEAM, "userdata"), "config/shortcuts.vdf")):
        try:
            with open(path, "rb") as f:
                tree = read_vdf_binary(f.read())
        except (OSError, ValueError, IndexError, struct.error):
            continue
        for entry in (tree.get("shortcuts") or {}).values():
            if not isinstance(entry, dict):
                continue
            title = entry.get("AppName") or entry.get("appname") or ""
            appid = entry.get("appid")
            if not title or isinstance(appid, bool) or not isinstance(appid, int):
                continue
            gameid = (appid << 32) | 0x02000000
            games.append({"id": f"steam:{gameid}", "name": title, "source": "Steam shortcut",
                          "played": _safe_int(entry.get("LastPlayTime")),
                          "art": grid_art(os.path.join(os.path.dirname(path), "grid"), appid),
                          "launch": ["steam", f"steam://rungameid/{gameid}"]})
    return games


def _glob(root, tail):
    try:
        users = os.listdir(root)
    except OSError:
        return []
    return [os.path.join(root, u, tail) for u in users if os.path.isfile(os.path.join(root, u, tail))]


def _lutris_minutes(hours):
    try:
        return max(0, int(float(hours or 0) * 60))
    except (TypeError, ValueError, OverflowError):
        return 0


def lutris_games():
    db = os.path.join(LUTRIS, "pga.db")
    if not os.path.isfile(db):
        return []
    try:
        con = sqlite3.connect(f"file:{urllib.parse.quote(db)}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return []
    try:
        rows = con.execute("select id, name, slug, lastplayed from games where installed = 1").fetchall()
        try:
            hours = dict(con.execute("select id, playtime from games where installed = 1"))
        except sqlite3.Error:
            hours = {}  # an older Lutris without the column
    except sqlite3.Error:
        return []
    finally:
        con.close()
    out = []
    for gid, name, slug, played in rows:
        art = ""
        for ext in ("jpg", "png"):
            p = os.path.join(LUTRIS, "coverart", f"{slug}.{ext}")
            if slug and os.path.isfile(p):
                art = p
                break
        title = name or slug or "?"
        if title.islower():
            title = title.title()
        out.append({"id": f"lutris:{gid}", "name": title, "source": "Lutris", "played": int(played or 0), "art": art,
                    "minutes": _lutris_minutes(hours.get(gid)), "launch": ["lutris", f"lutris:rungameid/{gid}"]})
    return out


OMAKADE_DB = os.path.join(HOME, ".local/share/omakade/library.sqlite3")
# Emulated games come from Omakade's library: it already scans these emulators, and
# `omakade --play Source:runner:appId` starts one without opening its own window. The key
# parts match Omakade's models (Lichii: no runner; Ryujinx: flatpak app id; PCSX2: disc serial,
# and the app id is the disc path). Each query gives name, runner, app id, file, cover, played.
EMULATORS = (
    ("Lichii", "select name, '', game_id, path, cover_path, last_played from lichii_games where hidden = 0"),
    ("Ryujinx", "select name, flatpak_app_id, game_id, path, cover_path, last_played "
                "from ryujinx_games where hidden = 0"),
    ("PCSX2", "select name, coalesce(serial, ''), 'path:' || path, path, cover_path, last_played "
              "from pcsx2_games where hidden = 0"),
)


def emulator_games():
    if not os.path.isfile(OMAKADE_DB):
        return []
    out = []
    try:
        con = sqlite3.connect(f"file:{urllib.parse.quote(OMAKADE_DB)}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return []
    try:
        try:
            overrides = {(s, r or "", a): c for s, r, a, c in
                         con.execute("select source, runner, app_id, cover_path from artwork_overrides")}
        except sqlite3.Error:
            overrides = {}
        for source, query in EMULATORS:
            try:
                rows = con.execute(query).fetchall()
            except sqlite3.Error:
                continue  # an Omakade without this emulator's table
            for name, runner, app_id, path, cover, played in rows:
                if not name or not app_id or not path or not os.path.exists(path):
                    continue  # Omakade keeps rows for games whose files are gone
                runner = runner or ""
                key = f"{source}:{runner}:{app_id}"
                # The cover picked in Omakade first, then the one its scan found.
                art = next((c for c in (overrides.get((source, runner, app_id)), cover)
                            if c and os.path.isfile(c)), "")
                num = int(hashlib.sha1(key.encode()).hexdigest()[:15], 16)
                out.append({"id": f"emu:{num}", "name": name, "source": source, "emu": True,
                            "played": int(played or 0), "art": art, "launch": ["omakade", "--play", key]})
    finally:
        con.close()
    return out


_games_lock = threading.Lock()
_games_cache = {"at": 0.0, "games": []}


def all_games(fresh=False):
    with _games_lock:
        if not fresh and time.monotonic() - _games_cache["at"] <= 30:
            return list(_games_cache["games"])
    games = steam_games() + lutris_games() + emulator_games()
    games.sort(key=lambda g: (-g["played"], g["name"].lower()))
    with _games_lock:
        _games_cache.update(at=time.monotonic(), games=games)
        return list(games)


def find_game(gid):
    for g in all_games():
        if g["id"] == gid:
            return g
    for g in all_games(fresh=True):
        if g["id"] == gid:
            return g
    return None


def launch_game(game):
    detach(game["launch"])


def clients():
    ok, out = run(["hyprctl", "clients", "-j"])
    try:
        return json.loads(out) if ok else []
    except ValueError:
        return []


def monitor_id(output=None):
    ok, out = run(["hyprctl", "monitors", "-j"])
    try:
        mons = json.loads(out) if ok else []
    except ValueError:
        return None
    if output is None:
        return next((m["id"] for m in mons if m.get("description", "").startswith(TV_DESC)), None)
    return next((m["id"] for m in mons if m.get("name") == output), None)


def tv_monitor_id():
    return monitor_id()


def place_on_tv(before, seconds=90, output=None):
    """Steam opens Big Picture (and some games) where its own window last was, not
    on the focused TV. Watch for the first new window and move it to the TV (or to
    the virtual stream screen when output is given)."""
    target_output = output or TV_OUTPUT

    def work():
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            time.sleep(0.5)
            target_id = tv_monitor_id() if output is None else monitor_id(output)
            if target_id is None:
                return  # the TV or stream screen went away meanwhile
            for c in clients():
                addr = c.get("address", "")
                if addr in before or not c.get("mapped", True):
                    continue
                if c.get("class") == "steam" and c.get("title") != "Steam Big Picture Mode":
                    before.add(addr)  # Steam's own dialogs and the library window
                    continue
                if c.get("monitor") != target_id:
                    run(["hyprctl", "dispatch",
                         f"hl.dsp.window.move({{ monitor = '{target_output}', window = 'address:{addr}' }})"])
                if output is not None:
                    run(["hyprctl", "dispatch",
                         f"hl.dsp.window.fullscreen({{ mode = 'fullscreen', action = 'set', window = 'address:{addr}' }})"])
                return
    threading.Thread(target=work, daemon=True).start()


# --- scenes ----------------------------------------------------------------------------

class Job:
    """One scene at a time; the phone polls its progress through /api/state."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"name": "", "step": "", "running": False, "error": "", "at": 0}
        self.cancelled = threading.Event()

    def start(self, name, fn):
        with self.lock:
            if self.state["running"]:
                return False
            self.state = {"name": name, "step": "Starting", "running": True, "error": "", "at": time.time()}
            self.cancelled.clear()

        def work():
            try:
                fn(self.step)
                self.finish("")
            except Exception as e:  # report anything to the phone instead of dying silently
                self.finish(str(e)[:200] or e.__class__.__name__)

        threading.Thread(target=work, daemon=True).start()
        return True

    def step(self, text):
        with self.lock:
            self.state["step"] = text

    def progress(self, i, n):
        """Step i of n. Only scenes made on the phone know this, and only they can be stopped."""
        with self.lock:
            self.state.update(i=i, n=n, stoppable=True)

    def finish(self, error):
        with self.lock:
            self.state.update(running=False, error=error, step="Failed" if error else "Done", at=time.time())

    def snapshot(self):
        with self.lock:
            return dict(self.state)


JOB = Job()


def game_night(cfg, game):
    def scene(step):
        step("Waking the TV")
        status = tv_status()
        if not status.get("online") or status.get("power") != "Active":
            tv("on")
            if not wait_for(lambda: tv_status().get("online"), 25, 1):
                raise RuntimeError("the TV did not wake up")
        step("Turning on the TV display")
        set_tv_display(True)
        step("Switching the TV to the PC")
        switch_input(cfg["pc_input"])
        step("Moving sound to the TV")
        set_audio("tv")
        on_pc(cfg)
        focus_tv()
        # An already-open Big Picture counts as new, so it gets moved too.
        place_on_tv({c.get("address", "") for c in clients()
                     if game or c.get("title") != "Steam Big Picture Mode"})
        if game:
            step(f"Launching {game['name']}")
            detach(game["launch"])
        else:
            step("Opening Big Picture")
            detach(["steam", "steam://open/bigpicture"])
        time.sleep(1)
    return scene


# --- Game Night over the network: Sunshine on the PC, Moonlight on the Streamer -------------
# No cable: Moonlight on the living-room Streamer (installed and paired 2026-11-28) streams
# Sunshine's "Steam" app. That app's prep command (bedroom-stream start, shared with the
# bedroom) makes the BEDROOM virtual screen, opens Big Picture on it and moves new game
# windows there; the sound goes with the stream. Moonlight is told which PC and app over adb,
# through ShortcutTrampoline (the activity its own home-screen shortcuts open), so nobody
# picks them on the TV. Only one stream runs at a time, living room or bedroom.
SUNSHINE_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config"), "sunshine")
SUNSHINE_ASSETS = "/usr/share/sunshine"
SUNSHINE_API = "https://localhost:47990"
SUNSHINE_LOGIN = os.path.join(STATE_DIR, "sunshine.json")   # the web UI login, {"user", "password"}
STREAM_SCREEN = "BEDROOM"   # bedroom-stream's virtual screen: exists only while a stream is set up
STREAM_ROOM_FLAG = os.path.join(STATE_DIR, "stream-room")
MOONLIGHT = "com.limelight"


def sunshine_apps():
    """Names of apps configured in Sunshine's apps.json (e.g. ['Steam', 'Desktop'])."""
    try:
        with open(os.path.join(SUNSHINE_DIR, "apps.json")) as f:
            apps = json.load(f).get("apps") or []
    except (OSError, ValueError, AttributeError):
        return []
    out = []
    for app in apps:
        name = app.get("name") if isinstance(app, dict) else None
        if isinstance(name, str) and re.fullmatch(r"[\w .\-]{1,40}", name) and name not in out:
            out.append(name)
    return out


def sunshine_uuid():
    """The PC's id as Moonlight pairs with it (Sunshine's uniqueid)."""
    try:
        with open(os.path.join(SUNSHINE_DIR, "sunshine_state.json")) as f:
            state = json.load(f)
        uid = (state.get("root") or {}).get("uniqueid") or state.get("uniqueid") or ""
    except (OSError, ValueError, AttributeError):
        return ""
    return uid if isinstance(uid, str) and re.fullmatch(r"[0-9A-Fa-f-]{8,64}", uid) else ""


def _sunshine_image(path):
    """The picture Sunshine hashes into an app's id (its validate_app_image_path)."""
    default = os.path.join(SUNSHINE_ASSETS, "box.png")
    if not path or os.path.splitext(path)[1].lower() != ".png":
        return default
    if os.path.exists(os.path.join(SUNSHINE_ASSETS, path)):
        return os.path.join(SUNSHINE_ASSETS, path)
    if path == "./assets/steam.png":
        return os.path.join(SUNSHINE_ASSETS, "steam.png")
    return path if os.path.exists(path) else default


def _crc_id(text):
    value = zlib.crc32(text.encode()) & 0xFFFFFFFF
    return str(abs(value - (1 << 32) if value >= 1 << 31 else value))


def sunshine_app_id(name):
    """The id Moonlight starts a Sunshine app by. Sunshine keeps it nowhere: at startup it is
    the CRC32 of the app's name plus its picture's SHA-256, with the app's place in the list
    added if two collide (calculate_app_id in Sunshine's process.cpp). "" if there's no such
    app. Checked against a real launch 2026-11-28 (Steam = 1033022821)."""
    try:
        with open(os.path.join(SUNSHINE_DIR, "apps.json")) as f:
            apps = json.load(f).get("apps") or []
    except (OSError, ValueError, AttributeError):
        return ""
    seen = set()
    for index, app in enumerate(apps):
        if not isinstance(app, dict):
            continue
        parts = [str(app.get("name", ""))]
        image = _sunshine_image(str(app.get("image-path") or ""))
        if image != os.path.join(SUNSHINE_ASSETS, "box.png"):
            try:
                with open(image, "rb") as f:
                    parts.append(hashlib.sha256(f.read()).hexdigest())
            except OSError:
                parts.append(image)
        app_id = _crc_id("".join(parts))
        if app_id in seen:
            app_id = _crc_id("".join(parts) + str(index))
        seen.add(app_id)
        if app.get("name") == name:
            return app_id
    return ""


def sunshine(path, body=None):
    """POST to Sunshine's web API on this PC with the login saved for Couch Command."""
    try:
        with open(SUNSHINE_LOGIN) as f:
            login = json.load(f)
        auth = base64.b64encode(f"{login['user']}:{login['password']}".encode()).decode()
    except (OSError, ValueError, KeyError, TypeError):
        raise RuntimeError("no Sunshine login saved for Couch Command")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE   # Sunshine's own self-signed certificate, on localhost
    req = urllib.request.Request(SUNSHINE_API + path, method="POST", data=json.dumps(body or {}).encode(),
                                 headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=8) as r:
            return json.loads(r.read() or b"{}")
    except (OSError, ValueError) as e:
        raise RuntimeError(f"Sunshine didn't answer ({e})")


def streaming():
    """A stream is set up (the virtual screen it plays on exists)."""
    ok, out = run(["hyprctl", "monitors", "-j"])
    try:
        return ok and any(m.get("name") == STREAM_SCREEN for m in json.loads(out))
    except (ValueError, AttributeError):
        return False


def stream_room(is_streaming=None):
    """Which room owns the active stream ('living', 'bedroom', or '')."""
    if is_streaming is None:
        is_streaming = streaming()
    if not is_streaming:
        clear_stream_room()
        return ""
    try:
        with open(STREAM_ROOM_FLAG) as f:
            val = f.read().strip()
        return val if val in ("living", "bedroom") else ""
    except OSError:
        return ""


def set_stream_room(room):
    if room not in ("living", "bedroom"):
        return
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    with open(STREAM_ROOM_FLAG, "w") as f:
        f.write(room)


def clear_stream_room():
    try:
        os.remove(STREAM_ROOM_FLAG)
    except FileNotFoundError:
        pass


def start_moonlight(app, host=None, name="Streamer"):
    """Moonlight on a Google TV box (Streamer or bedroom onn), straight into `app` on this PC."""
    if not isinstance(app, str) or not re.fullmatch(r"[\w .\-]{1,40}", app):
        raise ValueError("bad Sunshine app name")
    uuid, app_id = sunshine_uuid(), sunshine_app_id(app)
    if not uuid:
        raise RuntimeError("Sunshine hasn't run on this PC yet")
    if not app_id:
        raise RuntimeError(f"Sunshine has no app called {app}")
    if host is None:
        host = streamer_host()
    if "package:" not in adb_shell(host, name, "pm", "path", MOONLIGHT):
        raise RuntimeError(f"Moonlight isn't installed on the {name}")
    adb_shell(host, name, "input", "keyevent", "KEYCODE_WAKEUP")
    out = adb_shell(host, name, "am", "start", "-n", f"{MOONLIGHT}/.ShortcutTrampoline",
                    "--es", "UUID", uuid, "--es", "AppName", "'" + app + "'", "--es", "AppId", app_id)
    if re.search(r"(?:^|\n)Error\b|Exception", out):
        raise RuntimeError(f"couldn't start Moonlight on the {name} ({out.splitlines()[0][:120]})")


def end_stream(cfg, room=None):
    """Quit the streamed app in Sunshine: its undo (bedroom-stream stop) closes Big Picture
    and takes the virtual screen away. For the living room, puts the films picture back while
    Moonlight's menu is still in front, then sends Home to whichever box was streaming."""
    owner = room if room in ("living", "bedroom") else (stream_room(is_streaming=True) or "living")
    try:
        sunshine("/api/apps/close")
    except RuntimeError:
        pass  # bedroom-stream's watcher still cleans up once the stream is gone a while
    if owner == "living" and os.path.exists(PICTURE_FLAG):
        wait_for(lambda: restore_picture(cfg), 6, 1)
    try:
        if owner == "bedroom":
            adb_shell(onn_host(), "bedroom onn", "input", "keyevent", "KEYCODE_HOME")
        else:
            adb_shell(streamer_host(), "Streamer", "input", "keyevent", "KEYCODE_HOME")
    except RuntimeError:
        pass
    clear_stream_room()


# The TV's picture during a stream. The Streamer's input keeps FILMMAKER MODE for films (set
# 2026-11-10): warm and dim, and slow to answer a controller. A stream gets Game Optimizer
# (bright, the TV's low-lag mode) and the films picture comes back after. The TV applies a
# picture mode to what is showing (this input, SDR or HDR), so the switch back only happens
# while Moonlight's own screens (SDR, like the stream) are in front, never over the Streamer's
# home screen (its wallpaper is HDR). A flag file remembers the switch across restarts.
PICTURE_FLAG = os.path.join(STATE_DIR, "game-picture")
_picture = {"lock": threading.Lock(), "watching": False}


# While the Streamer is showing, the plugin sends the arrows there. The TV's own pop-ups (an update, a
# sleep warning) and menus only hear buttons sent to the TV itself.
TV_BUTTONS = {"up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT", "ok": "ENTER", "back": "BACK",
              "home": "HOME", "settings": "QMENU"}


def tv_nudge(cfg, act):
    """Volume up or down by exactly one, as the phone shows it. The plugin's own up and down move by the
    step set for its bar widget (2 unless changed)."""
    if tv_driver(cfg) == "plugin":
        status = tv_status()
        now = status.get("volume")
        if status.get("online") and type(now) is int and 0 <= now <= 100:
            tv("volume", max(0, min(100, now + (1 if act == "up" else -1))))
            return
    tv(act)


def tv_button(key):
    ok, out = run(["python3", "-I", "-S", TV_BRIDGE, "button", TV_BUTTONS[key]], timeout=6)
    try:
        ok = ok and json.loads(out.splitlines()[-1]).get("ok") is True
    except (ValueError, IndexError, AttributeError):
        ok = False
    if not ok:
        raise RuntimeError("the TV didn't take that button")


def tv_picture(mode):
    ok, out = run(["python3", "-I", "-S", TV_BRIDGE, "picturemode", mode], timeout=15)
    try:
        return ok and json.loads(out.splitlines()[-1]).get("ok") is True
    except (ValueError, IndexError, AttributeError):
        return False


def streamer_top():
    """The Streamer's activity in front, like "com.limelight/.Game"; "" if adb can't tell."""
    try:
        out = adb_shell(streamer_host(), "Streamer", "dumpsys", "activity", "activities",
                        "|", "grep", "topResumedActivity", timeout=8)
    except RuntimeError:
        return ""
    m = re.search(r"topResumedActivity=ActivityRecord\{\S+ u\d+ (\S+)", out)
    return m.group(1) if m else ""


def game_picture(cfg):
    """Game Optimizer, once Moonlight shows the stream."""
    if not wait_for(lambda: streamer_top() == f"{MOONLIGHT}/.Game", 10, 1):
        return
    if tv_picture(cfg["stream_picture"]):
        open(PICTURE_FLAG, "w").close()
        watch_picture(cfg)


def restore_picture(cfg, top=None):
    """The films picture back, if Moonlight's screens are in front and the TV shows the
    Streamer: the TV sets the picture of whatever input is on, and switching to the PS5
    mid-stream must not give the PS5 the films picture. True once nothing is left to do."""
    with _picture["lock"]:
        if not os.path.exists(PICTURE_FLAG):
            return True
        if not (top or streamer_top()).startswith(MOONLIGHT + "/"):
            return False
        if tv_status().get("input") != cfg.get("streamer_input"):
            return False
        if not tv_picture(cfg.get("movie_picture") or "filmMaker"):
            return False
        os.remove(PICTURE_FLAG)
        return True


def watch_picture(cfg):
    """While the TV has the stream's picture: when Moonlight leaves the stream (quit on the TV,
    dropped, or closed from here), put the films picture back."""
    with _picture["lock"]:
        if _picture["watching"]:
            return
        _picture["watching"] = True

    def work():
        try:
            blind = 0
            while os.path.exists(PICTURE_FLAG):
                time.sleep(1)
                top = streamer_top()
                if not os.path.exists(PICTURE_FLAG):
                    break   # put back meanwhile (end_stream)
                blind = 0 if top else blind + 1
                if blind > 300:
                    break   # Streamer unreachable ~5 min (asleep): the next stream's end catches up
                if not top or top == f"{MOONLIGHT}/.Game":
                    continue
                if top.startswith(MOONLIGHT + "/"):
                    restore_picture(cfg, top)
                    continue
                # Moonlight was left before its menu was caught. What shows now may be HDR,
                # so the TV is left alone; the next stream's end puts the films picture back.
                print("stream picture: Moonlight left too fast to restore the films picture", flush=True)
                break
        finally:
            with _picture["lock"]:
                _picture["watching"] = False
    threading.Thread(target=work, daemon=True).start()


def stream_night(cfg, game, app=None):
    target_app = app or cfg.get("stream_app") or "Steam"

    def scene(step):
        if streaming() and stream_room(is_streaming=True) == "bedroom":
            step("Moving stream from bedroom")
            end_stream(cfg, room="bedroom")
            wait_for(lambda: not streaming(), 10, 0.5)
        step("Waking the TV")
        status = tv_status()
        if not status.get("online") or status.get("power") != "Active":
            tv("on")
            if not wait_for(lambda: tv_status().get("online"), 25, 1):
                raise RuntimeError("the TV did not wake up")
        step("Switching the TV to the Streamer")
        switch_input(cfg["streamer_input"])
        step("Starting the stream")
        start_moonlight(target_app)
        if not wait_for(streaming, 30, 1):
            raise RuntimeError("the stream didn't start; is Moonlight on the Streamer paired with Sunshine?")
        set_stream_room("living")
        if cfg.get("stream_picture") and cfg.get("movie_picture"):
            step("Game picture on the TV")
            game_picture(cfg)
        if game:
            step(f"Launching {game['name']}")
            time.sleep(2)   # Big Picture first; bedroom-stream's watcher moves the game onto the stream
            detach(game["launch"])
        time.sleep(1)
    return scene


def bedroom_stream_night(cfg, game, app=None):
    target_app = app or cfg.get("stream_app") or "Steam"

    def scene(step):
        if streaming() and stream_room(is_streaming=True) == "living":
            step("Moving stream from living room")
            end_stream(cfg, room="living")
            wait_for(lambda: not streaming(), 10, 0.5)
        step("Waking the bedroom TV")
        try:
            bedroom_power(cfg, "on")
        except RuntimeError:
            pass  # start_moonlight also sends KEYCODE_WAKEUP over adb
        step("Starting the stream")
        start_moonlight(target_app, host=onn_host(), name="bedroom onn")
        if not wait_for(streaming, 30, 1):
            raise RuntimeError("the stream didn't start; is Moonlight on the bedroom onn paired with Sunshine?")
        set_stream_room("bedroom")
        if game:
            step(f"Launching {game['name']}")
            time.sleep(2)   # Big Picture first; bedroom-stream's watcher moves the game onto the stream
            detach(game["launch"])
        time.sleep(1)
    return scene


# --- Party Night: Last Call (~/Work/Ai Games/last-call) ------------------------------------------
PARTY_URL = "http://localhost:8790/tv?autostart=1"
PARTY_APP = "Desktop"
PARTY_PROFILE = os.path.expanduser("~/.cache/last-call-tv")  # own browser profile, so its flags apply
# Brave first (the user's pick), any Chromium-family browser after that.
PARTY_BROWSERS = ["brave-origin", "brave", "brave-browser", "chromium"]


def party_running():
    ok, _ = run(["pgrep", "-f", PARTY_PROFILE])
    return ok


def close_party():
    if party_running():
        run(["pkill", "-f", PARTY_PROFILE])


def party_night(cfg):
    def scene(step):
        step("Opening the bar")
        run(["systemctl", "--user", "start", "last-call"])
        status = tv_status()
        use_stream = cfg.get("game_night", "stream") == "stream" or not tv_cable_connected(status)
        if use_stream:
            if streaming():
                prev_room = stream_room(is_streaming=True) or "living"
                step("Moving stream from bedroom" if prev_room == "bedroom" else "Switching stream")
                end_stream(cfg, room=prev_room)
                wait_for(lambda: not streaming(), 10, 0.5)
            step("Waking the TV")
            if not status.get("online") or status.get("power") != "Active":
                tv("on")
                if not wait_for(lambda: tv_status().get("online"), 25, 1):
                    raise RuntimeError("the TV did not wake up")
            step("Switching the TV to the Streamer")
            switch_input(cfg["streamer_input"])
            step("Starting the stream")
            start_moonlight(PARTY_APP)
            if not wait_for(streaming, 30, 1):
                raise RuntimeError("the stream didn't start; is Moonlight on the Streamer paired with Sunshine?")
            set_stream_room("living")
            if not wait_for(lambda: monitor_id(STREAM_OUTPUT) is not None, 10, 0.5):
                raise RuntimeError(f"the {STREAM_OUTPUT} stream screen did not appear")
            if cfg.get("stream_picture") and cfg.get("movie_picture"):
                step("Game picture on the TV")
                game_picture(cfg)
        else:
            step("Waking the TV")
            if not status.get("online") or status.get("power") != "Active":
                tv("on")
                if not wait_for(lambda: tv_status().get("online"), 25, 1):
                    raise RuntimeError("the TV did not wake up")
            step("Turning on the TV display")
            set_tv_display(True)
            step("Switching the TV to the PC")
            switch_input(cfg["pc_input"])
            step("Moving sound to the TV")
            set_audio("tv")
            on_pc(cfg)
            focus_tv()
        if not wait_for(lambda: run(["curl", "-sf", "-o", "/dev/null", PARTY_URL], timeout=3)[0], 15, 0.5):
            raise RuntimeError("the Last Call server did not start")
        step("Seating Mort")
        close_party()
        place_on_tv({c.get("address", "") for c in clients()},
                    output=STREAM_OUTPUT if use_stream else None)
        browser = next((b for b in PARTY_BROWSERS if shutil.which(b)), None)
        if not browser:
            raise RuntimeError("no Brave or Chromium installed")
        detach([browser, f"--user-data-dir={PARTY_PROFILE}", "--autoplay-policy=no-user-gesture-required",
                "--no-first-run", "--noerrdialogs", "--kiosk", f"--app={PARTY_URL}"])
        time.sleep(2)
    return scene


def back_to_desk(cfg, tv_off, room="living"):
    def scene(step):
        if room == "bedroom":
            if streaming():
                step("Ending the stream")
                end_stream(cfg, room="bedroom")
            if tv_off:
                step("Turning the bedroom TV off")
                bedroom_power(cfg, "off")
            return
        close_party()
        if streaming():
            step("Ending the stream")
            end_stream(cfg)
        elif os.path.exists(PICTURE_FLAG):
            restore_picture(cfg)
        off_pc()
        display_was_on = tv_display_on()
        if display_was_on or audio_target() == "tv":
            step("Moving sound to the desk")
            set_audio("desk")
        if display_was_on or os.path.exists(TV_FLAG):
            step("Turning off the TV display")
            set_tv_display(False)
        close_big_picture()
        if tv_off:
            step("Turning the TV off")
            tv("off")
        elif tv_status().get("online") and (display_was_on or tv_status().get("input") != cfg["streamer_input"]):
            step("Switching the TV to the Streamer")
            switch_input(cfg["streamer_input"])
    return scene


def switch_input(target):
    # Right after a wake the plugin has not listed the inputs yet.
    wait_for(lambda: tv_status().get("inputs"), 8, 0.5)
    result = tv("input", target)
    if result != "ok":
        raise RuntimeError(f"TV input {target}: {result or 'no answer'}")
    return result


# --- Goodnight ----------------------------------------------------------------------------
# One tap at bedtime: each part the phone ticked runs on its own, so one that fails (a TV
# that doesn't answer) never stops the rest, and a part that is already off is left alone.
GOODNIGHT_PARTS = ("living", "bedroom", "peak", "lights", "sleep")
LIGHTS_PLUGIN = os.path.join(HOME, ".config/omarchy/plugins/auxxed.lights")
SLEEP_DELAY = 4.0  # long enough for the phone to see "done" before the PC sleeps


def goodnight_options():
    """What Goodnight can reach on this PC, so the phone only offers those."""
    return {"bedroom": bool(onn_host()), "peak": os.path.exists(PEAK_SOCKET),
            "lights": os.path.isdir(LIGHTS_PLUGIN)}


def living_off(cfg, step):
    in_use = ((streaming() and stream_room() != "bedroom") or tv_display_on() or os.path.exists(TV_FLAG)
              or audio_target() == "tv" or os.path.exists(PICTURE_FLAG) or party_running())
    online = bool(tv_status().get("online"))
    if in_use:
        back_to_desk(cfg, tv_off=online)(step)
    elif online:
        step("Turning the TV off")
        tv("off")


def bedroom_off(cfg, step):
    if streaming() and stream_room() == "bedroom":
        step("Ending the bedroom stream")
        end_stream(cfg, room="bedroom")
    tv_state = roku_status(cfg, 0)
    if tv_state.get("online") and tv_state.get("power") and tv_state.get("power") not in ("PowerOn", "DisplayOff"):
        return  # the bedroom TV is already in standby
    step("Turning the bedroom TV off")
    bedroom_power(cfg, "off")


def peak_night():
    try:
        st = _peak_status()
    except PeakError:
        return  # QuickPuff isn't running, or no Peak is connected
    if st.get("operating_state_id") in PEAK_HEATING:
        peak_stop()
    if st.get("lantern") is True:
        peak_request("stop_lantern")


def lights_off():
    ok, out = run(["omarchy-shell", "lights", "off"])
    if not ok:
        raise RuntimeError(out.splitlines()[0][:80] if out else "no answer")


def goodnight(cfg, parts):
    def scene(step):
        failed = []

        def attempt(label, what, fn):
            step(label)
            try:
                fn()
            except Exception as e:  # keep going: the other parts still need turning off
                failed.append(f"{what} ({str(e)[:80] or e.__class__.__name__})")

        if parts.get("living"):
            attempt("Living room", "living room", lambda: living_off(cfg, step))
        if parts.get("bedroom") and onn_host():
            attempt("Bedroom", "bedroom TV", lambda: bedroom_off(cfg, step))
        if parts.get("peak"):
            attempt("Settling the Peak", "Peak", peak_night)
        if parts.get("lights"):
            attempt("Desk lights off", "desk lights", lights_off)
        if parts.get("sleep"):
            step("Sleeping the PC")
            threading.Timer(SLEEP_DELAY, lambda: run(["systemctl", "suspend"])).start()
        if failed:
            raise RuntimeError("didn't turn off: " + "; ".join(failed))
    return scene


# --- Agents ---------------------------------------------------------------------------------
# Claude Code Remote Control (`claude remote-control` in claude_dir, as a background user unit)
# and Gemini / Antigravity Remote Control (`agy remote-control`, as antigravity-cli-daemon) let
# the phone start sessions that run on this PC. Claude records the live server's environment in
# ~/.claude/projects/<dir>/bridge-pointer.json (its redrawn status line goes to /dev/null);
# Antigravity records this machine's instance name in ~/.gemini/config/config.json.
# Usage meters come from the records Omarchy's Agents bar plugin keeps.
CLAUDE_UNIT = "couch-claude-remote"
CLAUDE_HOME = os.path.join(HOME, ".claude")
CLAUDE_MODES = ("default", "acceptEdits", "auto", "plan", "dontAsk", "bypassPermissions")
GEMINI_UNIT = "antigravity-cli-daemon.service"
GEMINI_CONFIG = os.path.join(HOME, ".gemini", "config", "config.json")
GEMINI_LINK = "https://antigravity.google.com"
GEMINI_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
AGENT_USAGE = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(HOME, ".local/state"),
                           "omarchy/agents/usage")
AGENT_FIRST = ("claude", "agy", "codex", "grok")
_agents_lock = threading.Lock()


def _read_json_file(path, limit=256 * 1024):
    """Read a small regular JSON object without following symlinks."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return {}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return {}
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            fd = -1
            data = json.loads(f.read(limit))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
    finally:
        if fd >= 0:
            os.close(fd)


def _display_folder(folder):
    if folder == HOME:
        return "~"
    if folder.startswith(HOME + "/"):
        return "~/" + folder[len(HOME) + 1:]
    return folder


def claude_dir(cfg):
    return os.path.realpath(os.path.expanduser(cfg.get("claude_dir") or "~/Work"))


def unit_pid(unit):
    ok, out = run(["systemctl", "--user", "show", unit, "-p", "ActiveState", "-p", "MainPID"])
    props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line) if ok else {}
    if props.get("ActiveState") not in ("active", "activating"):
        return 0
    try:
        return int(props.get("MainPID") or 0) or -1  # -1: running, pid not known yet
    except ValueError:
        return -1


def bridge_pointer(folder):
    path = os.path.join(CLAUDE_HOME, "projects", re.sub(r"[^A-Za-z0-9]", "-", folder), "bridge-pointer.json")
    return _read_json_file(path, limit=64 * 1024)


def claude_remote(cfg):
    folder = claude_dir(cfg)
    pid = unit_pid(CLAUDE_UNIT)
    out = {"on": bool(pid), "ready": False, "folder": _display_folder(folder),
           "mode": cfg.get("claude_mode") or "default"}
    pointer = bridge_pointer(folder)
    env = pointer.get("environmentId") or ""
    if pid and pointer.get("pid") == pid and re.fullmatch(r"env_[A-Za-z0-9]+", env):
        out["ready"] = True
        out["link"] = "https://claude.ai/code?environment=" + env
    return out


def claude_remote_set(cfg, on, wait=20):
    with _agents_lock:
        if not on:
            run(["systemctl", "--user", "stop", CLAUDE_UNIT])
            return claude_remote(cfg)
        folder = claude_dir(cfg)
        mode = cfg.get("claude_mode") or "default"
        if not os.path.isdir(folder):
            raise RuntimeError(f"{folder} isn't a folder")
        if mode not in CLAUDE_MODES:
            raise RuntimeError(f"claude_mode {mode!r} isn't one Claude knows")
        if not unit_pid(CLAUDE_UNIT):
            run(["systemctl", "--user", "reset-failed", CLAUDE_UNIT])
            ok, out = run(["systemd-run", "--user", "--unit", CLAUDE_UNIT, "--collect",
                           "--description", "Claude Remote Control (Couch Command)",
                           "-p", f"WorkingDirectory={folder}", "-p", "StandardOutput=null",
                           "claude", "remote-control", "--permission-mode", mode])
            if not ok:
                raise RuntimeError("couldn't start Claude: " + (out.splitlines() or ["no answer"])[-1][:120])
        wait_for(lambda: claude_remote(cfg)["ready"] or not unit_pid(CLAUDE_UNIT), wait, 0.5)
        state = claude_remote(cfg)
        if not state["on"]:
            ok, log = run(["journalctl", "--user", "-u", CLAUDE_UNIT, "-n", "3", "-o", "cat", "--no-pager"])
            raise RuntimeError("Claude stopped right away" + (": " + log.splitlines()[-1][:120] if ok and log.strip() else ""))
        return state


def gemini_hostname():
    """The CLI remote-control instance name Antigravity saves in ~/.gemini/config/config.json."""
    cfg = _read_json_file(GEMINI_CONFIG, limit=64 * 1024)
    user = cfg.get("userSettings")
    name = user.get("cliRemoteControlHostname") if isinstance(user, dict) else ""
    if not isinstance(name, str):
        return ""
    name = name.strip()
    return name[:64] if GEMINI_NAME_RE.fullmatch(name) else ""


def gemini_remote(cfg):
    pid = unit_pid(GEMINI_UNIT)
    name = gemini_hostname() or str(cfg.get("gemini_name") or "").strip()[:64]
    ready = bool(pid > 0)
    out = {"on": bool(pid), "ready": ready, "name": name}
    if ready:
        out["link"] = GEMINI_LINK
    return out


def _clean_agy_error(out):
    lines = [line.strip() for line in (out or "").splitlines() if line.strip()]
    real = [line for line in lines if "composite_token_storage.go" not in line]
    return ((real or lines or ["no answer"])[-1])[:120]


def gemini_remote_set(cfg, on, wait=15):
    with _agents_lock:
        if not on:
            run(["agy", "remote-control", "stop"], timeout=15)
            if unit_pid(GEMINI_UNIT):
                run(["systemctl", "--user", "stop", GEMINI_UNIT])
            return gemini_remote(cfg)
        name = str(cfg.get("gemini_name") or "").strip()
        if name and not GEMINI_NAME_RE.fullmatch(name):
            raise RuntimeError(f"gemini_name {name!r} isn't a valid instance name")
        if not unit_pid(GEMINI_UNIT):
            cmd = ["agy", "remote-control", "start", "--session"]
            if name:
                cmd += ["--name", name]
            ok, out = run(cmd, timeout=20)
            if not ok:
                raise RuntimeError("couldn't start Gemini: " + _clean_agy_error(out))
        wait_for(lambda: (gemini_remote(cfg)["ready"] and bool(gemini_hostname())) or not unit_pid(GEMINI_UNIT),
                 wait, 0.5)
        state = gemini_remote(cfg)
        if not state["on"]:
            ok, log = run(["journalctl", "--user", "-u", GEMINI_UNIT, "-n", "3", "-o", "cat", "--no-pager"])
            raise RuntimeError("Gemini stopped right away" + (": " + log.splitlines()[-1][:120] if ok and log.strip() else ""))
        return state


def agent_usage(now=None):
    """Limits from Omarchy's Agents plugin, for the agents that are signed in and have some."""
    now = now or time.time()
    out = []
    try:
        names = sorted(n for n in os.listdir(AGENT_USAGE) if n.endswith(".json"))
    except OSError:
        return []
    for name in names:
        rec = _read_json_file(os.path.join(AGENT_USAGE, name), limit=256 * 1024)
        if not rec or not rec.get("ready"):
            continue
        raw_limits = rec.get("limits")
        if not isinstance(raw_limits, list):
            continue
        limits = []
        for lim in raw_limits:
            pct = lim.get("percent") if isinstance(lim, dict) else None
            if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(pct):
                continue
            limits.append({"label": str(lim.get("title") or lim.get("label") or "Limit")[:40],
                           "percent": max(0.0, min(1.0, float(pct))),
                           "resetsAt": str(lim.get("resetsAt") or "")[:40]})
        if not limits:
            continue
        try:
            updated = datetime.datetime.fromisoformat(rec.get("updatedAt")).timestamp()
        except (TypeError, ValueError):
            updated = 0
        out.append({"id": str(rec.get("id") or name[:-5])[:30], "name": str(rec.get("name") or name[:-5])[:30],
                    "tier": str(rec.get("tierLabel") or "")[:30], "limits": limits[:6],
                    "age": max(0, int(now - updated)) if updated else None, "stale": bool(rec.get("limitsStale"))})
    out.sort(key=lambda a: (AGENT_FIRST.index(a["id"]) if a["id"] in AGENT_FIRST else len(AGENT_FIRST), a["name"]))
    # Grok Bot only repeats a pool Grok already shows: leave out an agent with nothing new.
    shown, kept = set(), []
    for agent in out:
        limits = {(l["label"], l["percent"], l["resetsAt"]) for l in agent["limits"]}
        if limits <= shown:
            continue
        shown |= limits
        kept.append(agent)
    return kept


# --- PC touchpad and keyboard ---------------------------------------------------------------
# The phone's PC tab drives a virtual mouse and keyboard made through /dev/uinput (the
# desktop session has access to it). The phone only ever sends numbers, a button name, a key
# name from PC_KEYS, or text that is typed key by key with the desk's US layout, so nothing
# it sends reaches a shell. The device is made on first use and lives as long as couchd.
UINPUT = "/dev/uinput"
EV_SYN, EV_KEY, EV_REL = 0, 1, 2
REL_X, REL_Y, REL_HWHEEL, REL_WHEEL, REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES = 0, 1, 6, 8, 11, 12
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT = 0x40045564, 0x40045565, 0x40045566
UI_DEV_SETUP, UI_DEV_CREATE, UI_DEV_DESTROY = 0x405C5503, 0x5501, 0x5502  # struct uinput_setup is 92 bytes
BUS_VIRTUAL = 0x06
PC_BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}
PC_KEYS = {"esc": 1, "backspace": 14, "tab": 15, "enter": 28, "space": 57, "home": 102, "up": 103,
           "pageup": 104, "left": 105, "right": 106, "end": 107, "down": 108, "pagedown": 109,
           "delete": 111, "super": 125}
PC_MODS = {"ctrl": 29, "shift": 42, "alt": 56, "super": 125}
KEY_SHIFT = 42
WHEEL_NOTCH = 120  # hi-res wheel units per classic wheel click
TEXT_MAX = 500


def _us_keymap():
    keys = {}
    for i, ch in enumerate("1234567890"):
        keys[ch] = (2 + i, False)
    for row, first in (("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44)):
        for i, ch in enumerate(row):
            keys[ch] = (first + i, False)
            keys[ch.upper()] = (first + i, True)
    plain = {"-": 12, "=": 13, "[": 26, "]": 27, ";": 39, "'": 40, "`": 41, "\\": 43,
             ",": 51, ".": 52, "/": 53, " ": 57, "\t": 15, "\n": 28}
    shifted = {"!": 2, "@": 3, "#": 4, "$": 5, "%": 6, "^": 7, "&": 8, "*": 9, "(": 10, ")": 11,
               "_": 12, "+": 13, "{": 26, "}": 27, ":": 39, '"': 40, "~": 41, "|": 43,
               "<": 51, ">": 52, "?": 53}
    keys.update({ch: (code, False) for ch, code in plain.items()})
    keys.update({ch: (code, True) for ch, code in shifted.items()})
    return keys


KEYMAP = _us_keymap()


class VirtualInput:
    """One uinput device with a mouse's buttons, axes and wheels plus a keyboard's keys."""

    def __init__(self, path=UINPUT):
        self.path = path
        self.lock = threading.Lock()
        self.fd = None
        self.wheel = [0, 0]  # hi-res remainders that haven't added up to a whole click yet

    def _open(self):
        if self.fd is not None:
            return
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError as e:
            raise RuntimeError(f"can't make a virtual mouse ({e.strerror or e})") from None
        try:
            for ev in (EV_KEY, EV_REL):
                fcntl.ioctl(fd, UI_SET_EVBIT, ev)
            for code in (REL_X, REL_Y, REL_WHEEL, REL_HWHEEL, REL_WHEEL_HI_RES, REL_HWHEEL_HI_RES):
                fcntl.ioctl(fd, UI_SET_RELBIT, code)
            keys = (set(PC_BUTTONS.values()) | set(PC_KEYS.values()) | set(PC_MODS.values())
                    | {c for c, _ in KEYMAP.values()})
            for code in sorted(keys):
                fcntl.ioctl(fd, UI_SET_KEYBIT, code)
            fcntl.ioctl(fd, UI_DEV_SETUP, struct.pack("HHHH80sI", BUS_VIRTUAL, 0, 0, 1, b"Couch Command touchpad", 0))
            fcntl.ioctl(fd, UI_DEV_CREATE)
        except OSError as e:
            os.close(fd)
            raise RuntimeError(f"can't make a virtual mouse ({e.strerror or e})") from None
        self.fd = fd
        time.sleep(0.2)  # let the compositor take the new device before its first event

    def close(self):
        with self.lock:
            fd, self.fd = self.fd, None
            if fd is not None:
                try:
                    fcntl.ioctl(fd, UI_DEV_DESTROY)
                except OSError:
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _send_locked(self, events):
        """Write packed input_events while holding self.lock; resets fd on device error."""
        data = b"".join(b"".join(struct.pack("llHHi", 0, 0, t, c, v) for t, c, v in report)
                        + struct.pack("llHHi", 0, 0, EV_SYN, 0, 0) for report in events)
        self._open()
        view = memoryview(data)
        retries = 0
        while view:
            try:
                n = os.write(self.fd, view)
                view = view[n:]
                retries = 0
            except OSError as e:
                if e.errno in (errno.EINTR, errno.EAGAIN) and retries < 5:
                    retries += 1
                    time.sleep(0.002)
                    continue
                fd, self.fd = self.fd, None
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                raise RuntimeError(f"the virtual mouse stopped answering ({e.strerror or e})") from None

    def _send(self, events):
        """events: a list of reports, each a list of (type, code, value); SYN after each."""
        with self.lock:
            self._send_locked(events)

    def move(self, dx=0, dy=0, wheel=0, hwheel=0):
        with self.lock:
            report = []
            if dx:
                report.append((EV_REL, REL_X, dx))
            if dy:
                report.append((EV_REL, REL_Y, dy))
            for i, (amount, hi, lo) in enumerate(((wheel, REL_WHEEL_HI_RES, REL_WHEEL),
                                                  (hwheel, REL_HWHEEL_HI_RES, REL_HWHEEL))):
                if not amount:
                    continue
                report.append((EV_REL, hi, amount))
                self.wheel[i] += amount
                clicks = int(self.wheel[i] / WHEEL_NOTCH)
                if clicks:
                    report.append((EV_REL, lo, clicks))
                    self.wheel[i] -= clicks * WHEEL_NOTCH
            if report:
                self._send_locked([report])

    def button(self, name, action="click"):
        code = PC_BUTTONS[name]
        if action == "click":
            self._send([[(EV_KEY, code, 1)], [(EV_KEY, code, 0)]])
        else:
            self._send([[(EV_KEY, code, 1 if action == "down" else 0)]])

    def release(self):
        """Lets go of every button and Shift, in case the phone dropped a release."""
        with self.lock:
            if self.fd is not None:
                self._send_locked([[(EV_KEY, code, 0) for code in (*PC_BUTTONS.values(), KEY_SHIFT)]])

    def key(self, name, mods=()):
        if name in PC_KEYS:
            code, shift = PC_KEYS[name], False
        elif isinstance(name, str) and len(name) == 1 and name in KEYMAP:
            code, shift = KEYMAP[name]
        else:
            raise KeyError(name)
        mod_codes = list(dict.fromkeys(
            [PC_MODS[m] for m in mods] + ([KEY_SHIFT] if shift else [])
        ))
        mod_codes = [c for c in mod_codes if c != code]
        reports = [[(EV_KEY, mc, 1)] for mc in mod_codes]
        reports += [[(EV_KEY, code, 1)], [(EV_KEY, code, 0)]]
        reports += [[(EV_KEY, mc, 0)] for mc in reversed(mod_codes)]
        self._send(reports)

    def text(self, text):
        """Types what the US layout can type; returns how many characters it skipped."""
        skipped = 0
        for ch in text.replace("\r\n", "\n"):
            if ch not in KEYMAP:
                skipped += 1
                continue
            code, shift = KEYMAP[ch]
            reports = [[(EV_KEY, KEY_SHIFT, 1)]] if shift else []
            reports += [[(EV_KEY, code, 1)], [(EV_KEY, code, 0)]]
            if shift:
                reports.append([(EV_KEY, KEY_SHIFT, 0)])
            self._send(reports)
            time.sleep(0.006)  # some games drop keys that come faster than a person types
        return skipped


PC_INPUT = VirtualInput()
atexit.register(PC_INPUT.close)
_pointer_lock = threading.Lock()
_pointer_home = {"pos": None}  # where the pointer was on the desk before the PC tab took it


def monitors():
    ok, out = run(["hyprctl", "monitors", "-j"])
    try:
        return json.loads(out) if ok else []
    except ValueError:
        return []


def tv_screen():
    """The screen the TV shows: a stream's virtual screen, else the TV itself over the cable."""
    mons = monitors()
    return (next((m for m in mons if m.get("name") == STREAM_SCREEN), None)
            or next((m for m in mons if m.get("description", "").startswith(TV_DESC)), None))


def _logical_box(m):
    scale = m.get("scale") or 1
    w, h = m.get("width", 0) / scale, m.get("height", 0) / scale
    if m.get("transform", 0) % 2:
        w, h = h, w
    return m.get("x", 0), m.get("y", 0), w, h


def cursor_pos():
    ok, out = run(["hyprctl", "cursorpos", "-j"])
    try:
        pos = json.loads(out) if ok else None
        return (float(pos["x"]), float(pos["y"])) if pos else None
    except (ValueError, KeyError, TypeError):
        return None


def move_cursor(x, y):
    run(["hyprctl", "dispatch", f"hl.dsp.cursor.move({{ x = {int(x)}, y = {int(y)} }})"])


def pointer_to_tv(on):
    """The PC tab moves the pointer onto whatever the TV shows, and back where it was after."""
    with _pointer_lock:
        screen = tv_screen()
        pos = cursor_pos()
        box = _logical_box(screen) if screen else None
        inside = bool(box and pos and box[0] <= pos[0] < box[0] + box[2] and box[1] <= pos[1] < box[1] + box[3])
        if on:
            if not box:
                return {"screen": "desk"}
            if not inside:
                _pointer_home["pos"] = pos
                move_cursor(box[0] + box[2] / 2, box[1] + box[3] / 2)
            return {"screen": "tv"}
        PC_INPUT.release()
        home, _pointer_home["pos"] = _pointer_home["pos"], None
        if home and (inside or not box):
            move_cursor(*home)
        return {"screen": "desk"}


# --- PC live screen (grim over Wayland screencopy) ---------------------------------------
# Streams the selected Hyprland monitor over a single WebSocket (/api/pc/ws) or legacy
# MJPEG (/api/pc/screen/stream) while a phone is watching, and stops capturing as soon as
# the last viewer disconnects. Static frames are deduplicated so an idle screen uses almost
# no bandwidth.
SCREEN_FPS_ACTIVE = 22.0
SCREEN_FPS_IDLE = 4.0
SCREEN_IDLE_AFTER = 1.5
SCREEN_KEEPALIVE = 1.5
SCREEN_QUALITY_SD = 62
SCREEN_QUALITY_HD = 84
MAX_SCREEN_VIEWERS = 8

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_MAX_MSG = 16384
WS_PING_INTERVAL = 5.0
WS_PONG_TIMEOUT = 15.0
WS_MAX_IN_FLIGHT = 2
WS_ACK_TIMEOUT = 1.5


def _monitor_label(m):
    if m.get("description", "").startswith(TV_DESC):
        return "TV"
    if m.get("name") == STREAM_SCREEN:
        return "Stream"
    return str(m.get("name") or "")


def _find_monitor(name=None, mons=None):
    mons = monitors() if mons is None else mons
    enabled = [m for m in mons if not m.get("disabled") and m.get("name")]
    if name:
        return next((m for m in enabled if m.get("name") == name), None)
    pos = cursor_pos()
    if pos:
        for m in enabled:
            bx, by, bw, bh = _logical_box(m)
            if bx <= pos[0] < bx + bw and by <= pos[1] < by + bh:
                return m
    return next((m for m in enabled if m.get("focused")), enabled[0] if enabled else None)


def pc_monitors():
    enabled = [m for m in monitors() if not m.get("disabled") and m.get("name")]
    enabled.sort(key=lambda m: (m.get("x", 0), m.get("y", 0), m.get("name", "")))
    active = _find_monitor(None, enabled)
    items = []
    for m in enabled:
        bx, by, bw, bh = _logical_box(m)
        items.append({
            "name": m["name"],
            "label": _monitor_label(m),
            "model": str(m.get("model") or ""),
            "width": int(round(bw)),
            "height": int(round(bh)),
            "x": int(round(bx)),
            "y": int(round(by)),
            "focused": bool(m.get("focused")),
            "tv": bool(m.get("description", "").startswith(TV_DESC)),
            "stream": m.get("name") == STREAM_SCREEN,
        })
    return {"monitors": items, "active": active["name"] if active else "",
            "available": bool(shutil.which("grim"))}


def capture_screen(monitor_name, hd=False):
    """Capture one JPEG frame of a validated Hyprland monitor via grim (including cursor)."""
    if not shutil.which("grim"):
        raise RuntimeError("grim is not installed on the PC")
    quality = str(SCREEN_QUALITY_HD if hd else SCREEN_QUALITY_SD)
    try:
        res = subprocess.run(
            ["grim", "-c", "-o", monitor_name, "-t", "jpeg", "-s", "1.0", "-q", quality, "-"],
            capture_output=True, timeout=3,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"screen capture failed ({e})") from None
    if res.returncode != 0 or not res.stdout:
        err = res.stderr.decode("utf-8", "replace").strip() if res.stderr else ""
        raise RuntimeError(err or "screen capture failed")
    return res.stdout


def _client_closed(conn):
    try:
        ready, _, _ = select.select([conn], [], [], 0)
        if not ready:
            return False
        return conn.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


class ScreenHub:
    """Shares one grim capture loop per (monitor, quality) across viewers; idle = 0 CPU."""

    def __init__(self):
        self.lock = threading.Lock()
        self.channels = {}
        self.total_viewers = 0

    def _new_channel(self):
        now = time.monotonic()
        return {
            "cond": threading.Condition(),
            "viewers": 0,
            "running": False,
            "frame": b"",
            "seq": 0,
            "error": "",
            "changed_at": now,
            "poked_at": now,
        }

    def subscribe(self, monitor_name, hd=False):
        return self.switch(None, monitor_name, hd=hd)

    def switch(self, old_key, monitor_name, hd=False):
        """Atomically move one viewer from old_key (or None) to (monitor_name, hd)."""
        new_key = (monitor_name, bool(hd))
        old_ch = None
        start = False
        with self.lock:
            if old_key is not None and old_key == new_key:
                ch = self.channels.get(new_key)
                if ch is not None:
                    start = not ch["running"]
                    if start:
                        ch["running"] = True
                        ch["error"] = ""
                        ch["frame"] = b""
                    else:
                        ch["poked_at"] = time.monotonic()
                else:
                    # Channel was removed unexpectedly; fall through to re-attach cleanly.
                    old_key = None
            else:
                ch = None
            if ch is None:
                if old_key is None and self.total_viewers >= MAX_SCREEN_VIEWERS:
                    raise RuntimeError("too many screens open at once")
                if old_key is not None:
                    old_ch = self.channels.get(old_key)
                    if old_ch is not None:
                        old_ch["viewers"] = max(0, old_ch["viewers"] - 1)
                    self.total_viewers = max(0, self.total_viewers - 1)
                ch = self.channels.get(new_key)
                if ch is None:
                    ch = self._new_channel()
                    self.channels[new_key] = ch
                self.total_viewers += 1
                ch["viewers"] += 1
                start = not ch["running"]
                if start:
                    ch["running"] = True
                    ch["error"] = ""
                    ch["frame"] = b""
                else:
                    ch["poked_at"] = time.monotonic()
        if old_ch is not None:
            with old_ch["cond"]:
                old_ch["cond"].notify_all()
        if start:
            threading.Thread(target=self._run, args=(new_key, ch), daemon=True).start()
        return new_key, ch

    def unsubscribe(self, key):
        if key is None:
            return
        ch = None
        with self.lock:
            self.total_viewers = max(0, self.total_viewers - 1)
            ch = self.channels.get(key)
            if ch is not None:
                ch["viewers"] = max(0, ch["viewers"] - 1)
        if ch is not None:
            with ch["cond"]:
                ch["cond"].notify_all()

    def poke(self):
        """Wake active capture loops immediately after mouse/keyboard input."""
        now = time.monotonic()
        with self.lock:
            channels = list(self.channels.values())
        for ch in channels:
            with ch["cond"]:
                ch["poked_at"] = now
                ch["cond"].notify_all()

    def _run(self, key, ch):
        monitor_name, hd = key
        fails = 0
        try:
            while True:
                with self.lock:
                    if ch["viewers"] <= 0:
                        ch["running"] = False
                        if self.channels.get(key) is ch:
                            self.channels.pop(key, None)
                        return
                t0 = time.monotonic()
                try:
                    frame = capture_screen(monitor_name, hd=hd)
                    fails = 0
                    with ch["cond"]:
                        if frame != ch["frame"]:
                            ch["frame"] = frame
                            ch["seq"] += 1
                            ch["changed_at"] = time.monotonic()
                            ch["error"] = ""
                            ch["cond"].notify_all()
                        elif ch["error"]:
                            ch["error"] = ""
                            ch["cond"].notify_all()
                except RuntimeError as e:
                    fails += 1
                    with ch["cond"]:
                        ch["error"] = str(e)
                        ch["seq"] += 1
                        ch["cond"].notify_all()
                    if fails >= 3:
                        with self.lock:
                            ch["running"] = False
                            if ch["viewers"] <= 0 and self.channels.get(key) is ch:
                                self.channels.pop(key, None)
                        return
                    with ch["cond"]:
                        ch["cond"].wait(0.4)
                    continue
                now = time.monotonic()
                with ch["cond"]:
                    active = (now - ch["changed_at"] < SCREEN_IDLE_AFTER
                              or now - ch["poked_at"] < SCREEN_IDLE_AFTER)
                    target = 1.0 / (SCREEN_FPS_ACTIVE if active else SCREEN_FPS_IDLE)
                    wait = max(0.0, target - (now - t0))
                    if wait > 0:
                        ch["cond"].wait(wait)
        finally:
            with self.lock:
                ch["running"] = False
                if ch["viewers"] <= 0 and self.channels.get(key) is ch:
                    self.channels.pop(key, None)
            with ch["cond"]:
                ch["cond"].notify_all()


SCREEN_HUB = ScreenHub()


# --- Minimal RFC 6455 WebSocket helpers (stdlib only) ------------------------------------

def _ws_recv_exact(conn, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise EOFError("websocket closed")
        buf.extend(chunk)
    return bytes(buf)


def _ws_read_frame(conn):
    b1, b2 = _ws_recv_exact(conn, 2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    if not (b2 & 0x80):
        raise ValueError("client websocket frame must be masked")
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _ws_recv_exact(conn, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _ws_recv_exact(conn, 8))[0]
    if length > WS_MAX_MSG:
        raise ValueError("websocket message too large")
    mask = _ws_recv_exact(conn, 4)
    raw = _ws_recv_exact(conn, length) if length else b""
    if raw:
        data = bytes(b ^ mask[i & 3] for i, b in enumerate(raw))
    else:
        data = b""
    return fin, opcode, data


def _ws_send_frame(conn, lock, opcode, payload=b""):
    n = len(payload)
    if n < 126:
        hdr = bytes([0x80 | opcode, n])
    elif n < 65536:
        hdr = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        hdr = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    with lock:
        conn.sendall(hdr + payload)


def _ws_send_json(conn, lock, obj):
    _ws_send_frame(conn, lock, 0x1, json.dumps(obj, separators=(",", ":")).encode("utf-8"))


def _ws_send_binary(conn, lock, data):
    _ws_send_frame(conn, lock, 0x2, data)


def _unit_coord(data, key):
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{key} must be a number")
    return max(0.0, min(1.0, float(value)))


def pc_point(monitor_name, x, y, button=None, action="click"):
    if not isinstance(monitor_name, str) or not monitor_name:
        raise ValueError("monitor is required")
    mon = _find_monitor(monitor_name)
    if not mon:
        raise ValueError("monitor not found")
    bx, by, bw, bh = _logical_box(mon)
    tx = bx + x * max(bw - 1, 0)
    ty = by + y * max(bh - 1, 0)
    move_cursor(tx, ty)
    if button is not None:
        if button not in PC_BUTTONS or action not in ("click", "down", "up"):
            raise ValueError("unknown mouse button")
        time.sleep(0.015)
        PC_INPUT.button(button, action)
    SCREEN_HUB.poke()
    return {"x": int(round(tx)), "y": int(round(ty)), "monitor": mon["name"]}


def pc_focus_monitor(monitor_name):
    if not isinstance(monitor_name, str) or not monitor_name:
        raise ValueError("monitor is required")
    mon = _find_monitor(monitor_name)
    if not mon:
        raise ValueError("monitor not found")
    bx, by, bw, bh = _logical_box(mon)
    pos = cursor_pos()
    inside = bool(pos and bx <= pos[0] < bx + bw and by <= pos[1] < by + bh)
    if not inside:
        move_cursor(bx + bw / 2, by + bh / 2)
    SCREEN_HUB.poke()
    return {"monitor": mon["name"], "label": _monitor_label(mon)}


def _clamped(data, key, limit):
    value = data.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{key} must be a number")
    return max(-limit, min(limit, int(round(value))))


def pc_route(path, data):
    if path == "/api/pc/move":
        PC_INPUT.move(_clamped(data, "dx", 4000), _clamped(data, "dy", 4000),
                      _clamped(data, "wheel", 12000), _clamped(data, "hwheel", 12000))
        SCREEN_HUB.poke()
        return {}
    if path == "/api/pc/button":
        button, action = data.get("button"), data.get("action", "click")
        if button not in PC_BUTTONS or action not in ("click", "down", "up"):
            raise ValueError("unknown mouse button")
        PC_INPUT.button(button, action)
        SCREEN_HUB.poke()
        return {}
    if path == "/api/pc/key":
        key = data.get("key")
        mods = data.get("mods") or []
        if not isinstance(mods, list) or len(mods) > 4 or not all(isinstance(m, str) and m in PC_MODS for m in mods):
            raise ValueError("unknown modifier")
        valid_char = bool(mods) and isinstance(key, str) and len(key) == 1 and key in KEYMAP
        if not (isinstance(key, str) and (key in PC_KEYS or valid_char)):
            raise ValueError("unknown key")
        PC_INPUT.key(key, mods)
        SCREEN_HUB.poke()
        return {}
    if path == "/api/pc/text":
        text = data.get("text")
        if not isinstance(text, str) or not 0 < len(text) <= TEXT_MAX:
            raise ValueError(f"text is 1 to {TEXT_MAX} characters")
        skipped = PC_INPUT.text(text)
        SCREEN_HUB.poke()
        return {"skipped": skipped}
    if path == "/api/pc/point":
        button = data.get("button")
        action = data.get("action", "click")
        return pc_point(data.get("monitor"), _unit_coord(data, "x"), _unit_coord(data, "y"), button, action)
    if path == "/api/pc/focus":
        return pc_focus_monitor(data.get("monitor"))
    if path == "/api/pc/pointer":
        res = pointer_to_tv(bool(data.get("tv")))
        SCREEN_HUB.poke()
        return res
    return None


# --- Puffco Peak, through the QuickPuff daemon ------------------------------------------
# One short connection per question to QuickPuff's socket (newline-delimited JSON).
# The user's rule: the phone may never start a heat cycle. So couchd knows a fixed
# list of daemon commands (status, profile, stop, and the Lights tab's), every route
# below names its command itself, and nothing from the phone ever becomes a command
# name. None of them heats the Peak.
PEAK_SOCKET = os.environ.get("QUICKPUFF_SOCKET") or os.path.join(RUNTIME, "quickpuff.sock")
PEAK_READ_TIMEOUT = 5.0
PEAK_WRITE_TIMEOUT = 10.0
PEAK_COMMANDS = {
    "status": "read",
    "set_profile": "write",
    "stop_heat": "write",
    # QuickPuff's Lights tab
    "start_lantern": "write",
    "stop_lantern": "write",
    "set_brightness": "write",
    "set_stealth": "write",
    "set_lantern_timeout": "write",
    "set_profile_color": "write",
    "set_profile_cycle": "write",
    "apply_saved_light": "write",
    "set_theme_light": "write",
    "set_music_light": "write",
    "set_visualizer": "write",
}
PEAK_MAX_LINE = 1 << 20  # a status line is several KB
PEAK_MAX_READ = 8 << 20  # pushed status events included
PEAK_PROFILES = 4
PEAK_PREHEAT, PEAK_READY, PEAK_COOLING = 7, 8, 9  # QuickPuff's operating_state_id
PEAK_HEATING = {PEAK_PREHEAT, PEAK_READY}
# Lights, as QuickPuff's panel offers them.
PEAK_HEX = re.compile(r"#[0-9a-fA-F]{6}")
PEAK_LIGHT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
PEAK_STYLES = ("fade", "spin", "breathe", "disco", "split", "fill", "lava", "confetti")
PEAK_PROXY_STYLES = ("fade", "spin", "disco", "split", "fill")  # no particle engine on the Proxy
PEAK_CYCLE_COLORS = 6
PEAK_LANTERN_STOPS = (60, 300, 600, 900, 1800, 3600, 7200, 14400, 28800)
PEAK_DEFAULT_BRIGHTNESS = 80  # what the panel shows when the Peak hasn't said


class PeakError(RuntimeError):
    """QuickPuff answered badly, late, or with an error."""


class PeakOffline(PeakError):
    """No QuickPuff daemon on the socket."""


def peak_request(cmd, args=None):
    """Send one allowed command to the QuickPuff daemon and return its result."""
    if cmd not in PEAK_COMMANDS:
        raise ValueError("Couch Command doesn't send that to the Peak")
    timeout = PEAK_READ_TIMEOUT if PEAK_COMMANDS[cmd] == "read" else PEAK_WRITE_TIMEOUT
    request = (json.dumps({"id": 1, "cmd": cmd, "args": dict(args or {})}) + "\n").encode()
    deadline = time.monotonic() + timeout
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        try:
            sock.connect(PEAK_SOCKET)
        except (FileNotFoundError, ConnectionRefusedError, NotADirectoryError):
            raise PeakOffline("QuickPuff isn't running") from None
        # Only this user's own daemon, as the kernel vouches for it.
        uid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]
        if uid != os.getuid():
            raise PeakError("the QuickPuff socket belongs to another user")
        sock.sendall(request)
        buf, seen = b"", 0
        while True:
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if len(line) > PEAK_MAX_LINE:
                    raise PeakError("QuickPuff's answer was too big")
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line)
                except (ValueError, RecursionError):
                    raise PeakError("QuickPuff sent a garbled answer") from None
                if not isinstance(msg, dict):
                    raise PeakError("QuickPuff sent a garbled answer")
                if "event" in msg or msg.get("id") not in (None, 1):
                    continue  # a status the daemon pushes to every client
                if msg.get("ok") is not True:
                    raise PeakError(str(msg.get("error") or "QuickPuff said no")[:200])
                return msg.get("result")
            if len(buf) > PEAK_MAX_LINE:
                raise PeakError("QuickPuff's answer was too big")
            left = deadline - time.monotonic()
            if left <= 0:
                raise PeakError("QuickPuff didn't answer in time")
            sock.settimeout(left)
            chunk = sock.recv(65536)
            if not chunk:
                raise PeakError("QuickPuff hung up without answering")
            seen += len(chunk)
            if seen > PEAK_MAX_READ:
                raise PeakError("QuickPuff sent too much")
            buf += chunk
    except TimeoutError:
        raise PeakError("QuickPuff didn't answer in time") from None
    except PeakError:
        raise
    except OSError as e:
        raise PeakError(f"couldn't reach QuickPuff: {e.strerror or e.__class__.__name__}") from None
    finally:
        sock.close()


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _whole(value, lo, hi):
    n = _num(value)
    return int(round(n)) if n is not None and lo <= n <= hi else None


def _text(value, limit):
    return "".join(ch for ch in value if ch.isprintable())[:limit].strip() if isinstance(value, str) else ""


def _colors(value, limit):
    if not isinstance(value, list):
        return []
    return [c.lower() for c in value[:32] if isinstance(c, str) and PEAK_HEX.fullmatch(c)][:limit]


def _light_id(value):
    return value if isinstance(value, str) and PEAK_LIGHT_ID.fullmatch(value) else None


_STYLE_RE = re.compile(r"[a-z_]{1,24}")


def _style(value):
    return value if isinstance(value, str) and _STYLE_RE.fullmatch(value) else ""


def _cycle_view(c):
    """A profile's colour cycle, or None while it wears a steady colour."""
    if not isinstance(c, dict):
        return None
    tempo = _num(c.get("tempo"))
    return {
        "style": _style(c.get("style")),
        "colors": _colors(c.get("colors"), PEAK_CYCLE_COLORS),
        "tempo": round(min(1.0, max(0.1, tempo)), 2) if tempo is not None else 0.5,
        "inhale": c.get("inhale") is True,
    }


def _saved_lights_view(value):
    out, seen = [], set()
    for x in value[:100] if isinstance(value, list) else []:
        ident = _light_id(x.get("id")) if isinstance(x, dict) else None
        if ident and ident not in seen:
            seen.add(ident)
            out.append({"id": ident, "name": _text(x.get("name"), 40) or "Light",
                        "style": _style(x.get("style")), "colors": _colors(x.get("colors"), 8)})
    return out


def peak_view(st):
    """The QuickPuff status trimmed to what the phone's card shows, in the user's units."""
    if not isinstance(st, dict):
        raise PeakError("QuickPuff sent a garbled status")
    ui = st.get("ui") if isinstance(st.get("ui"), dict) else {}
    units = "C" if ui.get("units") == "C" else "F"
    temp_key = "temp_c" if units == "C" else "temp_f"
    state_id = _whole(st.get("operating_state_id"), 0, 255)
    left = total = None
    if state_id in PEAK_HEATING:
        elapsed, total = _num(st.get("state_elapsed_s")), _num(st.get("state_total_s"))
        if elapsed is not None and total and total > 0:
            left = round(max(0.0, total - elapsed), 1)
        else:
            total = None
    profiles = []
    for p in st.get("profiles") if isinstance(st.get("profiles"), list) else []:
        index = _whole(p.get("index"), 0, PEAK_PROFILES - 1) if isinstance(p, dict) else None
        if index is None or any(q["index"] == index for q in profiles):
            continue
        color = p.get("color")
        profiles.append({
            "index": index,
            "name": _text(p.get("name"), 32) or f"Profile {index + 1}",
            "temp": _whole(p.get(temp_key), -100, 2000),
            "time": _whole(p.get("time"), 0, 3600),
            "color": color.lower() if isinstance(color, str) and PEAK_HEX.fullmatch(color) else None,
            "cycle": _cycle_view(p.get("cycle")),
            "lightId": _light_id(p.get("light_id")),
        })
    profiles.sort(key=lambda q: q["index"])
    charge = st.get("charge_source")
    demo = st.get("demo")
    leds = st.get("brightness") if isinstance(st.get("brightness"), dict) else {}
    brightness = _whole(leds.get("base"), 0, 255)
    return {
        "running": True,
        "connected": st.get("connected") is True,
        "name": _text(st.get("device_name"), 32),
        "family": "proxy" if st.get("family") == "proxy" else "peak",
        "state": _text(st.get("operating_state"), 24),
        "stateId": state_id,
        "temp": _whole(st.get("heater_temp_c" if units == "C" else "heater_temp_f"), -100, 2000),
        "units": units,
        "left": left,
        "total": round(total, 1) if left is not None else None,
        "battery": _whole(st.get("battery"), 0, 100),
        "charging": isinstance(charge, str) and charge not in ("", "Unplugged"),
        "profile": _whole(st.get("current_profile"), 0, PEAK_PROFILES - 1),
        "profiles": profiles,
        "resting": st.get("resting") is True,
        "handedOff": st.get("handed_off") is True,
        "cleanDue": st.get("clean_due") is True,
        "demo": isinstance(demo, dict) and demo.get("active") is True,
        # Lights
        "lantern": st.get("lantern") is True,
        "brightness": PEAK_DEFAULT_BRIGHTNESS if brightness is None else brightness,
        "stealth": st.get("stealth") is True,
        "lanternTimeout": _whole(st.get("lantern_timeout"), 1, 86400),
        "themeLight": st.get("theme_light") is True,
        "musicLight": st.get("music_light") is True,
        "visualizer": st.get("visualizer") is True,
        "savedLights": _saved_lights_view(st.get("saved_lights")),
    }


def peak_card():
    """GET /api/peak: always an answer the card can draw, never an error storm."""
    try:
        return peak_view(peak_request("status"))
    except PeakOffline as e:
        return {"running": False, "connected": False, "error": str(e)}
    except PeakError as e:
        return {"running": True, "connected": False, "error": str(e)}


def peak_set_profile(index):
    if type(index) is not int or not 0 <= index < PEAK_PROFILES:
        raise ValueError(f"profile is 0 to {PEAK_PROFILES - 1}")
    # Like QuickPuff's own scroll-to-switch: a running cycle keeps its heat.
    st = peak_request("status")
    if not isinstance(st, dict):
        raise PeakError("QuickPuff sent a garbled status")
    if st.get("operating_state_id") in (PEAK_PREHEAT, PEAK_READY, PEAK_COOLING):
        raise PeakError("can't switch profiles while the Peak is heating")
    peak_request("set_profile", {"index": index})


def peak_stop():
    # Never gated on the last status: a stop must go through even if that was stale.
    peak_request("stop_heat")


# --- Peak lights (QuickPuff's Lights tab) -------------------------------------------------
# Every value is checked here before anything reaches the socket. Light changes are
# fine mid-session: the Peak glows while it heats, and QuickPuff's panel allows them.

def _want_bool(data, key):
    value = data.get(key)
    if type(value) is not bool:
        raise ValueError(f"{key} must be true or false")
    return value


def _want_index(data):
    index = data.get("index")
    if type(index) is not int or not 0 <= index < PEAK_PROFILES:
        raise ValueError(f"profile is 0 to {PEAK_PROFILES - 1}")
    return index


def _want_hex(value):
    if not isinstance(value, str) or not PEAK_HEX.fullmatch(value):
        raise ValueError("colours are #rrggbb")
    return value.lower()


def _peak_status():
    st = peak_request("status")
    if not isinstance(st, dict):
        raise PeakError("QuickPuff sent a garbled status")
    return st


def peak_cycle(data):
    index = _want_index(data)
    style = data.get("style")
    if style not in PEAK_STYLES:
        raise ValueError("unknown cycle style")
    colors = data.get("colors")
    if not isinstance(colors, list) or not 1 <= len(colors) <= PEAK_CYCLE_COLORS:
        raise ValueError(f"a cycle takes 1 to {PEAK_CYCLE_COLORS} colours")
    colors = [_want_hex(c) for c in colors]
    tempo = data.get("tempo")
    if isinstance(tempo, bool) or not isinstance(tempo, (int, float)) or not math.isfinite(tempo):
        raise ValueError("tempo is a number")
    tempo = round(min(1.0, max(0.1, float(tempo))), 2)
    inhale = _want_bool(data, "inhale")
    if style not in PEAK_PROXY_STYLES and _peak_status().get("family") == "proxy":
        raise ValueError(f"the Proxy can't play {style}")
    peak_request("set_profile_cycle", {"index": index, "style": style, "colors": colors,
                                       "tempo": tempo, "inhale": inhale})
    return {"style": style, "colors": colors, "tempo": tempo, "inhale": inhale}


def peak_saved_light(data):
    index = _want_index(data)
    ident = data.get("id")
    if _light_id(ident) is None:
        raise ValueError("bad saved light")
    # Only a light QuickPuff lists for this Peak right now; the id sent on is its own.
    saved = _saved_lights_view(_peak_status().get("saved_lights"))
    entry = next((x for x in saved if x["id"] == ident), None)
    if entry is None:
        raise ValueError("no such saved light")
    peak_request("apply_saved_light", {"id": entry["id"], "index": index})
    return {"lightId": entry["id"]}


# Toggles that take {"on": bool}: route -> the one command it sends.
PEAK_SWITCHES = {
    "/api/peak/stealth": "set_stealth",
    "/api/peak/theme-light": "set_theme_light",
    "/api/peak/music-light": "set_music_light",
    "/api/peak/visualizer": "set_visualizer",
}


def peak_route(path, data):
    """POST /api/peak/...: one route per action. None for anything else."""
    if path == "/api/peak/profile":
        peak_set_profile(data.get("index"))
        return {"profile": data["index"]}
    if path == "/api/peak/stop":
        peak_stop()
        return {}
    if path == "/api/peak/lantern":
        on = _want_bool(data, "on")
        peak_request("start_lantern" if on else "stop_lantern")
        return {"lantern": on}
    if path in PEAK_SWITCHES:
        on = _want_bool(data, "on")
        peak_request(PEAK_SWITCHES[path], {"enable": on})
        return {"on": on}
    if path == "/api/peak/brightness":
        level = data.get("level")
        if type(level) is not int or not 0 <= level <= 255:
            raise ValueError("brightness is 0 to 255")
        peak_request("set_brightness", {"level": level})
        return {"brightness": level}
    if path == "/api/peak/lantern-timeout":
        seconds = data.get("seconds")
        if type(seconds) is not int or seconds not in PEAK_LANTERN_STOPS:
            raise ValueError("not one of the lantern timeouts")
        peak_request("set_lantern_timeout", {"seconds": seconds})
        return {"lanternTimeout": seconds}
    if path == "/api/peak/color":
        index, hex_color = _want_index(data), _want_hex(data.get("hex"))
        peak_request("set_profile_color", {"index": index, "hex": hex_color})
        return {"color": hex_color}
    if path == "/api/peak/cycle":
        return peak_cycle(data)
    if path == "/api/peak/light":
        return peak_saved_light(data)
    return None


# --- bedroom: the onn. 4K box on the Roku TV -----------------------------------------------
#
# The onn is a Google TV box like the living-room Streamer, so it is driven by the TV Remote
# plugin's own bridge scripts (atv.py: remote protocol, adb.py: apps and typing), pointed at a
# state folder of ours so its pairing never mixes with the Streamer's. The bar plugin knows
# nothing about the onn; Couch Command is its only remote. Google TV boxes take one remote
# connection at a time, so ours opens when a phone looks at the bedroom and closes after
# BEDROOM_IDLE seconds without one, leaving the box free for the Google TV phone app.
#
# The Roku TV answers Roku's External Control Protocol (ECP) on port 8060. In its "Limited"
# network mode (Settings > System > Advanced system settings > Control by mobile apps) it
# still says whether it is on and what it shows, but refuses key presses (403). Then power
# and volume go through the onn over HDMI-CEC: waking it wakes the TV, its sleep turns the
# TV off, and its volume keys become <User Control Pressed> volume messages to the TV (the
# onn's CEC volume control was switched on for this on 2026-11-16; the TV acknowledges
# them). With Network access on Default the TV's power, volume and inputs are pressed
# directly instead.

BRIDGE = os.path.join(HOME, ".config/omarchy/plugins/auxxed.tvremote/bridge")
BEDROOM_HOME = os.path.join(STATE_DIR, "bedroom")         # the bridge's XDG_STATE_HOME
BEDROOM_STATE = os.path.join(BEDROOM_HOME, "auxxed.tvremote")
BEDROOM_IDLE = 600
# The living-room Streamer's pairing, as the bar plugin keeps it (only its address is read).
STREAMER_STATE = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.join(HOME, ".local/state"),
                              "auxxed.tvremote")
ADB_CANDIDATES = ("/usr/bin/adb", os.path.join(HOME, ".local/share/android/platform-tools/adb"))
ONN_KEYS = {
    "up": "DPAD_UP", "down": "DPAD_DOWN", "left": "DPAD_LEFT", "right": "DPAD_RIGHT",
    "ok": "DPAD_CENTER", "back": "BACK", "home": "HOME", "settings": "SETTINGS",
    "playpause": "MEDIA_PLAY_PAUSE", "next": "MEDIA_NEXT", "previous": "MEDIA_PREVIOUS",
}
# Transport keys go to the playing app's media session (adb), like the plugin does for
# the Streamer: some apps (SmartTube) ignore the remote protocol's media keys.
ONN_MEDIA = {"playpause": "play-pause", "next": "next", "previous": "previous"}
ONN_VOLUME = {"up": "VOLUME_UP", "down": "VOLUME_DOWN", "mute": "VOLUME_MUTE"}
ROKU_PORT = 8060
ROKU_VOLUME = {"up": "VolumeUp", "down": "VolumeDown", "mute": "VolumeMute"}
# Launcher packages the box reports as its foreground app, and their names for people.
KNOWN_APPS = {
    "com.google.android.apps.tv.launcherx": "Home", "com.google.android.tvlauncher": "Home",
    "com.spocky.projengmenu": "Projectivy", "com.android.vending": "Play Store",
    "com.android.tv.settings": "Settings", "com.google.android.katniss": "Google Assistant",
    "com.google.android.youtube.tv": "YouTube", "com.google.android.youtube.tvmusic": "YouTube Music",
    "com.google.android.videos": "Google TV", "com.google.android.apps.youtube.kids": "YouTube Kids",
    "com.netflix.ninja": "Netflix", "com.amazon.amazonvideo.livingroom": "Prime Video",
    "com.disney.disneyplus": "Disney+", "com.wbd.stream": "Max", "com.hulu.livingroomplus": "Hulu",
    "com.plexapp.android": "Plex", "com.spotify.tv.android": "Spotify", "tv.pluto.android": "Pluto TV",
    "com.apple.atve.androidtv.appletv": "Apple TV", "com.peacocktv.peacockandroid": "Peacock",
    "com.cbs.ott": "Paramount+", "com.google.android.play.games": "Play Games",
    "org.smarttube.stable": "SmartTube", "com.stremio.one": "Stremio",
    "com.esaba.downloader": "Downloader", "org.localsend.localsend_app": "LocalSend",
    "com.nuvio.tv": "Nuvio",
}
# Launchers, launcher plugins and helpers: on the box, but nothing to open from the couch.
HIDDEN_APPS = re.compile(r"^(com\.android\.tv\.settings|com\.google\.android\.(apps\.tv\.launcherx|tvlauncher|katniss"
                         r"|play\.games)|com\.spocky\.projengmenu|tv\.projectivy\..*|dev\.projectivy\..*"
                         r"|flar2\..*)$")

GENERIC = {"com", "org", "net", "tv", "dev", "io", "ch", "app", "apps", "android", "google",
           "stable", "one", "mobile", "atv", "androidtv", "ott"}


def app_name(pkg):
    """A package's name for people: known ones, else its brand segment."""
    pkg = str(pkg or "")
    if pkg in KNOWN_APPS:
        return KNOWN_APPS[pkg]
    for part in pkg.split("."):
        if part and part.lower() not in GENERIC:
            return part[:1].upper() + part[1:]
    return pkg


def bridge_env():
    return {**os.environ, "XDG_STATE_HOME": BEDROOM_HOME}


def saved_host(state_dir):
    """A Google TV box's address from a TV Remote plugin state folder, "" if not paired."""
    try:
        with open(os.path.join(state_dir, "atv.json")) as f:
            host = json.load(f).get("host", "")
    except (OSError, ValueError, AttributeError):
        return ""
    return host if isinstance(host, str) and re.fullmatch(r"[0-9.]{7,15}", host) else ""


def onn_host():
    return saved_host(BEDROOM_STATE)


def streamer_host():
    return saved_host(STREAMER_STATE)


def onn_paired():
    return bool(onn_host()) and os.path.exists(os.path.join(BEDROOM_STATE, "atv-cert.pem"))


class Onn:
    """The onn's remote-protocol connection: atv.py serve, opened on demand."""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.state = {}
        self.connected = False
        self.error = ""
        self.touched = 0.0
        self.reaper = None

    def ensure(self):
        with self.lock:
            self.touched = time.monotonic()
            if self.proc and self.proc.poll() is None:
                return
            if not onn_paired():
                raise RuntimeError("the bedroom onn isn't paired yet")
            self.state, self.connected, self.error = {}, False, ""
            self.proc = subprocess.Popen(
                [sys.executable, "-I", os.path.join(BRIDGE, "atv.py"), "serve"], env=bridge_env(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, bufsize=1, start_new_session=True)
            threading.Thread(target=self.read, args=(self.proc,), daemon=True).start()
            if not self.reaper:
                self.reaper = threading.Thread(target=self.reap, daemon=True)
                self.reaper.start()

    def read(self, proc):
        try:
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                with self.lock:
                    if proc is not self.proc:
                        continue  # stopped: read on to the end so the pipe closes cleanly
                    if ev.get("event") == "state":
                        self.connected = bool(ev.get("connected"))
                        self.error = str(ev.get("error") or "")[:160]
                        for k in ("on", "app", "volume", "max", "muted", "model"):
                            if k in ev:
                                self.state[k] = ev[k]
                    elif ev.get("event") == "result" and not ev.get("ok"):
                        self.error = str(ev.get("error") or "")[:160]
        finally:
            proc.stdout.close()
            with self.lock:
                if proc is self.proc:
                    self.connected = False  # the bridge ended on its own; the next look restarts it

    def reap(self):
        while True:
            time.sleep(30)
            with self.lock:
                if self.proc and time.monotonic() - self.touched > BEDROOM_IDLE:
                    self.stop_locked()

    def stop_locked(self):
        proc, self.proc = self.proc, None
        self.connected = False
        if not proc:
            return
        try:
            proc.stdin.write('{"op":"quit"}\n')
            proc.stdin.flush()
            proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def send(self, obj):
        self.ensure()
        with self.lock:
            try:
                self.proc.stdin.write(json.dumps(obj) + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError, AttributeError):
                self.stop_locked()
                raise RuntimeError("lost the bedroom onn, try again")

    def key(self, name, long=False):
        msg = {"op": "key", "key": name}
        if long:
            msg["long"] = True
        self.send(msg)

    def status(self):
        paired = onn_paired()
        if paired:
            try:
                self.ensure()
            except RuntimeError:
                pass
        with self.lock:
            app = str(self.state.get("app") or "")
            return {"paired": paired, "connected": self.connected, "on": self.state.get("on"),
                    "app": app, "appName": app_name(app) if app else "", "error": self.error,
                    "volume": self.state.get("volume"), "max": self.state.get("max"),
                    "muted": self.state.get("muted")}


ONN = Onn()


def onn_bridge(*args, timeout=12):
    """adb.py from the plugin, aimed at the onn. Returns its JSON answer."""
    ok, out = run_env([sys.executable, "-I", os.path.join(BRIDGE, "adb.py"), *args], bridge_env(), timeout)
    try:
        result = json.loads(out.splitlines()[-1]) if out else {}
    except ValueError:
        result = {}
    if not ok or not result.get("ok"):
        raise RuntimeError(result.get("error") or "the bedroom onn didn't answer")
    return result


def run_env(cmd, env, timeout=10):
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return res.returncode == 0, res.stdout.strip()


def adb_shell(host, name, *args, timeout=10):
    """A fixed adb shell command on a Google TV box (no phone text goes in here)."""
    adb = next((p for p in ADB_CANDIDATES if os.access(p, os.X_OK)), "")
    if not adb or not host:
        raise RuntimeError(f"the {name} isn't set up for adb")
    target = f"{host}:5555"
    ok, out = run([adb, "devices"])
    if not re.search(rf"^{re.escape(target)}\s+device$", out, re.M):
        if re.search(rf"^{re.escape(target)}\s+offline$", out, re.M):
            run([adb, "disconnect", target], timeout=4)
        run([adb, "connect", target], timeout=6)
    ok, out = run([adb, "-s", target, "shell", *args], timeout)
    if not ok:
        raise RuntimeError(f"the {name} didn't answer over adb")
    return out


def onn_shell(*args, timeout=10):
    return adb_shell(onn_host(), "bedroom onn", *args, timeout=timeout)


def find_remote():
    """Ring the Streamer's remote, like a short press of the button on the Streamer's back.
    That button is KEYCODE_PAIRING, which Google TV hands to its cast service: released
    quickly it starts Find my remote (the remote chimes over Bluetooth); held, it would pair
    a new remote instead. An injected key is always a quick press. Verified 2026-11-28."""
    adb_shell(streamer_host(), "Streamer", "input", "keyevent", "KEYCODE_PAIRING")


_fullscreen_lock = threading.Lock()
_fullscreen_gen = {}

BROWSER_STATE_CMD = (
    f"dumpsys activity {BROWSER_PKG} | grep -E "
    f"'ACTIVITY {re.escape(BROWSER_PKG)}|mResumed=|app:id/flVideoContainer|BrowseHereLoading|type=ime'; "
    "echo @@AUDIO@@; dumpsys audio | grep 'AudioPlaybackConfiguration piid'; true"
)
UI_DUMP_CMD = (
    "uiautomator dump /data/local/tmp/couch-ui.xml >/dev/null 2>&1 "
    "&& cat /data/local/tmp/couch-ui.xml; rm -f /data/local/tmp/couch-ui.xml; true"
)


def parse_browser_state(out):
    """Read BrowseHere's resumed activity, fullscreen container, spinner, IME, and media audio."""
    state = {"resumed": "", "uid": "", "fullscreen": False, "loading": False, "ime": False, "audio": False}
    if not out:
        return state
    act_out, _, audio_out = out.partition("@@AUDIO@@")
    blocks = re.split(rf"(?=ACTIVITY\s+{re.escape(BROWSER_PKG)}/)", act_out)
    for block in blocks:
        m = re.search(rf"ACTIVITY\s+{re.escape(BROWSER_PKG)}/\S*\.([A-Za-z0-9_$]+)\b[^\n]*\buid=(\d+)", block)
        if not m or "mResumed=true" not in block:
            continue
        state["resumed"] = m.group(1)
        state["uid"] = m.group(2)
        state["fullscreen"] = (
            state["resumed"] == "PlayWebVideoActivity"
            or bool(re.search(r"\{[0-9a-f]+\s+V\S*\s+[^\n]*app:id/flVideoContainer\b", block))
        )
        state["loading"] = bool(re.search(r"BrowseHereLoading\{[0-9a-f]+\s+V\S*", block))
        state["ime"] = bool(re.search(r"type=ime\b[^\n]*visible=true\b", block))
        break
    if state["uid"]:
        state["audio"] = bool(re.search(
            rf"u/pid:{re.escape(state['uid'])}/\d+\s+state:started\b[^\n]*usage=USAGE_MEDIA\b", audio_out
        ))
    return state


def parse_fullscreen_button(xml_text):
    """Center (x, y) of a visible Fullscreen button in a uiautomator XML dump, else None."""
    if not xml_text:
        return None
    start = xml_text.find("<hierarchy")
    end = xml_text.rfind("</hierarchy>")
    if start < 0 or end < start:
        return None
    try:
        root = ET.fromstring(xml_text[start:end + len("</hierarchy>")])
    except ET.ParseError:
        return None
    for node in root.iter("node"):
        text = node.attrib.get("text", "")
        desc = node.attrib.get("content-desc", "")
        if not (FULLSCREEN_LABEL.search(text) or FULLSCREEN_LABEL.search(desc)):
            continue
        if EXIT_FULLSCREEN_LABEL.search(text) or EXIT_FULLSCREEN_LABEL.search(desc):
            continue
        m = UI_BOUNDS.fullmatch(node.attrib.get("bounds", ""))
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        if x2 - x1 >= 10 and y2 - y1 >= 10:
            return ((x1 + x2) // 2, (y1 + y2) // 2)
    return None


def browser_state(host, name):
    try:
        return parse_browser_state(adb_shell(host, name, BROWSER_STATE_CMD, timeout=6))
    except RuntimeError:
        return None


def browser_fullscreen_button(host, name):
    try:
        return parse_fullscreen_button(adb_shell(host, name, UI_DUMP_CMD, timeout=5))
    except RuntimeError:
        return None


def _fullscreen_gen_current(host, gen):
    with _fullscreen_lock:
        return _fullscreen_gen.get(host) == gen


def _try_fullscreen(host, name, gen, post_wait):
    """Send KEYCODE_F (standard web video player shortcut) and fall back to tapping any
    visible Fullscreen button (e.g. BrowseHere's injected fullscreen helper)."""
    if not _fullscreen_gen_current(host, gen):
        return True
    try:
        adb_shell(host, name, "input", "keyevent", "KEYCODE_F", timeout=5)
    except RuntimeError:
        return False
    if post_wait > 0:
        time.sleep(post_wait)
    if not _fullscreen_gen_current(host, gen):
        return True
    st = browser_state(host, name)
    if st and st["fullscreen"]:
        return True
    if not st or st["resumed"] != "BrowsePageActivity" or st["ime"]:
        return False
    pos = browser_fullscreen_button(host, name)
    if not pos or not _fullscreen_gen_current(host, gen):
        return False
    try:
        adb_shell(host, name, "input", "tap", str(pos[0]), str(pos[1]), timeout=5)
    except RuntimeError:
        return False
    if post_wait > 0:
        time.sleep(post_wait)
    st = browser_state(host, name)
    return bool(st and st["fullscreen"])


def auto_fullscreen_browser(host, name, gen, *, initial_wait=2.0, poll_step=1.0,
                            max_wait=25.0, post_wait=0.8, page_settle=3.0, old_fs_grace=5.0):
    """After a non-YouTube link opens in BrowseHere, wait for the page/video to be
    ready and fullscreen it without toggling an already-fullscreen video back out."""
    if initial_wait > 0:
        time.sleep(initial_wait)
    start = time.monotonic()
    deadline = start + max_wait
    seen_browser = False
    saw_non_fullscreen = False
    loaded_at = None
    pre_audio_tried = False
    audio_tries = 0
    last_audio_try = 0.0

    while time.monotonic() < deadline:
        if not _fullscreen_gen_current(host, gen):
            return False
        st = browser_state(host, name)
        if not st:
            if poll_step > 0:
                time.sleep(poll_step)
            continue
        if st["resumed"] == "PlayWebVideoActivity":
            return True
        if st["resumed"] != "BrowsePageActivity":
            if seen_browser:
                return False
            if poll_step > 0:
                time.sleep(poll_step)
            continue
        seen_browser = True
        if st["fullscreen"]:
            if saw_non_fullscreen or pre_audio_tried or audio_tries or (time.monotonic() - start) >= old_fs_grace:
                return True
            if poll_step > 0:
                time.sleep(poll_step)
            continue
        saw_non_fullscreen = True
        if st["ime"]:
            if poll_step > 0:
                time.sleep(poll_step)
            continue

        now = time.monotonic()
        if st["audio"]:
            if audio_tries < 2 and (audio_tries == 0 or now - last_audio_try >= 3.0):
                audio_tries += 1
                last_audio_try = now
                if _try_fullscreen(host, name, gen, post_wait):
                    return True
        elif not st["loading"]:
            if loaded_at is None:
                loaded_at = now
            if not pre_audio_tried and (now - loaded_at) >= page_settle:
                pre_audio_tried = True
                if _try_fullscreen(host, name, gen, post_wait):
                    return True
        else:
            loaded_at = None

        if poll_step > 0:
            time.sleep(poll_step)
    return False


def schedule_browser_fullscreen(host, name, url):
    """Kick off auto-fullscreen in the background for non-YouTube links opened in BrowseHere."""
    if not host or not isinstance(url, str):
        return
    with _fullscreen_lock:
        gen = _fullscreen_gen.get(host, 0) + 1
        _fullscreen_gen[host] = gen
    if YOUTUBE_URL.fullmatch(url):
        return
    threading.Thread(target=auto_fullscreen_browser, args=(host, name, gen), daemon=True).start()


_onn_apps_lock = threading.Lock()
_onn_apps = {"at": 0.0, "apps": []}


def onn_apps(fresh=False):
    """Apps on the onn's home screen (TV launcher entries), named, sorted."""
    with _onn_apps_lock:
        if not fresh and _onn_apps["apps"] and time.monotonic() - _onn_apps["at"] < 600:
            return list(_onn_apps["apps"])
    out = onn_shell("cmd", "package", "query-activities", "--brief", "-a", "android.intent.action.MAIN",
                    "-c", "android.intent.category.LEANBACK_LAUNCHER")
    pkgs = sorted({line.strip().split("/")[0] for line in out.splitlines()
                   if re.fullmatch(r"\s*[A-Za-z0-9_.]+/[A-Za-z0-9_.$]+\s*", line)})
    apps = sorted(({"name": app_name(p), "pkg": p} for p in pkgs if not HIDDEN_APPS.match(p)),
                  key=lambda a: a["name"].lower())
    with _onn_apps_lock:
        _onn_apps.update(at=time.monotonic(), apps=apps)
        return list(apps)


# Roku TV over ECP

def roku_call(host, method, path, timeout=2.5):
    if not host:
        raise OSError("no Roku TV set up (roku_host in config.json)")
    conn = http.client.HTTPConnection(host, ROKU_PORT, timeout=timeout)
    try:
        conn.request(method, path, body=b"" if method == "POST" else None)
        res = conn.getresponse()
        return res.status, res.read(65536).decode("utf-8", "replace")
    finally:
        conn.close()


def xml_field(text, tag):
    m = re.search(rf"<{tag}>([^<]*)</{tag}>", text)
    return m.group(1).strip() if m else ""


def roku_find(serial):
    """The Roku TV with this serial number over SSDP, when its saved address went quiet."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHost: 239.255.255.250:1900\r\nMan: \"ssdp:discover\"\r\n"
           "ST: roku:ecp\r\nMX: 1\r\n\r\n").encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(1.5)
    try:
        sock.sendto(msg, ("239.255.255.250", 1900))
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            data, (ip, _) = sock.recvfrom(2048)
            if serial and re.search(rf"USN:\s*uuid:roku:ecp:{re.escape(serial)}\b", data.decode("latin-1"), re.I):
                return ip
    except OSError:
        pass
    finally:
        sock.close()
    return ""


_roku_lock = threading.Lock()
_roku = {"at": 0.0, "searched": 0.0, "status": {}}


def roku_status(cfg, max_age=1.5):
    """Power and what the TV shows. A host that stops answering is looked for again
    (SSDP, at most once a minute) by the serial number saved on first contact."""
    with _roku_lock:
        if time.monotonic() - _roku["at"] < max_age:
            return dict(_roku["status"])
    host = cfg.get("roku_host", "")
    status = {"online": False}
    try:
        _, info = roku_call(host, "GET", "/query/device-info")
        _, app = roku_call(host, "GET", "/query/active-app")
    except (OSError, http.client.HTTPException):
        info = ""
        should_search = False
        if cfg.get("roku_serial"):
            with _roku_lock:
                if time.monotonic() - _roku["searched"] > 60:
                    _roku["searched"] = time.monotonic()
                    should_search = True
        if should_search:
            found = roku_find(cfg["roku_serial"])
            if found and found != host:
                with _cfg_lock:
                    fresh = load_config()
                    fresh["roku_host"] = found
                    save_config(fresh)
                cfg["roku_host"] = found
                return roku_status(cfg, 0)
    if info:
        m = re.search(r'<app id="([^"]*)"([^>]*)>([^<]*)</app>', app)
        home = not m or 'type="home"' in m.group(2)
        status = {"online": True, "power": xml_field(info, "power-mode"),
                  "name": xml_field(info, "user-device-name") or "Bedroom TV",
                  "app": m.group(1) if m else "",
                  "appName": "Roku home" if home else (m.group(3).strip() or m.group(1)),
                  "keys": xml_field(info, "ecp-setting-mode").lower() not in ("limited", "disabled")}
        serial = xml_field(info, "serial-number")
        if serial and serial != cfg.get("roku_serial"):
            with _cfg_lock:
                fresh = load_config()
                fresh["roku_serial"] = serial
                save_config(fresh)
    with _roku_lock:
        _roku.update(at=time.monotonic(), status=status)
    return dict(status)


def roku_key(cfg, key):
    if not re.fullmatch(r"[A-Za-z0-9]{1,24}", key):
        raise ValueError("bad Roku key")
    try:
        code, text = roku_call(cfg.get("roku_host", ""), "POST", f"/keypress/{key}")
    except (OSError, http.client.HTTPException):
        raise RuntimeError("the bedroom TV isn't answering")
    _roku["at"] = 0.0
    if code == 403:
        raise RuntimeError("the bedroom TV refused that; set its Control by mobile apps > "
                           "Network access to Default")
    if code != 200:
        raise RuntimeError(f"the bedroom TV answered {code}")


def onn_input_key(cfg):
    """The Roku key for the onn's HDMI port: tvinput.hdmi2 -> InputHDMI2."""
    m = re.fullmatch(r"tvinput\.hdmi(\d)", cfg.get("bedroom_input", ""))
    return f"InputHDMI{m.group(1)}" if m else ""


def learn_onn_input(cfg, tv_state):
    """The Roku labels an HDMI input with the name its device sends over HDMI-CEC, so the
    input called "...onn..." is the onn's. Saved, so the TV can be put back on it."""
    app = tv_state.get("app", "")
    if (re.fullmatch(r"tvinput\.hdmi\d", app) and re.search(r"\bonn\b", tv_state.get("appName", ""), re.I)
            and app != cfg.get("bedroom_input")):
        with _cfg_lock:
            fresh = load_config()
            fresh["bedroom_input"] = app
            save_config(fresh)
        cfg["bedroom_input"] = app


_onn_np_lock = threading.Lock()
_onn_np = {"at": 0.0, "data": {}}


def onn_now_playing():
    """What's playing on the bedroom onn over adb (cached 5 s)."""
    with _onn_np_lock:
        if time.monotonic() - _onn_np["at"] < 5:
            return dict(_onn_np["data"])
    try:
        res = onn_bridge("nowplaying", timeout=4)
        data = {k: str(res.get(k) or "") for k in ("app", "state", "title", "artist")} if res.get("app") else {}
        if data:
            data["appName"] = app_name(data["app"])
    except RuntimeError:
        data = {}
    with _onn_np_lock:
        _onn_np.update(at=time.monotonic(), data=data)
    return dict(data)


def bedroom_state(cfg):
    tv_state = dict(roku_status(cfg))
    learn_onn_input(cfg, tv_state)
    onn = ONN.status()
    tv_state["onOnn"] = bool(tv_state.get("app")) and tv_state.get("app") == cfg.get("bedroom_input")
    is_streaming = streaming()
    return {"onn": onn, "tv": tv_state, "stream": is_streaming, "streamRoom": stream_room(is_streaming),
            "streamApps": sunshine_apps(), "job": JOB.snapshot()}


def bedroom_power(cfg, action):
    """The TV and the onn together. On: wake the onn (over HDMI-CEC that turns the TV on
    and onto the onn) and, when the TV takes key presses, also turn it on directly and
    put it on the onn. Off: the onn sleeps (its HDMI-CEC standby turns the TV off), and a
    TV that takes key presses is turned off directly too."""
    tv_state = roku_status(cfg, 0)
    keys = tv_state.get("online") and tv_state.get("keys")
    if action == "power":
        on = tv_state.get("power") == "PowerOn" if tv_state.get("online") else bool(ONN.status().get("on"))
        action = "off" if on else "on"
    errors = []
    try:
        ONN.key("WAKEUP" if action == "on" else "SLEEP")
    except RuntimeError as e:
        errors.append(str(e))
    if keys:
        try:
            if action == "on":
                roku_key(cfg, "PowerOn")
                if onn_input_key(cfg) and tv_state.get("app") != cfg.get("bedroom_input"):
                    time.sleep(1.0)
                    roku_key(cfg, onn_input_key(cfg))
            else:
                roku_key(cfg, "PowerOff")
        except RuntimeError as e:
            errors.append(str(e))
    if len(errors) == (2 if keys else 1):
        raise RuntimeError(errors[0])
    return action


def bedroom_volume(cfg, action):
    """The TV's own volume: pressed over ECP when the TV takes key presses, else the onn's
    volume keys, which the onn sends to the TV over HDMI-CEC (it outputs HDMI at full
    volume itself, so this only works with its CEC volume control on)."""
    tv_state = roku_status(cfg)
    if tv_state.get("online") and tv_state.get("keys"):
        try:
            return roku_key(cfg, ROKU_VOLUME[action])
        except RuntimeError:
            pass
    ONN.key(ONN_VOLUME[action])


def bedroom_key(name, long=False):
    if long:
        try:
            onn_bridge("longpress", ONN_KEYS[name], timeout=6)
            return
        except RuntimeError:
            pass
        ONN.key(ONN_KEYS[name], long=True)
        return
    if name in ONN_MEDIA:
        try:
            onn_bridge("media", ONN_MEDIA[name], timeout=6)
            return
        except RuntimeError:
            pass
    ONN.key(ONN_KEYS[name])


def bedroom_route(path, data):
    with _cfg_lock:
        cfg = load_config()
    if path == "/api/bedroom/tv":
        act = data.get("action")
        if act in ("power", "on", "off"):
            return {"power": bedroom_power(cfg, act)}
        if act in ROKU_VOLUME:
            bedroom_volume(cfg, act)
            return {}
        raise ValueError("unknown bedroom TV action")
    if path == "/api/bedroom/input":
        # "onn": the TV to the onn's HDMI port (and the onn awake); "roku": the Roku home screen.
        if not roku_status(cfg).get("keys"):
            raise RuntimeError("the bedroom TV only takes inputs from the phone with Control by "
                               "mobile apps > Network access set to Default")
        if data.get("id") == "onn":
            if not onn_input_key(cfg):
                raise RuntimeError("which HDMI port the onn is on isn't known yet")
            try:
                ONN.key("WAKEUP")
            except RuntimeError:
                pass
            roku_key(cfg, onn_input_key(cfg))
        elif data.get("id") == "roku":
            roku_key(cfg, "Home")
        else:
            raise ValueError("bedroom inputs are onn and roku")
        return {}
    if path == "/api/bedroom/key":
        if data.get("key") not in ONN_KEYS:
            raise ValueError("unknown key")
        bedroom_key(data["key"], long=bool(data.get("long")))
        return {}
    if path == "/api/bedroom/app":
        pkg = str(data.get("pkg", ""))
        if pkg not in {a["pkg"] for a in onn_apps()}:
            raise ValueError("no such app on the onn")
        onn_bridge("launch", pkg)
        return {"launched": app_name(pkg)}
    if path == "/api/bedroom/type":
        text = str(data.get("text", ""))[:200]
        if text:
            try:
                onn_bridge("text", text)
            except RuntimeError:
                ONN.send({"op": "text", "text": text})  # typing over the remote protocol
        return {}
    if path == "/api/bedroom/link":
        url = data.get("url")
        if not isinstance(url, str) or not HTTP_URL.fullmatch(url):
            raise ValueError("only http and https links open on the bedroom TV")
        res = onn_bridge("open", url)
        schedule_browser_fullscreen(onn_host(), "bedroom onn", url)
        return {"app": str(res.get("app") or "")}
    return None


# --- main TV without the plugin: Roku, Android TV and Fire TV ---------------------------
# tv() speaks the TV Remote plugin's verbs (status, on, key, app, ...). These two answer the
# same verbs for a home without that plugin: a Roku over its own HTTP control protocol, and
# any Android TV, Google TV or Fire TV box over adb (network debugging switched on).

TV_FEATURES = {
    "plugin": ("inputs", "volumeSet", "picture", "sound", "backlight", "sleep", "screenOff",
               "findRemote", "type", "link", "pc", "menus"),
    "roku": ("inputs", "type", "link"),
    "android": ("volumeSet", "type", "link"),
    "none": (),
}
ROKU_KEYS = {"up": "Up", "down": "Down", "left": "Left", "right": "Right", "ok": "Select", "back": "Back",
             "home": "Home", "settings": "Info", "playpause": "Play", "next": "Fwd", "previous": "Rev"}
YOUTUBE_ID = re.compile(r"(?:youtu\.be/|[?&]v=|/(?:shorts|live|embed)/)([A-Za-z0-9_-]{11})")
_main_tv_lock = threading.Lock()
_main_tv = {"at": 0.0, "status": {}, "apps_at": 0.0, "apps": [], "inputs": []}


def tv_driver(cfg=None):
    if cfg is None:
        with _cfg_lock:
            cfg = load_config()
    choice = cfg.get("tv_driver")
    if choice in ("roku", "android") and cfg.get("tv_host"):
        return choice
    if choice == "none":
        return "none"
    return "plugin" if os.path.isfile(TV_BRIDGE) else "none"


def main_tv_host():
    with _cfg_lock:
        return load_config().get("tv_host", "")


def forget_main_tv():
    with _main_tv_lock:
        _main_tv.update(at=0.0, status={}, apps_at=0.0, apps=[], inputs=[])


def _split_key(name):
    return (name[:-5], True) if name.endswith("_long") else (name, False)


def roku_press(host, path):
    try:
        code, _ = roku_call(host, "POST", path)
    except (OSError, http.client.HTTPException):
        raise RuntimeError("the TV isn't answering") from None
    if code in (401, 403):
        raise RuntimeError("the Roku refused that. On the TV: Settings > System > Advanced system "
                           "settings > Control by mobile apps > Network access > Default")
    if code != 200:
        raise RuntimeError(f"the TV answered {code}")


def _roku_lists(host):
    """(apps, inputs) from the Roku, kept ten minutes."""
    with _main_tv_lock:
        if _main_tv["apps_at"] and time.monotonic() - _main_tv["apps_at"] < 600:
            return _main_tv["apps"], _main_tv["inputs"]
    _, text = roku_call(host, "GET", "/query/apps")
    apps, inputs = [], []
    for app_id, attrs, label in re.findall(r'<app id="([^"]+)"([^>]*)>([^<]*)</app>', text):
        label = html.unescape(label).strip()
        if not label or not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", app_id):
            continue
        if 'type="tvin"' in attrs or app_id.startswith("tvinput."):
            inputs.append({"id": app_id, "label": label, "connected": True})
        else:
            apps.append({"name": label, "pkg": app_id})
    apps.sort(key=lambda a: a["name"].lower())
    with _main_tv_lock:
        _main_tv.update(apps_at=time.monotonic(), apps=apps, inputs=inputs)
    return apps, inputs


def roku_main_status(host):
    try:
        _, info = roku_call(host, "GET", "/query/device-info")
        _, active = roku_call(host, "GET", "/query/active-app")
        apps, inputs = _roku_lists(host)
    except (OSError, http.client.HTTPException):
        return {"online": False}
    mode = xml_field(info, "power-mode")
    m = re.search(r'<app id="([^"]*)"[^>]*>([^<]*)</app>', active)
    app_id, app_label = (m.group(1), html.unescape(m.group(2)).strip()) if m else ("", "Roku home")
    playing = {}
    if app_id:
        try:
            _, media = roku_call(host, "GET", "/query/media-player")
        except (OSError, http.client.HTTPException):
            media = ""
        state = re.search(r'<player[^>]*\bstate="(\w+)"', media)
        if state and state.group(1) in ("play", "pause"):
            playing = {"app": app_id, "appName": app_label, "title": app_label, "artist": "",
                       "state": "playing" if state.group(1) == "play" else "paused"}
            for field in ("position", "duration"):
                ms = re.search(r"(\d+)", xml_field(media, field))
                if ms:
                    playing[field] = int(ms.group(1)) // 1000
    return {"online": True, "power": "Active" if mode in ("PowerOn", "") else mode, "volume": None,
            "muted": False, "input": app_id if app_id.startswith("tvinput.") else "", "inputs": inputs,
            "name": html.unescape(xml_field(info, "user-device-name")),
            "streamer": {"connected": True, "on": True, "app": app_id, "appName": app_label,
                         "nowPlaying": playing}}


def roku_main(args):
    host, verb, rest = main_tv_host(), args[0], args[1:]
    if verb == "status":
        return _cached_status(lambda: roku_main_status(host))
    if verb == "apps":
        try:
            return json.dumps(_roku_lists(host)[0])
        except (OSError, http.client.HTTPException):
            raise RuntimeError("the TV isn't answering") from None
    if verb == "power":
        verb = "off" if json.loads(tv("status")).get("power") == "Active" else "on"
    if verb in ("on", "off"):
        roku_press(host, "/keypress/PowerOn" if verb == "on" else "/keypress/PowerOff")
    elif verb in ROKU_VOLUME:
        roku_press(host, f"/keypress/{ROKU_VOLUME[verb]}")
    elif verb == "key":
        name, long = _split_key(rest[0])
        key = ROKU_KEYS[name]
        if long:
            roku_press(host, f"/keydown/{key}")
            time.sleep(0.7)
            roku_press(host, f"/keyup/{key}")
        else:
            roku_press(host, f"/keypress/{key}")
    elif verb == "input":
        if rest[0] not in {i["id"] for i in _roku_lists(host)[1]}:
            return "no such input"
        roku_press(host, f"/launch/{rest[0]}")
    elif verb == "app":
        app = next((a for a in _roku_lists(host)[0] if a["name"] == rest[0]), None)
        if not app:
            return "no such app"
        roku_press(host, f"/launch/{app['pkg']}")
    elif verb == "type":
        for ch in rest[0]:
            roku_press(host, "/keypress/Lit_" + urllib.parse.quote(ch, safe=""))
    elif verb == "link":
        video = YOUTUBE_ID.search(rest[0]) if YOUTUBE_URL.match(rest[0]) else None
        if not video:
            return "a Roku can only open YouTube links"
        roku_press(host, f"/launch/837?contentID={video.group(1)}&mediaType=video")
    else:
        raise RuntimeError("a Roku can't do that from the phone")
    _main_tv["at"] = 0.0
    return "ok"


def _cached_status(fetch, max_age=1.5):
    with _main_tv_lock:
        if _main_tv["status"] and time.monotonic() - _main_tv["at"] < max_age:
            return json.dumps(_main_tv["status"])
    status = fetch()
    with _main_tv_lock:
        _main_tv.update(at=time.monotonic(), status=status)
    return json.dumps(status)


ANDROID_STATUS = ("dumpsys power | grep mWakefulness=; echo ==; cmd media_session volume --stream 3 --get "
                  "2>/dev/null; echo ==; dumpsys activity activities | grep -E 'topResumedActivity|"
                  "mResumedActivity'; echo ==; dumpsys media_session | grep -E "
                  "'^ *(package=|state=PlaybackState|metadata:)'")


def parse_android_status(out):
    power, volume, top, media = (out.split("==") + ["", "", "", ""])[:4]
    awake = bool(re.search(r"mWakefulness=(Awake|Dreaming)", power))
    vol = re.search(r"volume is (\d+) in range \[\d+\.\.(\d+)\]", volume)
    app = re.search(r"\bu\d+ ([A-Za-z0-9_.]+)/", top)
    pkg = app.group(1) if app else ""
    best, cur = {}, {}
    for line in media.splitlines():
        line = line.strip()
        if line.startswith("package="):
            cur = {"app": line[8:].strip()}
        elif line.startswith("state=PlaybackState"):
            m = re.search(r"\bstate=(?:([A-Z_]+)\()?(\d+)", line[len("state=PlaybackState"):])
            code = int(m.group(2)) if m else 0
            cur["state"] = {3: "playing", 2: "paused"}.get(code, "")
        elif line.startswith("metadata:") and cur.get("state") and cur.get("app"):
            m = re.search(r"description=(.*)$", line)
            parts = m.group(1).split(", ") if m else []
            # "title, artist, album"; a title may have commas of its own, so read from the end.
            title, artist = (", ".join(parts[:-2]), parts[-2]) if len(parts) >= 3 else (", ".join(parts), "")
            cur["title"], cur["artist"] = ("" if v == "null" else v for v in (title, artist))
            if not best or (cur["state"] == "playing" and best["state"] != "playing"):
                best = dict(cur)
    if best:
        best["appName"] = app_name(best["app"])
    status = {"online": True, "power": "Active" if awake else "Off", "muted": False, "volume": None,
              "input": "", "inputs": [],
              "streamer": {"connected": True, "on": awake, "app": pkg, "appName": app_name(pkg) if pkg else "",
                           "nowPlaying": best if awake else {}}}
    if vol:
        status["volume"], status["volumeMax"] = int(vol.group(1)), int(vol.group(2)) or 100
        status["muted"] = int(vol.group(1)) == 0
    return status


def android_apps(host, name):
    """Launcher entries on an Android TV box: [{name, pkg, activity}], sorted by name."""
    out = adb_shell(host, name, "cmd", "package", "query-activities", "--brief", "-a", "android.intent.action.MAIN",
                    "-c", "android.intent.category.LEANBACK_LAUNCHER")
    found = {}
    for line in out.splitlines():
        line = line.strip()
        if re.fullmatch(r"[A-Za-z0-9_.]+/[A-Za-z0-9_.$]+", line):
            found.setdefault(line.split("/")[0], line)
    return sorted(({"name": app_name(p), "pkg": p, "activity": a} for p, a in found.items()
                   if not HIDDEN_APPS.match(p)), key=lambda a: a["name"].lower())


def android_main(args):
    host, box, verb, rest = main_tv_host(), "TV box", args[0], args[1:]

    def key(code, long=False):
        adb_shell(host, box, "input", "keyevent", *(["--longpress"] if long else []), f"KEYCODE_{code}")

    def apps():
        with _main_tv_lock:
            if _main_tv["apps_at"] and time.monotonic() - _main_tv["apps_at"] < 600:
                return _main_tv["apps"]
        found = android_apps(host, box)
        with _main_tv_lock:
            _main_tv.update(apps_at=time.monotonic(), apps=found)
        return found

    if verb == "status":
        def fetch():
            try:
                return parse_android_status(adb_shell(host, box, ANDROID_STATUS))
            except RuntimeError as e:
                return {"online": False, "error": str(e)}
        return _cached_status(fetch, 2.0)
    if verb == "apps":
        return json.dumps([{"name": a["name"], "pkg": a["pkg"]} for a in apps()])
    if verb == "power":
        verb = "off" if json.loads(tv("status")).get("power") == "Active" else "on"
    if verb in ("on", "off"):
        key("WAKEUP" if verb == "on" else "SLEEP")
    elif verb in ONN_VOLUME:
        key(ONN_VOLUME[verb])
    elif verb == "volume":
        top = json.loads(tv("status")).get("volumeMax") or 15
        adb_shell(host, box, "cmd", "media_session", "volume", "--stream", "3", "--set",
                  str(max(0, min(top, int(rest[0])))))
    elif verb == "key":
        name, long = _split_key(rest[0])
        key(ONN_KEYS[name], long)
    elif verb == "app":
        app = next((a for a in apps() if a["name"] == rest[0]), None)
        if not app:
            return "no such app"
        adb_shell(host, box, "am", "start", "-n", shlex.quote(app["activity"]))
    elif verb == "type":
        text = "".join(c for c in rest[0] if " " <= c <= "~")
        if text:
            adb_shell(host, box, "input", "text", shlex.quote(text.replace(" ", "%s")))
    elif verb == "link":
        adb_shell(host, box, "am", "start", "-a", "android.intent.action.VIEW", "-d", shlex.quote(rest[0]))
    else:
        raise RuntimeError("this TV box can't do that from the phone")
    _main_tv["at"] = 0.0
    return "ok"


TV_DRIVERS = {"roku": roku_main, "android": android_main}


def find_rokus(seconds=2.0):
    """Every Roku on the network, over SSDP: [{host, name}]."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHost: 239.255.255.250:1900\r\nMan: \"ssdp:discover\"\r\n"
           "ST: roku:ecp\r\nMX: 1\r\n\r\n").encode()
    hosts = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.sendto(msg, ("239.255.255.250", 1900))
            end = time.monotonic() + seconds
            while (left := end - time.monotonic()) > 0:
                sock.settimeout(left)
                data, (ip, _) = sock.recvfrom(2048)
                if b"roku" in data.lower() and private(ip) and ip not in hosts:
                    hosts.append(ip)
        except OSError:
            pass
    found = []
    for ip in hosts[:8]:
        try:
            _, info = roku_call(ip, "GET", "/query/device-info")
        except (OSError, http.client.HTTPException):
            continue
        name = xml_field(info, "user-device-name") or xml_field(info, "model-name") or "Roku"
        found.append({"host": ip, "name": html.unescape(name)[:40]})
    return found


# --- PC media: whatever plays on this computer -------------------------------------------
# Every Linux player and browser answers MPRIS on the session bus. busctl comes with systemd,
# so there is nothing to install.

MPRIS = "org.mpris.MediaPlayer2"
MPRIS_ID = re.compile(r"[A-Za-z0-9_.\-]{1,160}")
MEDIA_ACTIONS = {"playpause": "PlayPause", "play": "Play", "pause": "Pause", "next": "Next", "previous": "Previous"}
ART_MAX = 6 << 20
_media_lock = threading.Lock()
_media = {"at": 0.0, "players": [], "art": {}, "stuck": {}}


def _bus(*args, timeout=3):
    ok, out = run(["busctl", "--user", "--json=short", *args], timeout)
    if not ok:
        return None
    try:
        return json.loads(out) if out else {}
    except ValueError:
        return None


def _plain(value):
    """busctl's {"type", "data"} wrappers, unwrapped."""
    if isinstance(value, dict) and set(value) == {"type", "data"}:
        return _plain(value["data"])
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def _art_key(url):
    if not isinstance(url, str) or not re.match(r"(?:file:///|https://)", url):
        return ""
    key = hashlib.sha256(url.encode()).hexdigest()[:20]
    with _media_lock:
        art = _media["art"]
        art.pop(key, None)
        art[key] = url
        while len(art) > 40:
            art.pop(next(iter(art)))
    return key


def media_player(name):
    # Phones wait for this answer, so a player that hangs gets a second, and then a rest.
    if _media["stuck"].get(name, 0) > time.monotonic():
        return None
    got = _bus("call", name, "/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties", "GetAll", "s",
               f"{MPRIS}.Player", timeout=1)
    try:
        p = _plain(got["data"][0])
    except (TypeError, KeyError, IndexError):
        with _media_lock:
            _media["stuck"] = {n: t for n, t in _media["stuck"].items() if t > time.monotonic()}
            _media["stuck"][name] = time.monotonic() + 10
        return None
    meta = p.get("Metadata") if isinstance(p.get("Metadata"), dict) else {}
    artist = meta.get("xesam:artist")
    artist = ", ".join(str(a) for a in artist if a) if isinstance(artist, list) else str(artist or "")
    title = str(meta.get("xesam:title") or "")
    if not title and p.get("PlaybackStatus") != "Playing":
        return None  # a browser tab that once had a video
    identity = _bus("get-property", name, "/org/mpris/MediaPlayer2", MPRIS, "Identity", timeout=1)
    length, pos = (_num(v) or 0 for v in (meta.get("mpris:length"), p.get("Position")))
    app = str(_plain(identity) or name.split(".")[3])[:40]
    return {"id": name[len(MPRIS) + 1:], "app": "Firefox" if app.lower() == "mozilla firefox" else app,
            "status": str(p.get("PlaybackStatus") or "").lower(), "title": title[:200], "artist": artist[:200],
            "album": str(meta.get("xesam:album") or "")[:200], "length": round(length / 1e6, 1),
            "position": round(max(0, pos) / 1e6, 1), "track": str(meta.get("mpris:trackid") or ""),
            "canNext": p.get("CanGoNext") is True, "canPrevious": p.get("CanGoPrevious") is True,
            "canSeek": p.get("CanSeek") is True, "art": _art_key(meta.get("mpris:artUrl"))}


def media_players(max_age=1.0):
    """What is playing on the PC, playing ones first."""
    with _media_lock:
        if time.monotonic() - _media["at"] < max_age:
            return list(_media["players"])
    listed = _bus("list", timeout=1)
    names = [n["name"] for n in listed if isinstance(n, dict) and str(n.get("name", "")).startswith(MPRIS + ".")
             and MPRIS_ID.fullmatch(n["name"]) and not n["name"].endswith(".playerctld")] \
        if isinstance(listed, list) else []
    players = [p for p in map(media_player, names[:8]) if p]
    players.sort(key=lambda p: {"playing": 0, "paused": 1}.get(p["status"], 2))
    with _media_lock:
        _media.update(at=time.monotonic(), players=players)
    return list(players)


def media_action(data):
    action = data.get("action")
    players = media_players()
    wanted = data.get("id")
    player = next((p for p in players if p["id"] == wanted), None) if wanted else (players[0] if players else None)
    if not player:
        raise RuntimeError("nothing is playing on the PC")
    bus = [f"{MPRIS}.{player['id']}", "/org/mpris/MediaPlayer2", f"{MPRIS}.Player"]
    if action in MEDIA_ACTIONS:
        got = _bus("call", *bus, MEDIA_ACTIONS[action])
    elif action == "seek":
        to = data.get("to")
        if isinstance(to, bool) or not isinstance(to, (int, float)) or not math.isfinite(to):
            raise ValueError("seek needs a time in seconds")
        to = int(max(0, min(to, player["length"] or to)) * 1e6)
        if player["track"].startswith("/"):
            got = _bus("call", *bus, "SetPosition", "ox", player["track"], str(to))
        else:
            got = _bus("call", *bus, "Seek", "x", "--", str(to - int(player["position"] * 1e6)))
    else:
        raise ValueError("unknown media action")
    if got is None:
        raise RuntimeError(f"{player['app']} didn't take that")
    with _media_lock:
        _media["at"] = 0.0
    return {}


def image_type(data):
    """The picture type from its first bytes, or "" for anything that isn't a picture."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return ""


def media_art(key):
    """(bytes, type) of a cover the players named. Only ones seen on the bus, only pictures."""
    with _media_lock:
        url = _media["art"].get(key, "")
    if url.startswith("file:///"):
        data = read_capped(urllib.parse.unquote(urllib.parse.urlsplit(url).path), ART_MAX)
    elif url.startswith("https://"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=6) as r:
                data = r.read(ART_MAX + 1)
        except (OSError, ValueError, http.client.HTTPException):
            data = None
        if data is not None and len(data) > ART_MAX:
            data = None
    else:
        data = None
    kind = image_type(data) if data else ""
    return (data, kind) if kind else (None, "")


# --- PC sound: volume, where it plays, and each app -------------------------------------------

SINK_ID = re.compile(r"[A-Za-z0-9_.:+\-]{1,200}")


def _pactl(*args):
    ok, out = run(["pactl", "-f", "json", *args], 4)
    try:
        return json.loads(out) if ok else None
    except ValueError:
        return None


def _level(item):
    levels = [int(m.group(1)) for v in (item.get("volume") or {}).values() if isinstance(v, dict)
              and (m := re.match(r"(\d+)%", str(v.get("value_percent", ""))))]
    return max(levels) if levels else 0


def sound_view():
    info, sinks = _pactl("info"), _pactl("list", "sinks")
    if not isinstance(info, dict) or not isinstance(sinks, list):
        return {"available": False, "outputs": [], "apps": []}
    default = info.get("default_sink_name")
    outputs = [{"id": s.get("name", ""), "name": str(s.get("description") or s.get("name") or "")[:80],
                "volume": _level(s), "muted": s.get("mute") is True, "active": s.get("name") == default}
               for s in sinks if isinstance(s, dict)]
    apps = []
    for i in _pactl("list", "sink-inputs") or []:
        props = i.get("properties") or {}
        name = props.get("application.name") or props.get("node.name") or props.get("media.name") or "App"
        what = props.get("media.name") or ""
        apps.append({"id": i.get("index"), "name": str(name)[:60], "what": "" if what == name else str(what)[:80],
                     "volume": _level(i), "muted": i.get("mute") is True})
    mic = {}
    source = info.get("default_source_name")
    if source and not str(source).endswith(".monitor"):
        found = next((s for s in _pactl("list", "sources") or [] if s.get("name") == source), None)
        if found:
            mic = {"name": str(found.get("description") or "Microphone")[:80], "muted": found.get("mute") is True}
    cur = next((o for o in outputs if o["active"]), None)
    return {"available": True, "volume": cur["volume"] if cur else 0, "muted": bool(cur and cur["muted"]),
            "output": cur["name"] if cur else "", "outputs": outputs, "apps": apps[:24], "mic": mic}


def _percent(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("volume is 0 to 100")
    return f"{max(0, min(100, int(round(value))))}%"


def sound_route(path, data):
    def pactl(*args):
        ok, out = run(["pactl", *args], 4)
        if not ok:
            raise RuntimeError("the PC's sound didn't take that")
    if path == "/api/sound/volume":
        if isinstance(data.get("muted"), bool):
            pactl("set-sink-mute", "@DEFAULT_SINK@", "1" if data["muted"] else "0")
        else:
            level = _percent(data.get("value"))
            pactl("set-sink-volume", "@DEFAULT_SINK@", level)
        return {}
    if path == "/api/sound/output":
        wanted = data.get("id")
        if not isinstance(wanted, str) or not SINK_ID.fullmatch(wanted) \
                or wanted not in {o["id"] for o in sound_view()["outputs"]}:
            raise ValueError("no such speaker")
        pactl("set-default-sink", wanted)
        return {}
    if path == "/api/sound/app":
        index = data.get("id")
        if type(index) is not int or not 0 <= index < 1 << 32:
            raise ValueError("no such app")
        if isinstance(data.get("muted"), bool):
            pactl("set-sink-input-mute", str(index), "1" if data["muted"] else "0")
        else:
            pactl("set-sink-input-volume", str(index), _percent(data.get("value")))
        return {}
    if path == "/api/sound/mic":
        if not isinstance(data.get("muted"), bool):
            raise ValueError("muted is true or false")
        pactl("set-source-mute", "@DEFAULT_SOURCE@", "1" if data["muted"] else "0")
        return {}
    return None


# --- PC apps: open anything in the PC's app menu ------------------------------------------------

_apps_lock = threading.Lock()
_desk_apps = {"at": 0.0, "apps": {}, "icons": {}}
ICON_SIZES = ("scalable", "128x128", "256x256", "192x192", "96x96", "64x64", "512x512", "48x48")


def _data_dirs():
    home = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local/share")
    dirs = [home, *(os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":"),
            os.path.join(home, "flatpak/exports/share"), "/var/lib/flatpak/exports/share"]
    return list(dict.fromkeys(d for d in dirs if d.startswith("/")))


def _icon_index():
    """name -> file, best size first; hicolor is where every app has to install its icon."""
    found = {}
    for base in _data_dirs():
        for size in ICON_SIZES:
            folder = os.path.join(base, "icons/hicolor", size, "apps")
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for n in names:
                stem, ext = os.path.splitext(n)
                if ext in (".svg", ".png"):
                    found.setdefault(stem, os.path.join(folder, n))
        try:
            for n in os.listdir(os.path.join(base, "pixmaps")):
                stem, ext = os.path.splitext(n)
                if ext in (".svg", ".png"):
                    found.setdefault(stem, os.path.join(base, "pixmaps", n))
        except OSError:
            pass
    return found


def parse_desktop(text):
    """The [Desktop Entry] group's plain keys."""
    entry, inside = {}, False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            if inside:
                break
            inside = line == "[Desktop Entry]"
        elif inside and "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            entry.setdefault(k.strip(), v.strip())
    return entry


def desktop_argv(entry):
    """The command line of a .desktop entry, without its file and URL placeholders."""
    try:
        args = shlex.split(entry.get("Exec", ""))
    except ValueError:
        return []
    return [a.replace("%%", "%") for a in args if not re.fullmatch(r"%[a-zA-Z]", a)]


def desk_apps(fresh=False):
    with _apps_lock:
        if not fresh and _desk_apps["at"] and time.monotonic() - _desk_apps["at"] < 300:
            return dict(_desk_apps["apps"])
    here = {d.lower() for d in (os.environ.get("XDG_CURRENT_DESKTOP") or "").split(":") if d}
    icons, apps = _icon_index(), {}
    for base in _data_dirs():
        root = os.path.join(base, "applications")
        for folder, _, files in os.walk(root):
            for n in files:
                if not n.endswith(".desktop"):
                    continue
                full = os.path.join(folder, n)
                app_id = os.path.relpath(full, root)[:-8].replace("/", "-")
                if app_id in apps:
                    continue  # the user's own copy wins over the system's
                raw = read_capped(full, 256 << 10)
                e = parse_desktop(raw.decode("utf-8", "replace")) if raw else {}
                only = {d.lower() for d in e.get("OnlyShowIn", "").split(";") if d}
                hidden = (e.get("Type") != "Application" or not e.get("Name") or e.get("NoDisplay") == "true"
                          or e.get("Hidden") == "true" or (only and not only & here))
                argv = desktop_argv(e)
                if e.get("TryExec") and not shutil.which(e["TryExec"]):
                    hidden = True
                if e.get("Terminal") == "true":
                    argv = ["xdg-terminal-exec", *argv] if shutil.which("xdg-terminal-exec") else []
                icon = e.get("Icon", "")
                if icon.startswith("/"):
                    icon = icon if os.path.splitext(icon)[1] in (".svg", ".png") and os.path.isfile(icon) else ""
                else:
                    icon = icons.get(icon) or icons.get(os.path.splitext(icon)[0]) or ""
                apps[app_id] = None if hidden or not argv else {
                    "id": hashlib.sha256(app_id.encode()).hexdigest()[:16], "name": e["Name"][:60],
                    "about": e.get("GenericName", "")[:60], "argv": argv, "icon": icon, "path": e.get("Path", "")}
    shown = {a["id"]: a for a in apps.values() if a}
    with _apps_lock:
        _desk_apps.update(at=time.monotonic(), apps=shown)
    return dict(shown)


def open_desk_app(app_id):
    app = desk_apps().get(app_id) if isinstance(app_id, str) else None
    if not app:
        raise ValueError("no such app on the PC")
    detach(app["argv"])
    return {"opened": app["name"]}


# --- Send to the PC: links, text and files ------------------------------------------------------

TEXT_SEND_MAX = 64 << 10
FILE_MAX = 8 << 30


def downloads_dir():
    ok, out = run(["xdg-user-dir", "DOWNLOAD"], 3)
    base = out if ok and out.startswith("/") and os.path.isdir(out) else os.path.join(HOME, "Downloads")
    return os.path.join(base, "From phone")


def clean_filename(name):
    """A plain file name: no folders, no control characters, no leading dots, 120 characters."""
    name = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if c.isprintable()).strip().lstrip(".").strip()
    stem, ext = os.path.splitext(name)
    ext = ext[:16]
    stem = stem[:120 - len(ext)]
    # A file system counts bytes (255), not characters; leave room for " 2".
    while stem and len((stem + ext).encode("utf-8", "replace")) > 240:
        stem = stem[:-1]
    return (stem + ext) or "file"


def keep_new(tmp, final):
    """Move tmp to final unless something is already there. True if it moved."""
    if os.path.lexists(final):
        return False
    try:
        os.link(tmp, final)  # unlike rename, never replaces a file that appeared meanwhile
    except FileExistsError:
        return False
    except OSError:
        os.rename(tmp, final)  # a file system without hard links
    return True


def notify(title, body=""):
    if shutil.which("notify-send"):
        run(["notify-send", "--app-name=Couch Command", "--", title, body], 3)


def set_clipboard(text):
    tools = ([["wl-copy"]] if os.environ.get("WAYLAND_DISPLAY") else []) \
        + [["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    for cmd in tools:
        if not shutil.which(cmd[0]):
            continue
        try:
            # These stay behind to serve the clipboard, so don't wait on their output.
            if subprocess.run(cmd, input=text.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=5).returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            continue
    raise RuntimeError("the PC has no clipboard tool (install wl-clipboard or xclip)")


def get_clipboard():
    tools = ([["wl-paste", "--no-newline", "--type", "text"]] if os.environ.get("WAYLAND_DISPLAY") else []) \
        + [["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard", "--output"]]
    for cmd in tools:
        if shutil.which(cmd[0]):
            ok, out = run(cmd, 4)
            if ok and out:
                return out[:TEXT_SEND_MAX]
    return ""


def can_clipboard():
    return any(shutil.which(c) for c in ("wl-copy", "xclip", "xsel"))


def send_route(path, data):
    if path == "/api/send/link":
        url = data.get("url")
        if not isinstance(url, str) or not HTTP_URL.fullmatch(url):
            raise ValueError("only http and https links open on the PC")
        detach(["xdg-open", url])
        return {}
    if path == "/api/send/text":
        text = data.get("text")
        if not isinstance(text, str) or not text or len(text) > TEXT_SEND_MAX:
            raise ValueError("nothing to copy")
        set_clipboard(text)
        return {}
    if path == "/api/send/clipboard":
        return {"text": get_clipboard()}
    return None


# --- PC power and health ------------------------------------------------------------------------

POWER = {"sleep": ["systemctl", "suspend"], "restart": ["systemctl", "reboot"], "off": ["systemctl", "poweroff"]}


def power_action(action, delay=1.5):
    """Lock now; the others after a moment, so the phone hears back first."""
    if action == "lock":
        if shutil.which("omarchy-system-lock"):
            ok, _ = run(["omarchy-system-lock"], 8)
        else:
            _, session = run(["loginctl", "show-user", str(os.getuid()), "-p", "Display", "--value"], 3)
            ok, _ = run(["loginctl", "lock-session", *([session] if session.isalnum() else [])], 5)
        if not ok:
            raise RuntimeError("the PC didn't lock")
        return {}
    if action not in POWER:
        raise ValueError("unknown power action")
    threading.Timer(delay, lambda: run(POWER[action])).start()
    return {}


def _read(path, limit=4096):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


_vitals_lock = threading.Lock()
_vitals = {"at": 0.0, "view": {}, "cpu": None}


def _hwmon_temp(names):
    for folder in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        if _read(f"{folder}/name").strip() in names:
            value = _read(f"{folder}/temp1_input").strip()
            if value.lstrip("-").isdigit():
                return round(int(value) / 1000)
    return None


def _reading(text):
    try:
        return float(text)  # some drivers say 47, some 47.56, some "[N/A]"
    except ValueError:
        return None


def _gpu():
    if shutil.which("nvidia-smi"):
        ok, out = run(["nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total",
                       "--format=csv,noheader,nounits"], 4)
        parts = [_reading(p) for p in out.splitlines()[0].split(",")] if ok and out else []
        if len(parts) == 4 and parts[0] is not None:
            load, temp, used, total = parts
            return {"load": round(load), "temp": round(temp) if temp is not None else None,
                    "memory": round(100 * used / total) if used is not None and total else None}
    for path in sorted(glob.glob("/sys/class/drm/card*/device/gpu_busy_percent")):
        load = _read(path).strip()
        if load.isdigit():
            return {"load": int(load), "temp": _hwmon_temp({"amdgpu"}), "memory": None}
    return None


def vitals():
    """How hard the PC is working. Read only while a phone looks at it."""
    with _vitals_lock:
        if time.monotonic() - _vitals["at"] < 1.5:
            return dict(_vitals["view"])
        first = _read("/proc/stat").split("\n", 1)[0].split()[1:9]
        now = [int(x) for x in first if x.isdigit()]
        cpu = None
        if len(now) >= 5:
            total, idle = sum(now), now[3] + now[4]
            if _vitals["cpu"] and total > _vitals["cpu"][0]:
                cpu = round(100 * (1 - (idle - _vitals["cpu"][1]) / (total - _vitals["cpu"][0])))
            _vitals["cpu"] = (total, idle)
        mem = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", _read("/proc/meminfo"), re.M))
        total_kb, free_kb = int(mem.get("MemTotal", 0)), int(mem.get("MemAvailable", 0))
        view = {"cpu": max(0, min(100, cpu)) if cpu is not None else None,
                "cpuTemp": _hwmon_temp({"k10temp", "zenpower", "coretemp"}),
                "memory": round(100 * (1 - free_kb / total_kb)) if total_kb else None,
                "memoryGb": round(total_kb / 1048576) if total_kb else None, "gpu": _gpu()}
        try:
            disk = shutil.disk_usage(HOME)
            view["diskFreeGb"] = round(disk.free / 1e9)
        except OSError:
            pass
        up = _read("/proc/uptime").split()
        view["uptime"] = int(float(up[0])) if up else None
        _vitals.update(at=time.monotonic(), view=view)
        return dict(view)


# --- the game running right now -------------------------------------------------------------------

_running_lock = threading.Lock()
_running = {"at": 0.0, "game": None, "pid": 0}


def _proc_table():
    """{pid: (parent, start ticks)} for this user's processes."""
    table, me = {}, os.getuid()
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != me:
                continue
            with open(f"/proc/{entry.name}/stat", "rb") as f:
                fields = f.read().rsplit(b")", 1)[1].split()
            table[int(entry.name)] = (int(fields[1]), int(fields[19]))
        except (OSError, IndexError, ValueError):
            continue
    return table


def _game_from_cmdline(raw):
    """A game id from a launcher's command line: Steam's reaper, Lutris's wrapper, Omakade."""
    args = raw.split(b"\0")
    if b"SteamLaunch" in args:
        m = re.search(rb"(?:^|\0)AppId=(\d{1,20})\0", raw)
        if m:
            n = int(m.group(1))
            return [f"steam:{n}", f"steam:{(n << 32) | 0x02000000}"] if n else []
    if args and os.path.basename(args[0]) == b"omakade" and b"--play" in args[:-1]:
        key = args[args.index(b"--play") + 1]
        return [f"emu:{int(hashlib.sha1(key).hexdigest()[:15], 16)}"] if key else []
    if raw.startswith(b"lutris-wrapper: "):
        return ["name:" + raw[16:].split(b"\0")[0].decode("utf-8", "replace").strip()]
    return []


def running_game(max_age=3.0):
    """{id, name, art, since} for a game launched from Steam, Lutris or Omakade, else None."""
    with _running_lock:
        if time.monotonic() - _running["at"] < max_age:
            return dict(_running["game"]) if _running["game"] else None
    game, game_pid = None, 0
    table = _proc_table()
    for pid in sorted(table):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                ids = _game_from_cmdline(f.read(8192))
        except OSError:
            continue
        if not ids:
            continue
        games = all_games()
        hit = next((g for i in ids for g in games
                    if g["id"] == i or (i.startswith("name:") and g["source"] == "Lutris"
                                        and g["name"].lower() == i[5:].lower())), None)
        if hit:
            boot = re.search(r"^btime (\d+)", _read("/proc/stat", 1 << 20), re.M)
            since = int(boot.group(1)) + table[pid][1] / os.sysconf("SC_CLK_TCK") if boot else time.time()
            game = {"id": hit["id"], "name": hit["name"], "art": bool(hit["art"]), "since": int(since)}
            game_pid = pid
            break
    with _running_lock:
        _running.update(at=time.monotonic(), game=game, pid=game_pid)
    return dict(game) if game else None


def close_game(force=False):
    """Ask the running game to quit (SIGTERM to everything its launcher started); force kills."""
    game = running_game(0)
    with _running_lock:
        # Another phone's poll may have looked again since. A pid of 0 would signal couchd itself.
        root = _running["pid"] if game and (_running["game"] or {}).get("id") == game["id"] else 0
    if not root:
        raise RuntimeError("no game is running")
    table, tree = _proc_table(), {root}
    grew = True
    while grew:
        more = {pid for pid, (parent, _) in table.items() if parent in tree} - tree
        tree |= more
        grew = bool(more)
    targets = tree - {root} or tree
    for pid in targets:
        try:
            os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
        except OSError:
            pass
    with _running_lock:
        _running["at"] = 0.0
    return {"closing": game["name"]}


# --- Scenes made on the phone -----------------------------------------------------------------------
# A scene is a name, an icon and a list of steps. A step can only be one of the kinds below, with
# checked values, so a saved scene can't do anything the rest of the app couldn't. There is no step
# that heats the Peak, and none that signs in to the PC.

SCENES = os.path.join(STATE_DIR, "scenes.json")
SCENES_MAX, STEPS_MAX = 24, 16
SCENE_ICONS = ("film", "game", "music", "moon", "sun", "couch", "party", "book", "bolt", "heart", "coffee", "star")
SCENE_COLORS = ("accent", "red", "orange", "yellow", "green", "cyan", "blue", "magenta")
_scenes_lock = threading.Lock()


def _want_text(raw, key, limit):
    v = raw.get(key)
    if not isinstance(v, str) or not v.strip() or len(v) > limit or not v.isprintable():
        raise ValueError(f"a step is missing its {key}")
    return v.strip()


def _want_range(raw, key, low, high):
    v = raw.get(key)
    if type(v) is not int or not low <= v <= high:
        raise ValueError(f"{key} is {low} to {high}")
    return v


def _want_one(raw, key, choices):
    if not isinstance(raw.get(key), str) or raw[key] not in choices:
        raise ValueError(f"unknown {key}")
    return raw[key]


STEP_CHECKS = {
    "tv_power": lambda r: {"on": _want_bool(r, "on")},
    "tv_input": lambda r: {"id": _want_text(r, "id", 64), "name": str(r.get("name") or "")[:40]},
    "tv_app": lambda r: {"name": _want_text(r, "name", 40)},
    "tv_volume": lambda r: {"value": _want_range(r, "value", 0, 100)},
    "tv_picture": lambda r: {"mode": _want_one(r, "mode", TV_PICTURE_MODES)},
    "tv_sound": lambda r: {"mode": _want_one(r, "mode", TV_SOUND_MODES)},
    "tv_sleep": lambda r: {"minutes": _want_range(r, "minutes", 0, 240)},
    "bedroom_power": lambda r: {"on": _want_bool(r, "on")},
    "night": lambda r: {"room": _want_one(r, "room", ("living", "bedroom"))},
    "desk": lambda r: {},
    "play": lambda r: {"id": _want_text(r, "id", 40), "name": str(r.get("name") or "")[:80]},
    "pc_app": lambda r: {"id": _want_text(r, "id", 32), "name": str(r.get("name") or "")[:60]},
    "pc_link": lambda r: {"url": _want_link(r)},
    "pc_volume": lambda r: {"value": _want_range(r, "value", 0, 100)},
    "pc_output": lambda r: {"id": _want_text(r, "id", 200), "name": str(r.get("name") or "")[:80]},
    "media": lambda r: {"action": _want_one(r, "action", ("play", "pause"))},
    "lights": lambda r: {"on": _want_bool(r, "on")},
    "lantern": lambda r: {"on": _want_bool(r, "on")},
    "power": lambda r: {"action": _want_one(r, "action", ("lock", "sleep"))},
    "wait": lambda r: {"seconds": _want_range(r, "seconds", 1, 600)},
}


def _want_link(raw):
    url = raw.get("url")
    if not isinstance(url, str) or not HTTP_URL.fullmatch(url):
        raise ValueError("a link step needs an http or https link")
    return url


def clean_step(raw):
    kind = raw.get("do") if isinstance(raw, dict) else None
    if not isinstance(kind, str) or kind not in STEP_CHECKS:
        raise ValueError("unknown step")
    return {"do": kind, **STEP_CHECKS[kind](raw)}


def clean_scene(raw):
    name = str(raw.get("name") or "").strip()
    if not 1 <= len(name) <= 32 or not name.isprintable():
        raise ValueError("give the scene a name, up to 32 characters")
    steps = raw.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= STEPS_MAX:
        raise ValueError(f"a scene has 1 to {STEPS_MAX} steps")
    return {"name": name, "icon": raw.get("icon") if raw.get("icon") in SCENE_ICONS else "star",
            "color": raw.get("color") if raw.get("color") in SCENE_COLORS else "accent",
            "steps": [clean_step(s) for s in steps]}


def load_scenes():
    saved = _read_json_file(SCENES)
    out = []
    for raw in saved.get("scenes", []) if isinstance(saved, dict) else []:
        try:
            if re.fullmatch(r"[0-9a-f]{8}", str(raw.get("id"))):
                out.append({"id": raw["id"], **clean_scene(raw)})
        except (ValueError, AttributeError):
            continue  # a hand-edited or older scene that no longer checks out
    return out


def write_private(path, obj):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def save_scene(data):
    scene = clean_scene(data)
    with _scenes_lock:
        scenes = load_scenes()
        wanted = data.get("id")
        if wanted:
            at = next((i for i, s in enumerate(scenes) if s["id"] == wanted), None)
            if at is None:
                raise ValueError("that scene is gone")
            scenes[at] = {"id": wanted, **scene}
        else:
            if len(scenes) >= SCENES_MAX:
                raise ValueError(f"that's the most scenes there is room for ({SCENES_MAX})")
            wanted = secrets.token_hex(4)
            scenes.append({"id": wanted, **scene})
        write_private(SCENES, {"scenes": scenes})
    return {"id": wanted}


def delete_scene(scene_id):
    with _scenes_lock:
        scenes = load_scenes()
        left = [s for s in scenes if s["id"] != scene_id]
        if len(left) == len(scenes):
            raise ValueError("that scene is gone")
        write_private(SCENES, {"scenes": left})
    TIMERS.drop(lambda t: t["what"].get("scene") == scene_id)
    return {}


def wake_tv():
    status = tv_status()
    if not status.get("online") or status.get("power") != "Active":
        tv("on")
        if not wait_for(lambda: tv_status().get("online"), 25, 1):
            raise RuntimeError("the TV did not wake up")


def _tv_ok(what, *args):
    result = tv(*args)
    if result != "ok":
        raise RuntimeError(result or f"the TV didn't take the {what}")


def do_step(cfg, s, say):
    kind = s["do"]
    if kind == "tv_power":
        say("Waking the TV" if s["on"] else "Turning the TV off")
        wake_tv() if s["on"] else tv("off")
    elif kind == "tv_input":
        say(f"Switching the TV to {s['name'] or s['id']}")
        switch_input(s["id"])
    elif kind == "tv_app":
        say(f"Opening {s['name']}")
        _tv_ok("app", "app", s["name"])
    elif kind == "tv_volume":
        say(f"TV volume {s['value']}")
        tv("volume", s["value"])
    elif kind == "tv_picture":
        say("Picture mode")
        if not tv_picture(s["mode"]):
            raise RuntimeError("the TV didn't take the picture mode")
    elif kind == "tv_sound":
        say("Sound mode")
        _tv_ok("sound mode", "sound", s["mode"])
    elif kind == "tv_sleep":
        say("Sleep timer")
        tv("sleep", s["minutes"])
    elif kind == "bedroom_power":
        say("Bedroom TV")
        bedroom_power(cfg, "on" if s["on"] else "off")
    elif kind == "night":
        if s["room"] == "bedroom":
            bedroom_stream_night(cfg, None)(say)
        else:
            (stream_night if cfg.get("game_night", "stream") == "stream" else game_night)(cfg, None)(say)
    elif kind == "desk":
        back_to_desk(cfg, False)(say)
    elif kind == "play":
        game = find_game(s["id"])
        if not game:
            raise RuntimeError(f"{s['name'] or 'the game'} isn't installed any more")
        say(f"Launching {game['name']}")
        launch_game(game)
    elif kind == "pc_app":
        say(f"Opening {s['name'] or 'an app'}")
        open_desk_app(s["id"])
    elif kind == "pc_link":
        say("Opening a link on the PC")
        detach(["xdg-open", s["url"]])
    elif kind == "pc_volume":
        say(f"PC volume {s['value']}%")
        sound_route("/api/sound/volume", {"value": s["value"]})
    elif kind == "pc_output":
        say(f"Sound to {s['name'] or 'the speakers'}")
        sound_route("/api/sound/output", {"id": s["id"]})
    elif kind == "media":
        say("Music on" if s["action"] == "play" else "Music off")
        if media_players(0) or s["action"] == "play":
            media_action({"action": s["action"]})
    elif kind == "lights":
        say("Lights on" if s["on"] else "Lights off")
        ok, _ = run(["omarchy-shell", "lights", "on" if s["on"] else "off"])
        if not ok:
            raise RuntimeError("the lights didn't answer")
    elif kind == "lantern":
        say("Peak lantern")
        peak_route("/api/peak/lantern", {"on": s["on"]})
    elif kind == "power":
        say("Locking the PC" if s["action"] == "lock" else "Sleeping the PC")
        power_action(s["action"], SLEEP_DELAY)
    elif kind == "wait":
        say(f"Waiting {s['seconds']} s")
        JOB.cancelled.wait(s["seconds"])


def run_scene(cfg, scene):
    """Runs every step; one that fails is reported at the end and doesn't stop the rest."""
    def work(say):
        failed, steps = [], scene["steps"]
        for i, s in enumerate(steps):
            if JOB.cancelled.is_set():
                raise RuntimeError("stopped")
            JOB.progress(i, len(steps))
            try:
                do_step(cfg, s, say)
            except Exception as e:  # keep going: a TV that is off shouldn't stop the lights
                failed.append(str(e)[:80] or e.__class__.__name__)
        if JOB.cancelled.is_set():
            raise RuntimeError("stopped")
        if failed:
            raise RuntimeError("; ".join(failed))
    return work


def start_what(what):
    """Start a saved scene or Goodnight: from the phone now, or from a timer later."""
    with _cfg_lock:
        cfg = load_config()
    if "scene" in what:
        scene = next((s for s in load_scenes() if s["id"] == what["scene"]), None)
        if not scene:
            raise ValueError("that scene is gone")
        name, work = scene["name"], run_scene(cfg, scene)
    else:
        name, work = "Goodnight", goodnight(cfg, what["goodnight"])
    if not JOB.start(name, work):
        raise RuntimeError("already busy with " + JOB.snapshot()["name"])


def clean_what(data):
    if isinstance(data.get("scene"), str):
        scene = next((s for s in load_scenes() if s["id"] == data["scene"]), None)
        if not scene:
            raise ValueError("that scene is gone")
        return scene["name"], {"scene": scene["id"]}
    parts = data.get("goodnight")
    if not isinstance(parts, dict):
        raise ValueError("a timer runs a scene or Goodnight")
    parts = {k: parts.get(k, False) for k in GOODNIGHT_PARTS}
    if not all(isinstance(v, bool) for v in parts.values()) or not any(parts.values()):
        raise ValueError("nothing ticked")
    return "Goodnight", {"goodnight": parts}


class Timers:
    """Scenes for later ("Goodnight in 45 minutes"). Kept on disk so a restart or an update
    doesn't lose one, and checked against the wall clock so sleep doesn't stretch them."""

    FILE = os.path.join(STATE_DIR, "timers.json")
    LATE = 300  # a PC that slept through one by more than this doesn't run it in the morning

    def __init__(self):
        self.lock = threading.Lock()
        self.items = []
        self.worker = None

    def load(self):
        saved = _read_json_file(self.FILE)
        with self.lock:
            for t in saved.get("timers", []) if isinstance(saved, dict) else []:
                if isinstance(t, dict) and isinstance(t.get("what"), dict) and _num(t.get("at")) \
                        and t["at"] > time.time() - self.LATE and re.fullmatch(r"[0-9a-f]{8}", str(t.get("id"))):
                    self.items.append({k: t[k] for k in ("id", "at", "what")} | {"name": str(t.get("name"))[:40]})
            self._wake_locked()

    def _wake_locked(self):
        if self.items and not (self.worker and self.worker.is_alive()):
            self.worker = threading.Thread(target=self.work, daemon=True)
            self.worker.start()

    def _save_locked(self):
        try:
            write_private(self.FILE, {"timers": self.items})
        except OSError:
            pass

    def add(self, name, minutes, what):
        with self.lock:
            others = [t for t in self.items if t["what"] != what]  # setting it again moves it
            if len(others) >= 5:
                raise ValueError("five timers are already set")
            self.items = others
            item = {"id": secrets.token_hex(4), "name": name, "at": time.time() + minutes * 60, "what": what}
            self.items.append(item)
            self._save_locked()
            self._wake_locked()
        return item["id"]

    def drop(self, match):
        with self.lock:
            left = [t for t in self.items if not match(t)]
            gone = len(self.items) - len(left)
            if gone:
                self.items = left
                self._save_locked()
        return gone

    def view(self):
        with self.lock:
            return [{"id": t["id"], "name": t["name"], "at": int(t["at"])}
                    for t in sorted(self.items, key=lambda t: t["at"])]

    def work(self):
        while True:
            now = time.time()
            with self.lock:
                if not self.items:
                    self.worker = None
                    return
                due = [t for t in self.items if t["at"] <= now]
            for t in due:
                if now - t["at"] < self.LATE:
                    try:
                        start_what(t["what"])
                    except RuntimeError:
                        continue  # another scene is running; try again in a second
                    except ValueError:
                        pass
                self.drop(lambda x, i=t["id"]: x["id"] == i)
            time.sleep(1)


TIMERS = Timers()


# --- pairing a phone with a QR code ---------------------------------------------------------------

PAIR_SECONDS = 300
_QR_ECC = (0, 10, 16, 26, 18, 24, 16)      # error-correction codewords per block, level M, versions 1-6
_QR_BLOCKS = (0, 1, 1, 1, 2, 2, 4)
_QR_TOTAL = (0, 26, 44, 70, 100, 134, 172)


def _gf_mul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = (a << 1) ^ (0x11D if a & 0x80 else 0)
        b >>= 1
    return r


def _rs_remainder(data, degree):
    div = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            div[j] = _gf_mul(div[j], root) ^ (div[j + 1] if j + 1 < degree else 0)
        root = _gf_mul(root, 2)
    rem = [0] * degree
    for b in data:
        factor = b ^ rem.pop(0)
        rem.append(0)
        rem = [r ^ _gf_mul(d, factor) for r, d in zip(rem, div)]
    return rem


def qr_matrix(text):
    """A QR code as rows of booleans (byte mode, level M, versions 1 to 6: up to 106 bytes)."""
    raw = text.encode()
    version = next((v for v in range(1, 7)
                    if len(raw) + 2 <= _QR_TOTAL[v] - _QR_ECC[v] * _QR_BLOCKS[v]), 0)
    if not version:
        raise ValueError("too long for this QR code")
    size, capacity = version * 4 + 17, _QR_TOTAL[version] - _QR_ECC[version] * _QR_BLOCKS[version]
    bits = "0100" + f"{len(raw):08b}" + "".join(f"{b:08b}" for b in raw)
    bits += "0" * min(4, capacity * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [0xEC if i % 2 == 0 else 0x11 for i in range(capacity - len(data))]

    blocks, count = [], _QR_BLOCKS[version]
    short, extra, at = capacity // count, capacity % count, 0
    for i in range(count):
        n = short + (1 if i >= count - extra else 0)
        blocks.append((data[at:at + n], _rs_remainder(data[at:at + n], _QR_ECC[version])))
        at += n
    words = [b[0][i] for i in range(short + 1) for b in blocks if i < len(b[0])]
    words += [b[1][i] for i in range(_QR_ECC[version]) for b in blocks]

    grid = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(x, y, dark):
        if 0 <= x < size and 0 <= y < size:
            grid[y][x], fixed[y][x] = bool(dark), True

    for i in range(size):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                put(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    if version > 1:
        c = size - 7
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                put(c + dx, c + dy, max(abs(dx), abs(dy)) != 1)

    def format_bits(mask):
        value = mask  # level M is 00
        rem = value
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        code = (value << 10 | rem) ^ 0x5412
        bit = [(code >> i) & 1 for i in range(15)]
        for i in range(6):
            put(8, i, bit[i])
        put(8, 7, bit[6])
        put(8, 8, bit[7])
        put(7, 8, bit[8])
        for i in range(9, 15):
            put(14 - i, 8, bit[i])
        for i in range(8):
            put(size - 1 - i, 8, bit[i])
        for i in range(8, 15):
            put(8, size - 15 + i, bit[i])
        put(8, size - 8, True)

    format_bits(0)
    stream = "".join(f"{w:08b}" for w in words)
    i, right, up = 0, size - 1, True
    while right >= 1:
        if right == 6:
            right = 5
        for v in range(size):
            y = size - 1 - v if up else v
            for x in (right, right - 1):
                if not fixed[y][x]:
                    grid[y][x] = i < len(stream) and stream[i] == "1"
                    i += 1
        right, up = right - 2, not up

    masks = (lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
             lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
             lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
             lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0)

    def penalty(g):
        score = 0
        for lines in (g, list(zip(*g))):
            for line in lines:
                text_line = "".join("1" if c else "0" for c in line)
                score += sum(len(m.group(0)) - 2 for m in re.finditer(r"0{5,}|1{5,}", text_line))
                score += 40 * len(re.findall(r"(?=10111010000|00001011101)", text_line))
        score += 3 * sum(g[y][x] == g[y][x + 1] == g[y + 1][x] == g[y + 1][x + 1]
                         for y in range(size - 1) for x in range(size - 1))
        dark = sum(map(sum, g)) * 100 / size / size
        return score + 10 * int(abs(dark - 50) / 5)

    best = None
    for n, flip in enumerate(masks):
        format_bits(n)
        g = [[c != (not fixed[y][x] and flip(x, y)) for x, c in enumerate(row)] for y, row in enumerate(grid)]
        score = penalty(g)
        if best is None or score < best[0]:
            best = (score, g)
    return best[1]


def new_pair_code():
    """A one-time code that signs a phone in. Only its hash is kept, for five minutes."""
    code = secrets.token_urlsafe(12)
    with _cfg_lock:
        cfg = load_config()
        now = time.time()
        live = {h: t for h, t in (cfg.get("pair") or {}).items() if _num(t) and t > now} \
            if isinstance(cfg.get("pair"), dict) else {}
        live = dict(list(live.items())[-4:])
        live[token_hash(code)] = int(now + PAIR_SECONDS)
        cfg["pair"] = live
        save_config(cfg)
    return code


def take_pair_code(cfg, code):
    """True once for a live code. The caller holds the config lock and saves cfg."""
    pairs = cfg.get("pair")
    if not isinstance(pairs, dict) or not isinstance(code, str) or not re.fullmatch(r"[\w-]{16}", code):
        return False
    until = _num(pairs.pop(token_hash(code), 0)) or 0
    return until > time.time()


# --- what this home has, and the phone's settings -------------------------------------------------

LAST_CALL_UNIT = os.path.join(HOME, ".config/systemd/user/last-call.service")
AGENT_BIN = os.path.join(HOME, ".local/share/omarchy/agent-accounts/bin")


def _have(*names):
    return any(shutil.which(n) or os.access(os.path.join(AGENT_BIN, n), os.X_OK) for n in names)


def capabilities(cfg):
    """Everything the phone needs to show only what this home really has."""
    driver = tv_driver(cfg)
    bedroom = bool(onn_host() or cfg.get("roku_host"))
    stream = bool(sunshine_uuid())
    night = {"living": driver == "plugin" and (stream or cfg.get("game_night") == "hdmi"),
             "bedroom": bool(onn_host()) and stream}
    hypr = bool(shutil.which("hyprctl"))
    claude, gemini = _have("claude"), _have("agy")
    switches = cfg.get("agent_switches") is not False
    return {"version": VERSION, "host": socket.gethostname().split(".")[0],
            "tv": driver != "none", "features": list(TV_FEATURES[driver]), "bedroom": bedroom,
            "names": {"living": cfg["living_name"], "bedroom": cfg["bedroom_name"]},
            "setup": {"driver": cfg["tv_driver"], "using": driver, "host": cfg["tv_host"],
                      "plugin": os.path.isfile(TV_BRIDGE)},
            "night": night, "party": driver == "plugin" and os.path.exists(LAST_CALL_UNIT),
            "input": os.access(UINPUT, os.W_OK), "screen": hypr and bool(shutil.which("grim")),
            "media": bool(shutil.which("busctl")), "sound": bool(shutil.which("pactl")),
            "clipboard": can_clipboard(), "peak": os.path.exists(PEAK_SOCKET),
            "lights": os.path.isdir(LIGHTS_PLUGIN),
            "agents": {"claude": switches and claude, "gemini": switches and gemini,
                       "usage": claude or gemini}}


def save_settings(data):
    changes = {}
    for key in ("living_name", "bedroom_name"):
        if key in data:
            v = data[key].strip() if isinstance(data[key], str) else ""
            if not 1 <= len(v) <= 24 or not v.isprintable():
                raise ValueError("a room name is 1 to 24 characters")
            changes[key] = v
    if "tv_driver" in data:
        if data["tv_driver"] not in ("auto", "roku", "android", "none"):
            raise ValueError("unknown TV type")
        changes["tv_driver"] = data["tv_driver"]
    if "tv_host" in data:
        host = data["tv_host"].strip() if isinstance(data["tv_host"], str) else ""
        if host and not (re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", host) and private(host)):
            raise ValueError("the TV's address looks like 192.168.1.20")
        changes["tv_host"] = host
    if changes.get("tv_driver") in ("roku", "android"):
        with _cfg_lock:
            saved_tv = load_config().get("tv_host")
        if not changes.get("tv_host", saved_tv):
            raise ValueError("the TV's address looks like 192.168.1.20")
    if not changes:
        raise ValueError("nothing to change")
    with _cfg_lock:
        cfg = load_config()
        cfg.update(changes)
        save_config(cfg)
    forget_main_tv()
    return {"caps": capabilities(cfg)}


def device_label(agent):
    """A User-Agent as a person would say it: "iPhone", "Chrome on Android"."""
    agent = str(agent or "")
    kind = next((label for pat, label in (
        (r"iPhone", "iPhone"), (r"iPad", "iPad"), (r"Android", "Android"), (r"Macintosh", "Mac"),
        (r"Windows", "Windows PC"), (r"CrOS", "Chromebook"), (r"Linux", "Linux PC")) if re.search(pat, agent)), "")
    browser = next((label for pat, label in (
        (r"Edg", "Edge"), (r"Firefox|FxiOS", "Firefox"), (r"SamsungBrowser", "Samsung Internet"),
        (r"Chrome|CriOS", "Chrome"), (r"Safari", "Safari")) if re.search(pat, agent)), "")
    if kind and browser:
        return f"{kind} · {browser}"
    return kind or browser or "Unknown device"


def device_list(cfg, mine):
    out = []
    for h, meta in cfg["tokens"].items():
        meta = meta if isinstance(meta, dict) else {}
        out.append({"id": h[:12], "name": device_label(meta.get("device")), "since": _safe_int(meta.get("since")),
                    "seen": int(_seen.get(h, 0)), "me": h == mine})
    return sorted(out, key=lambda d: (not d["me"], -max(d["seen"], d["since"])))


_seen = {}  # token hash -> when it last asked for something (since couchd started)


# --- theme -----------------------------------------------------------------------------
# "pc" is the desktop's own Omarchy theme. The others are for a phone that wants its own look, or
# a PC without Omarchy. Text colours are pushed until they are readable on any theme's background.

THEME_KEYS = ("background", "darker_background", "lighter_background", "foreground", "muted", "accent",
              "red", "orange", "yellow", "green", "cyan", "blue", "magenta", "selection")
LOOKS = {
    "midnight": {"background": "#151E26", "darker_background": "#0B1117", "lighter_background": "#253440",
                 "foreground": "#ECE5D8", "muted": "#88979F", "accent": "#F3B77B", "red": "#EF8D80",
                 "orange": "#EFA06A", "yellow": "#E8C877", "green": "#A9C59A", "cyan": "#86C5C4",
                 "blue": "#8DB4DE", "magenta": "#C79BC9", "selection": "#334D5D"},
    "black": {"background": "#0C0C0E", "darker_background": "#000000", "lighter_background": "#1E1F23",
              "foreground": "#F2F3F5", "muted": "#8A8D96", "accent": "#7CC4FF", "red": "#FF6B66",
              "orange": "#FF9F5A", "yellow": "#FFD166", "green": "#5FD38D", "cyan": "#5CD6D6",
              "blue": "#6EA8FF", "magenta": "#D08CFF", "selection": "#24405A"},
    "moss": {"background": "#16201A", "darker_background": "#0D1510", "lighter_background": "#26352B",
             "foreground": "#E6EDE3", "muted": "#8CA091", "accent": "#C5E07A", "red": "#F0857A",
             "orange": "#EBA468", "yellow": "#E9D06F", "green": "#86CF95", "cyan": "#7BCDBB",
             "blue": "#83B6E0", "magenta": "#C99FD6", "selection": "#35533F"},
    "daylight": {"mode": "light", "background": "#FFFFFF", "darker_background": "#E9EDF2",
                 "lighter_background": "#D9E0E8", "foreground": "#17212C", "muted": "#64717F",
                 "accent": "#1E5FD8", "red": "#C8372D", "orange": "#C05F12", "yellow": "#94700A",
                 "green": "#1F7F4B", "cyan": "#0F7A83", "blue": "#2B62C9", "magenta": "#8E3FB0",
                 "selection": "#C9DBF8"},
}


def _rgb(hex_color):
    return [int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]


def _luminance(hex_color):
    parts = [c / 255 for c in _rgb(hex_color)]
    parts = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(a, b):
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def readable(color, on, want):
    """color, moved toward white or black just far enough to reach `want` contrast on `on`."""
    goal = 255 if _luminance(on) < 0.2 else 0
    for step in range(0, 21):
        c = "#" + "".join(f"{round(v + (goal - v) * step / 20):02x}" for v in _rgb(color))
        if contrast(c, on) >= want:
            return c
    return "#ffffff" if goal else "#000000"


def theme_colors(look="pc"):
    if look in LOOKS:
        return dict(LOOKS[look])
    text = _read(THEME, 64 << 10)
    colors = dict(LOOKS["midnight"])
    colors.update((k, v) for k, v in re.findall(r'^\s*([a-z_]+)\s*=\s*"(#[0-9A-Fa-f]{6})"', text, re.M)
                  if k in THEME_KEYS)
    mode = re.search(r'^\s*mode\s*=\s*"(\w+)"', text, re.M)
    colors["mode"] = mode.group(1) if mode else "dark"
    return colors


def theme_css(look="pc"):
    c = theme_colors(look)
    light = c.get("mode") == "light"
    # Text has to read on the busiest surface it's drawn on: style.css's --s2, 11% ink over the page.
    ground = "#" + "".join(f"{round(b + (f - b) * 0.11):02x}"
                           for b, f in zip(_rgb(c["darker_background"]), _rgb(c["foreground"])))
    lines = [f"--{k.replace('_', '-')}: {c[k]};" for k in THEME_KEYS]
    lines.append(f"--ink-2: {readable(c['muted'], ground, 4.6)};")
    lines.append(f"--accent-ink: {readable(c['accent'], ground, 4.6)};")
    lines.append(f"--red-ink: {readable(c['red'], ground, 4.6)};")
    lines.append(f"--on-accent: {max(('#ffffff', '#0b0b0d'), key=lambda t: contrast(t, c['accent']))};")
    for k in ("red", "orange", "yellow", "green", "cyan", "blue", "magenta"):
        lines.append(f"--hue-{k}: {readable(c[k], ground, 3.2)};")
    lines.append(f"--hue-accent: {readable(c['accent'], ground, 3.2)};")
    if light:  # cards rise towards white; in the dark they rise towards the text colour
        lines.append("--card: " + "#" + "".join(f"{round(b + (255 - b) * 0.72):02x}" for b in _rgb(c["darker_background"])) + ";")
    lines.append(f"color-scheme: {'light' if light else 'dark'};")
    return ":root {\n  " + "\n  ".join(lines) + "\n}\n"


def theme_stamp():
    """Changes when the desktop's theme does, so an open phone can follow it."""
    try:
        st = os.stat(THEME)
        return f"{st.st_mtime_ns:x}{st.st_size:x}"[-16:]
    except OSError:
        return ""


def web_stamp():
    """Changes when this app's own files do, so a phone that had it open takes the new version."""
    try:
        return f"{max(e.stat().st_mtime_ns for e in os.scandir(WEB)):x}"
    except (OSError, ValueError):
        return ""


# --- HTTP ------------------------------------------------------------------------------

class Limiter:
    """Wrong PINs: 5 per phone per 10 minutes, 20 in total."""

    def __init__(self):
        self.lock = threading.Lock()
        self.fails = []

    def blocked(self, ip):
        now = time.monotonic()
        with self.lock:
            self.fails = [(t, i) for t, i in self.fails if now - t < 600]
            mine = sum(1 for _, i in self.fails if i == ip)
            return mine >= 5 or len(self.fails) >= 20

    def fail(self, ip):
        now = time.monotonic()
        with self.lock:
            self.fails = [(t, i) for t, i in self.fails if now - t < 600]
            self.fails.append((now, ip))


LIMITER = Limiter()

# Covers and the web UI. Anything larger is refused instead of read whole:
# a cover path can point at a giant file, and reading it would kill couchd.
SERVE_MAX = 8 << 20


def read_capped(path, limit):
    """Bytes of a regular file that fits in limit, or None.

    Stats first and never reads more than limit + 1 bytes, so a huge cover
    or web file cannot be pulled into memory.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        data = os.read(fd, limit + 1)
        if len(data) > limit:
            return None
        return data
    except OSError:
        return None
    finally:
        os.close(fd)


# Tailscale hands out addresses from the carrier-grade NAT block, which Python
# does not count as private. The PC sits behind the home router with no port
# forwarded, so these can only arrive over the tailnet.
TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


@functools.lru_cache(maxsize=256)
def private(ip):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    tailnet = TAILNET_V4 if addr.version == 4 else TAILNET_V6
    return addr.is_private or addr.is_loopback or addr in tailnet


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "CouchCommand"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("COUCH_DEBUG"):
            super().log_message(fmt, *args)

    # responses

    def send(self, code, body=b"", ctype="application/json", headers=()):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if not any(k.lower() == "cache-control" for k, _ in headers):
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj, code=200, headers=()):
        self.send(code, json.dumps(obj), headers=headers)

    def error(self, code, text):
        self.json({"ok": False, "error": text}, code)

    # auth

    def cookie_token(self):
        cookies = self.headers.get("Cookie", "")
        m = _COOKIE_RE.search(cookies)
        return m.group(1) if m else ""

    def authed(self):
        tok = self.cookie_token()
        if not tok:
            return False
        h = token_hash(tok)
        with _cfg_lock:
            tokens = load_config()["tokens"]
        now = time.time()
        matched = None
        for k, meta in tokens.items():
            if isinstance(k, str) and hmac.compare_digest(h, k):
                matched = meta
        if matched is None:
            return False
        _seen[h] = now
        since = matched.get("since") if isinstance(matched, dict) else None
        if not isinstance(since, bool) and isinstance(since, (int, float)) and math.isfinite(since) and now - since > TOKEN_AGE:
            return False
        return True

    def body(self, limit=4096):
        # Always consume the body first so a rejected request never leaves bytes
        # on the keep-alive connection to be parsed as the next request.
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise ValueError("Transfer-Encoding not supported")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 <= n <= limit:
            self.close_connection = True
            raise ValueError("bad request size")
        raw = self.rfile.read(n)
        if self.headers.get("X-Couch") != "1":
            raise PermissionError("missing X-Couch header")
        data = json.loads(raw or b"{}")
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data

    # routing

    def gate(self):
        if not private(self.client_address[0]):
            self.error(403, "home network only")
            return False
        return True

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self.gate():
            return
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        if path == "/theme.css":
            return self.send(200, theme_css((query.get("look") or ["pc"])[0]), "text/css; charset=utf-8")
        if not path.startswith("/api/"):
            return self.static(path)
        if path == "/api/me":
            me = {"ok": True, "authed": self.authed()}
            if self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                # For couch-update on this PC: don't restart in the middle of a scene.
                me["busy"] = JOB.snapshot()["running"]
            return self.json(me)
        if not self.authed():
            return self.error(401, "sign in first")
        if path == "/api/state":
            return self.json(self.state())
        if path == "/api/caps":
            with _cfg_lock:
                cfg = load_config()
            return self.json({"ok": True, **capabilities(cfg)})
        if path == "/api/now":
            return self.json({"ok": True, "job": JOB.snapshot(), "timers": TIMERS.view(), "game": running_game(),
                              "media": media_players(), "theme": theme_stamp(), "web": web_stamp()})
        if path == "/api/sound":
            return self.json({"ok": True, **sound_view()})
        if path == "/api/vitals":
            return self.json({"ok": True, **vitals()})
        if path == "/api/scenes":
            return self.json({"ok": True, "scenes": load_scenes(), "timers": TIMERS.view()})
        if path == "/api/devices":
            with _cfg_lock:
                cfg = load_config()
            return self.json({"ok": True, "devices": device_list(cfg, token_hash(self.cookie_token()))})
        if path == "/api/pcapps":
            apps = sorted(desk_apps("fresh" in query).values(), key=lambda a: a["name"].lower())
            return self.json({"ok": True, "apps": [{"id": a["id"], "name": a["name"], "about": a["about"],
                                                    "icon": bool(a["icon"])} for a in apps]})
        m = re.fullmatch(r"/api/pcapps/icon/([0-9a-f]{16})", path)
        if m:
            icon = (desk_apps().get(m.group(1)) or {}).get("icon")
            data = read_capped(icon, 1 << 20) if icon else None
            if data is None:
                return self.error(404, "no icon")
            kind = "image/svg+xml" if icon.endswith(".svg") else image_type(data)
            return self.send(200, data, kind or "application/octet-stream",
                             headers=[("Cache-Control", "private, max-age=86400")])
        m = re.fullmatch(r"/api/media/art/([0-9a-f]{20})", path)
        if m:
            data, kind = media_art(m.group(1))
            if data is None:
                return self.error(404, "no art")
            return self.send(200, data, kind, headers=[("Cache-Control", "private, max-age=86400")])
        if path == "/api/peak":
            return self.json({"ok": True, "peak": peak_card()})
        if path == "/api/goodnight":
            return self.json({"ok": True, **goodnight_options()})
        if path == "/api/agents":
            with _cfg_lock:
                cfg = load_config()
            return self.json({"ok": True, "claude": claude_remote(cfg),
                              "gemini": gemini_remote(cfg), "usage": agent_usage()})
        if path == "/api/pc/monitors":
            return self.json({"ok": True, **pc_monitors()})
        if path == "/api/pc/ws":
            return self.pc_ws()
        if path == "/api/pc/screen/frame":
            return self.screen_frame()
        if path == "/api/pc/screen/stream":
            return self.screen_stream()
        if path == "/api/games":
            fresh = "fresh" in urllib.parse.urlsplit(self.path).query
            games = [{k: g[k] for k in ("id", "name", "source", "played")} | {"art": bool(g["art"])}
                     | ({"minutes": g["minutes"]} if g.get("minutes") else {})
                     | ({"emu": True} if g.get("emu") else {}) for g in all_games(fresh=fresh)]
            return self.json({"ok": True, "games": games})
        if path == "/api/bedroom":
            with _cfg_lock:
                cfg = load_config()
            return self.json({"ok": True, **bedroom_state(cfg)})
        if path == "/api/bedroom/nowplaying":
            return self.json({"ok": True, "nowPlaying": onn_now_playing()})
        if path == "/api/bedroom/apps":
            try:
                return self.json({"ok": True, "apps": onn_apps("fresh" in urllib.parse.urlsplit(self.path).query)})
            except RuntimeError as e:
                return self.json({"ok": False, "apps": [], "error": str(e)})
        if path == "/api/apps":
            try:
                return self.json({"ok": True, "apps": json.loads(tv("apps"))})
            except (RuntimeError, ValueError) as e:
                return self.json({"ok": False, "apps": [], "error": str(e)})
        m = re.fullmatch(r"/api/art/((?:steam|lutris|emu):\d+)", path)
        if m:
            g = find_game(m.group(1))
            if not g or not g["art"]:
                return self.error(404, "no art")
            data = read_capped(g["art"], SERVE_MAX)
            if data is None:
                return self.error(404, "no art")
            return self.send(200, data, mimetypes.guess_type(g["art"])[0] or "image/jpeg",
                             headers=[("Cache-Control", "private, max-age=86400")])
        self.error(404, "not found")

    def do_POST(self):
        if not self.gate():
            self.close_connection = True
            return
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/send/file":
            return self.receive_file()
        try:
            data = self.body(TEXT_SEND_MAX * 6 if path == "/api/send/text" else 16384
                             if path == "/api/scenes/save" else 4096)
        except PermissionError as e:
            return self.error(403, str(e))
        except ValueError as e:
            return self.error(400, str(e))
        if path == "/api/login":
            return self.login(data)
        if not self.authed():
            return self.error(401, "sign in first")
        if path == "/api/logout":
            return self.logout()
        try:
            result = self.action(path, data)
        except (RuntimeError, ValueError, KeyError, TypeError, OverflowError) as e:
            return self.error(400, str(e))
        except OSError as e:  # a missing program or a full disk: say so, don't drop the connection
            return self.error(400, f"the PC couldn't do that ({e.strerror or e}: {e.filename or 'no file'})")
        if result is None:
            return self.error(404, "not found")
        self.json({"ok": True, **result})

    def login(self, data):
        ip = self.client_address[0]
        pin = str(data.get("pin", ""))
        token, refused = "", None
        # The limit is checked and counted under one lock, so guesses sent all at once
        # can't all get past it before the first one is counted.
        with _cfg_lock:
            if LIMITER.blocked(ip):
                refused = (429, "too many wrong PINs, try again in a few minutes")
            else:
                cfg = load_config()
                # Check every PIN so the time taken doesn't hint which one matched.
                matches = [hmac.compare_digest(pin.encode("utf-8", "replace"), p.encode()) for p in all_pins(cfg)]
                if "code" in data:
                    if not take_pair_code(cfg, data["code"]):
                        refused = (403, "that code was used or ran out; make a new one")
                elif not any(matches):
                    refused = (403, "wrong PIN")
                if refused:
                    LIMITER.fail(ip)
                else:
                    token = secrets.token_hex(32)
                    cfg["tokens"][token_hash(token)] = {
                        "device": (self.headers.get("User-Agent") or "")[:120], "since": int(time.time())}
                    save_config(cfg)
        if refused:
            return self.error(*refused)
        cookie = f"{COOKIE}={token}; Max-Age={TOKEN_AGE}; Path=/; HttpOnly; SameSite=Strict"
        self.json({"ok": True}, headers=[("Set-Cookie", cookie)])

    def receive_file(self):
        """POST /api/send/file?name=...: the raw file, streamed into Downloads/From phone."""
        self.close_connection = True  # a refused upload leaves its bytes unread
        if self.headers.get("X-Couch") != "1":
            return self.error(403, "missing X-Couch header")
        if not self.authed():
            return self.error(401, "sign in first")
        try:
            size = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            size = -1
        if self.headers.get("Transfer-Encoding") or not 0 <= size <= FILE_MAX:
            return self.error(400, "that file is too big to send")
        name = clean_filename((urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("name") or [""])[0])
        folder = downloads_dir()
        tmp = os.path.join(folder, f".couch-{secrets.token_hex(6)}.part")
        try:
            os.makedirs(folder, exist_ok=True)
            if shutil.disk_usage(folder).free < size + (512 << 20):
                return self.error(400, "the PC doesn't have room for that")
            self.connection.settimeout(60)  # a phone that walked off mid-upload
            with open(tmp, "xb") as f:
                left = size
                while left:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise ConnectionResetError
                    f.write(chunk)
                    left -= len(chunk)
            stem, ext = os.path.splitext(name)
            for n in range(1, 1000):
                final = os.path.join(folder, name if n == 1 else f"{stem} {n}{ext}")
                if keep_new(tmp, final):
                    break
            else:
                return self.error(400, "too many files with that name")
        except (ConnectionResetError, BrokenPipeError, TimeoutError):
            return None
        except OSError as e:
            return self.error(400, f"couldn't save it ({e.strerror or e})")
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        notify("From your phone", os.path.basename(final))
        self.json({"ok": True, "name": os.path.basename(final)}, headers=[("Connection", "close")])

    def logout(self):
        tok = self.cookie_token()
        if tok:
            h = token_hash(tok)
            with _cfg_lock:
                cfg = load_config()
                if cfg["tokens"].pop(h, None) is not None:
                    save_config(cfg)
        cookie = f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"
        self.json({"ok": True}, headers=[("Set-Cookie", cookie)])

    def state(self):
        with _cfg_lock:
            cfg = load_config()
        tv = tv_status()
        tv_on = tv_display_on()
        is_streaming = streaming()
        return {"ok": True, "tv": tv, "tvDisplay": tv_on, "tvCable": tv_on or tv_cable_connected(tv),
                "audio": audio_target(), "stream": is_streaming, "streamRoom": stream_room(is_streaming),
                "streamApps": sunshine_apps(), "gameNight": cfg.get("game_night", "stream"),
                "inputs": {"pc": cfg["pc_input"], "streamer": cfg["streamer_input"], "ps5": ps5_input(cfg, tv)},
                "job": JOB.snapshot()}

    def action(self, path, data):
        with _cfg_lock:
            cfg = load_config()
        if path == "/api/tv":
            act = data.get("action")
            if act in ("up", "down"):
                tv_nudge(cfg, act)
            elif act in ("on", "off", "power", "mute"):
                tv(act)
            elif act == "volume":
                tv("volume", max(0, min(100, int(data.get("value", 0)))))
            else:
                raise ValueError("unknown TV action")
            return {}
        if path == "/api/tv/input":
            if data.get("manual"):
                # The Input sheet: just switch the TV, like the input button on its own
                # remote. No PC display or sound steps (the watcher still tidies up if the
                # PC's input is left while the PC is on the TV).
                target = str(data.get("id") or "")
                if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", target):
                    raise ValueError("bad input")
                switch_input(target)
                return {"input": target}
            raw_id = data.get("id")
            if raw_id == "ps5":
                target = ps5_input(cfg)
                if not target:
                    raise ValueError("Can't find the PS5 on the TV's inputs yet. Turn the PS5 on once "
                                     "so the TV names its input, or set ps5_input in config.json")
            elif isinstance(raw_id, str):
                target = {"pc": cfg["pc_input"], "streamer": cfg["streamer_input"]}.get(raw_id, raw_id)
            else:
                raise ValueError("bad input")
            if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", str(target or "")):
                raise ValueError("bad input")
            if raw_id != "ps5" and target == cfg["pc_input"]:
                pc_on_tv(True, cfg)  # display + sound, then makes sure the TV shows the PC
                return {"input": target}
            leaving_pc = target == cfg["streamer_input"] or raw_id == "ps5"
            if leaving_pc:
                off_pc()
            switch_input(target)
            if leaving_pc and tv_display_on():
                pc_on_tv(False, cfg)  # right away, not on the watcher's next look
            return {"input": target}
        if path == "/api/tv/findremote":
            find_remote()
            return {}
        if path == "/api/tv/key":
            key = data.get("key")
            if key not in KEYS:
                raise ValueError("unknown key")
            if data.get("menus") is True:
                if tv_driver(cfg) != "plugin" or key not in TV_BUTTONS:
                    raise ValueError("that button doesn't work the TV's own menus")
                tv_button(key)
                return {}
            tv("key", f"{key}_long" if data.get("long") else key)
            return {}
        if path == "/api/tv/app":
            name = str(data.get("name", ""))[:40]
            result = tv("app", name)
            if result != "ok":
                raise RuntimeError(result or "could not open the app")
            return {}
        if path == "/api/tv/type":
            text = str(data.get("text", ""))[:200]
            if text:
                tv("type", text)
            return {}
        if path == "/api/tv/link":
            url = data.get("url")
            if not isinstance(url, str) or not HTTP_URL.fullmatch(url):
                raise ValueError("only http and https links open on the TV")
            result = tv("link", url)
            if result != "ok":
                raise RuntimeError(result or "could not open the link")
            schedule_browser_fullscreen(streamer_host(), "Streamer", url)
            return {}
        if path == "/api/tv/sleep":
            minutes = data.get("minutes")
            if type(minutes) is not int or not 0 <= minutes <= 240:
                raise ValueError("sleep timer is 0 to 240 minutes")
            tv("sleep", minutes)
            return {"minutes": minutes}
        if path == "/api/tv/screen":
            tv("picture")
            return {}
        if path == "/api/tv/backlight":
            level = data.get("level")
            if type(level) is not int or not 0 <= level <= 100:
                raise ValueError("backlight is 0 to 100")
            tv("backlight", level)
            return {"backlight": level}
        if path == "/api/tv/sound":
            mode = data.get("mode")
            if not isinstance(mode, str) or mode not in TV_SOUND_MODES:
                raise ValueError("unknown sound mode")
            result = tv("sound", mode)
            if result != "ok":
                raise RuntimeError(result or "could not set sound mode")
            return {"soundMode": mode}
        if path == "/api/tv/picture":
            mode = data.get("mode")
            if not isinstance(mode, str) or mode not in TV_PICTURE_MODES:
                raise ValueError("unknown picture mode")
            if not tv_picture(mode):
                raise RuntimeError("could not set picture mode")
            if mode == (cfg.get("movie_picture") or "filmMaker") and os.path.exists(PICTURE_FLAG):
                try:
                    os.remove(PICTURE_FLAG)
                except FileNotFoundError:
                    pass
            return {"pictureMode": mode}
        if path == "/api/display":
            set_tv_display(bool(data.get("tv")))
            return {"tvDisplay": tv_display_on()}
        if path == "/api/pc-on-tv":
            pc_on_tv(bool(data.get("on")), cfg)
            return {"tvDisplay": tv_display_on(), "audio": audio_target()}
        if path == "/api/audio":
            if data.get("to") not in AUDIO:
                raise ValueError("audio goes to tv or desk")
            set_audio(data["to"])
            return {"audio": audio_target()}
        if path == "/api/launch":
            game = find_game(str(data.get("id", "")))
            if not game:
                raise ValueError("no such game")
            launch_game(game)
            return {"launched": game["name"]}
        if path == "/api/gamenight":
            game = None
            if data.get("id"):
                game = find_game(str(data["id"]))
                if not game:
                    raise ValueError("no such game")
            room = data.get("room") or "living"
            if room not in ("living", "bedroom"):
                raise ValueError("room is living or bedroom")
            app = data.get("app")
            if app is not None:
                if not isinstance(app, str) or not re.fullmatch(r"[\w .\-]{1,40}", app):
                    raise ValueError("bad Sunshine app name")
            if room == "bedroom":
                scene = bedroom_stream_night(cfg, game, app)
                label = "Bedroom Game Night"
            elif app is not None:
                scene = stream_night(cfg, game, app)
                label = "Game Night"
            else:
                night = stream_night if cfg.get("game_night", "stream") == "stream" else game_night
                scene = night(cfg, game)
                label = "Game Night"
            if not JOB.start(label, scene):
                raise RuntimeError("already busy with " + JOB.snapshot()["name"])
            return {}
        if path == "/api/party":
            if not JOB.start("Party Night", party_night(cfg)):
                raise RuntimeError("already busy with " + JOB.snapshot()["name"])
            return {}
        if path.startswith("/api/pc/"):
            return pc_route(path, data)
        if path == "/api/media":
            return media_action(data)
        if path.startswith("/api/sound/"):
            return sound_route(path, data)
        if path == "/api/pcapps/open":
            return open_desk_app(data.get("id"))
        if path.startswith("/api/send/"):
            return send_route(path, data)
        if path == "/api/power":
            return power_action(data.get("action"))
        if path == "/api/game/close":
            return close_game(data.get("force") is True)
        if path == "/api/scenes/save":
            return save_scene(data)
        if path == "/api/scenes/delete":
            return delete_scene(data.get("id"))
        if path == "/api/scenes/run":
            start_what(clean_what(data)[1])
            return {}
        if path == "/api/scenes/stop":
            JOB.cancelled.set()
            return {}
        if path == "/api/timers/add":
            minutes = data.get("minutes")
            if type(minutes) is not int or not 1 <= minutes <= 720:
                raise ValueError("a timer is 1 minute to 12 hours")
            name, what = clean_what(data)
            return {"id": TIMERS.add(name, minutes, what)}
        if path == "/api/timers/cancel":
            if not TIMERS.drop(lambda t: t["id"] == data.get("id")):
                raise ValueError("that timer already went off")
            return {}
        if path == "/api/devices/revoke":
            wanted = data.get("id")
            with _cfg_lock:
                cfg = load_config()
                hits = [h for h in cfg["tokens"] if isinstance(wanted, str) and h[:12] == wanted]
                if not hits:
                    raise ValueError("that phone is already signed out")
                for h in hits:
                    del cfg["tokens"][h]
                save_config(cfg)
            return {}
        if path == "/api/pair":
            url = f"http://{_guess_lan_ip()}:{self.server.server_address[1]}/#pair={new_pair_code()}"
            return {"url": url.split("#")[0], "seconds": PAIR_SECONDS,
                    "rows": ["".join("1" if c else "0" for c in row) for row in qr_matrix(url)]}
        if path == "/api/settings":
            return save_settings(data)
        if path == "/api/tv/find":
            return {"found": find_rokus()}
        if path == "/api/agents/claude":
            if not isinstance(data.get("on"), bool):
                raise ValueError("on is true or false")
            return {"claude": claude_remote_set(cfg, data["on"])}
        if path == "/api/agents/gemini":
            if not isinstance(data.get("on"), bool):
                raise ValueError("on is true or false")
            return {"gemini": gemini_remote_set(cfg, data["on"])}
        if path == "/api/goodnight":
            parts = {k: data.get(k, False) for k in GOODNIGHT_PARTS}
            if not all(isinstance(v, bool) for v in parts.values()):
                raise ValueError("Goodnight parts are true or false")
            if not any(parts.values()):
                raise ValueError("nothing ticked")
            if not JOB.start("Goodnight", goodnight(cfg, parts)):
                raise RuntimeError("already busy with " + JOB.snapshot()["name"])
            return {}
        if path == "/api/desk":
            room = data.get("room") or "living"
            if room not in ("living", "bedroom"):
                raise ValueError("room is living or bedroom")
            label = "Ending bedroom stream" if room == "bedroom" else "Back to desk"
            scene = back_to_desk(cfg, bool(data.get("tvOff")), room) if room != "living" else back_to_desk(cfg, bool(data.get("tvOff")))
            if not JOB.start(label, scene):
                raise RuntimeError("already busy with " + JOB.snapshot()["name"])
            return {}
        if path.startswith("/api/bedroom/"):
            return bedroom_route(path, data)
        # The Peak: profile, stop and lights. There is no route that heats it.
        if path.startswith("/api/peak/"):
            return peak_route(path, data)
        return None

    def _screen_params(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        raw_mon = (qs.get("monitor") or [""])[0].strip() or None
        hd = (qs.get("hd") or [""])[0] == "1"
        return _find_monitor(raw_mon), hd

    def screen_frame(self):
        mon, hd = self._screen_params()
        if not mon:
            return self.error(404, "monitor not found")
        try:
            frame = capture_screen(mon["name"], hd=hd)
        except RuntimeError as e:
            return self.error(503, str(e))
        self.send(200, frame, "image/jpeg")

    def pc_ws(self):
        """Full-duplex WebSocket for PC live screen frames, instant monitor swaps, and input."""
        origin = self.headers.get("Origin")
        if origin:
            host = (self.headers.get("Host") or "").strip().lower()
            orig_host = urllib.parse.urlsplit(origin).netloc.strip().lower()
            if not host or orig_host != host:
                return self.error(403, "cross-origin websocket rejected")
        upgrade = (self.headers.get("Upgrade") or "").strip().lower()
        ws_key = (self.headers.get("Sec-WebSocket-Key") or "").strip()
        if upgrade != "websocket" or not ws_key:
            return self.error(400, "websocket upgrade required")
        accept = base64.b64encode(hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()).decode("ascii")
        self.close_connection = True
        self.wfile.write(
            b"HTTP/1.1 101 Switching Protocols\r\n"
            b"Upgrade: websocket\r\n"
            b"Connection: Upgrade\r\n"
            + f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode("ascii")
        )
        self.wfile.flush()

        conn = self.connection
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        write_lock = threading.Lock()
        sess_cond = threading.Condition()
        now = time.monotonic()
        sess = {
            "closed": False,
            "key": None,
            "ch": None,
            "gen": 0,
            "sent_seq": 0,
            "unacked": [],
            "sent_at": 0.0,
            "last_seen": now,
        }

        def wake_all(old_ch=None):
            with sess_cond:
                sess_cond.notify_all()
            if old_ch is not None:
                with old_ch["cond"]:
                    old_ch["cond"].notify_all()

        def handle_msg(msg):
            if not isinstance(msg, dict):
                return
            kind = msg.get("type")
            if kind == "watch":
                raw_mon = msg.get("monitor")
                mon = _find_monitor(raw_mon if isinstance(raw_mon, str) and raw_mon else None)
                if not mon:
                    _ws_send_json(conn, write_lock, {"type": "monitors", **pc_monitors()})
                    _ws_send_json(conn, write_lock, {"type": "error", "error": "monitor not found"})
                    return
                hd = bool(msg.get("hd"))
                raw_gen = msg.get("gen")
                with sess_cond:
                    old_key = sess["key"]
                    old_ch = sess["ch"]
                    gen = raw_gen if (type(raw_gen) is int and 0 <= raw_gen < (1 << 32)) else ((sess["gen"] + 1) & 0xFFFFFFFF)
                new_key, new_ch = SCREEN_HUB.switch(old_key, mon["name"], hd=hd)
                with sess_cond:
                    sess["key"] = new_key
                    sess["ch"] = new_ch
                    sess["gen"] = gen
                    sess["sent_seq"] = 0
                    sess["unacked"] = []
                    sess["sent_at"] = 0.0
                wake_all(old_ch)
                if msg.get("focus"):
                    try:
                        pc_focus_monitor(mon["name"])
                    except (ValueError, RuntimeError):
                        pass
                _, _, bw, bh = _logical_box(mon)
                _ws_send_json(conn, write_lock, {
                    "type": "watching",
                    "monitor": mon["name"],
                    "label": _monitor_label(mon),
                    "hd": hd,
                    "gen": gen,
                    "width": int(round(bw)),
                    "height": int(round(bh)),
                })
                return
            if kind == "pause":
                with sess_cond:
                    old_key = sess["key"]
                    old_ch = sess["ch"]
                    sess["key"] = None
                    sess["ch"] = None
                if old_key is not None:
                    SCREEN_HUB.unsubscribe(old_key)
                wake_all(old_ch)
                return
            if kind == "ack":
                seq = msg.get("seq")
                gen = msg.get("gen")
                ch_to_wake = None
                if type(seq) is int and seq >= 0:
                    with sess_cond:
                        if gen is None or gen == sess["gen"]:
                            sess["unacked"] = [s for s in sess["unacked"] if s > seq]
                            ch_to_wake = sess["ch"]
                            sess_cond.notify_all()
                if ch_to_wake is not None:
                    with ch_to_wake["cond"]:
                        ch_to_wake["cond"].notify_all()
                return
            if kind == "monitors":
                _ws_send_json(conn, write_lock, {"type": "monitors", **pc_monitors()})
                return
            if kind == "ping":
                _ws_send_json(conn, write_lock, {"type": "pong", "t": msg.get("t", 0)})
                return
            if kind in ("move", "button", "point", "key", "text", "focus", "pointer"):
                res = pc_route(f"/api/pc/{kind}", msg)
                if kind == "pointer" and isinstance(res, dict):
                    _ws_send_json(conn, write_lock, {"type": "pointer", **res})
                elif kind == "text" and isinstance(res, dict) and res.get("skipped"):
                    _ws_send_json(conn, write_lock, {"type": "text_result", **res})
                return

        def reader():
            frag = bytearray()
            frag_op = 0
            try:
                while True:
                    fin, op, payload = _ws_read_frame(conn)
                    with sess_cond:
                        sess["last_seen"] = time.monotonic()
                    if op == 0x8:  # close
                        try:
                            _ws_send_frame(conn, write_lock, 0x8, b"")
                        except OSError:
                            pass
                        break
                    if op == 0x9:  # ping
                        _ws_send_frame(conn, write_lock, 0xA, payload[:125])
                        continue
                    if op == 0xA:  # pong
                        continue
                    if op in (0x1, 0x2):
                        if fin:
                            data = payload
                            msg_op = op
                        else:
                            frag = bytearray(payload)
                            frag_op = op
                            continue
                    elif op == 0x0 and frag_op:
                        if len(frag) + len(payload) > WS_MAX_MSG:
                            break
                        frag.extend(payload)
                        if not fin:
                            continue
                        data = bytes(frag)
                        msg_op = frag_op
                        frag.clear()
                        frag_op = 0
                    else:
                        break
                    if msg_op == 0x1:
                        try:
                            handle_msg(json.loads(data.decode("utf-8")))
                        except (ValueError, RuntimeError, KeyError, TypeError) as e:
                            try:
                                _ws_send_json(conn, write_lock, {"type": "error", "error": str(e)[:200]})
                            except OSError:
                                break
            except (EOFError, OSError, ValueError):
                pass
            finally:
                with sess_cond:
                    sess["closed"] = True
                    ch = sess["ch"]
                    sess_cond.notify_all()
                if ch is not None:
                    with ch["cond"]:
                        ch["cond"].notify_all()

        try:
            conn.settimeout(WS_PONG_TIMEOUT + 2.0)
            _ws_send_json(conn, write_lock, {"type": "monitors", **pc_monitors()})
            t_read = threading.Thread(target=reader, daemon=True)
            t_read.start()
            next_ping = time.monotonic() + WS_PING_INTERVAL
            while True:
                now = time.monotonic()
                with sess_cond:
                    if sess["closed"]:
                        break
                    if now - sess["last_seen"] > WS_PONG_TIMEOUT:
                        break
                    ch = sess["ch"]
                    gen = sess["gen"]
                    sent_seq = sess["sent_seq"]
                    in_flight = len(sess["unacked"])
                    sent_at = sess["sent_at"]

                if now >= next_ping:
                    if not self.authed():  # signed out from another phone or the desk
                        break
                    _ws_send_frame(conn, write_lock, 0x9, b"cc")
                    next_ping = now + WS_PING_INTERVAL

                if ch is None:
                    with sess_cond:
                        if not sess["closed"] and sess["ch"] is None:
                            sess_cond.wait(min(0.5, max(0.05, next_ping - time.monotonic())))
                    continue

                frame = b""
                cur_seq = 0
                err_msg = ""
                can_send = in_flight < WS_MAX_IN_FLIGHT or (now - sent_at) >= WS_ACK_TIMEOUT
                with ch["cond"]:
                    if ch["frame"] and ch["seq"] != sent_seq and can_send:
                        frame = ch["frame"]
                        cur_seq = ch["seq"]
                    elif not ch["running"] and ch["error"]:
                        err_msg = ch["error"]
                    else:
                        wait_s = min(0.25, max(0.02, next_ping - time.monotonic()))
                        if not can_send:
                            wait_s = min(wait_s, max(0.02, WS_ACK_TIMEOUT - (now - sent_at)))
                        ch["cond"].wait(wait_s)
                        continue

                if err_msg:
                    with sess_cond:
                        if sess["ch"] is ch:
                            old_key = sess["key"]
                            sess["key"] = None
                            sess["ch"] = None
                        else:
                            old_key = None
                    if old_key is not None:
                        SCREEN_HUB.unsubscribe(old_key)
                    _ws_send_json(conn, write_lock, {"type": "error", "error": err_msg, "gen": gen})
                    continue

                if frame:
                    with sess_cond:
                        if sess["closed"] or sess["ch"] is not ch or sess["gen"] != gen:
                            continue
                        sess["sent_seq"] = cur_seq
                        sess["unacked"].append(cur_seq)
                        if len(sess["unacked"]) > WS_MAX_IN_FLIGHT + 2:
                            sess["unacked"] = sess["unacked"][-(WS_MAX_IN_FLIGHT + 2):]
                        sess["sent_at"] = time.monotonic()
                    _ws_send_binary(conn, write_lock, struct.pack("!II", gen, cur_seq) + frame)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass
        finally:
            with sess_cond:
                sess["closed"] = True
                old_key = sess["key"]
                sess["key"] = None
                sess["ch"] = None
                sess_cond.notify_all()
            if old_key is not None:
                SCREEN_HUB.unsubscribe(old_key)
            PC_INPUT.release()
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def screen_stream(self):
        mon, hd = self._screen_params()
        if not mon:
            return self.error(404, "monitor not found")
        try:
            key, ch = SCREEN_HUB.subscribe(mon["name"], hd=hd)
        except RuntimeError as e:
            return self.error(429, str(e))
        try:
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            deadline = time.monotonic() + 3.0
            with ch["cond"]:
                while not ch["frame"] and not ch["error"]:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    ch["cond"].wait(left)
                first, err, last_seq = ch["frame"], ch["error"], ch["seq"]
            if not first:
                return self.error(503, err or "screen capture timed out")
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if self.command == "HEAD":
                return
            self.connection.settimeout(10.0)
            frame = first
            check_at = 0.0
            while True:
                if time.monotonic() >= check_at:
                    if not self.authed():
                        return
                    check_at = time.monotonic() + WS_PING_INTERVAL
                part = (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(frame)}\r\n\r\n".encode()
                    + frame
                    + b"\r\n"
                )
                self.wfile.write(part)
                self.wfile.flush()
                keepalive_at = time.monotonic() + SCREEN_KEEPALIVE
                while True:
                    if _client_closed(self.connection):
                        return
                    with ch["cond"]:
                        if ch["seq"] != last_seq:
                            frame = ch["frame"]
                            last_seq = ch["seq"]
                            err_stop = not ch["running"] and bool(ch["error"])
                            break
                        left = keepalive_at - time.monotonic()
                        if left <= 0:
                            frame = ch["frame"]
                            err_stop = not ch["running"] and bool(ch["error"])
                            break
                        ch["cond"].wait(min(0.25, left))
                if err_stop or not frame:
                    return
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            return
        finally:
            SCREEN_HUB.unsubscribe(key)

    def static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        rel = os.path.normpath(path.lstrip("/"))
        full = os.path.realpath(os.path.join(WEB, rel))
        web_root = os.path.realpath(WEB)
        if rel.startswith("..") or os.path.commonpath([web_root, full]) != web_root or not os.path.isfile(full):
            return self.error(404, "not found")
        data = read_capped(full, SERVE_MAX)
        if data is None:
            return self.error(404, "not found")
        ctype = {".webmanifest": "application/manifest+json", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".html": "text/html; charset=utf-8",
                 ".svg": "image/svg+xml", ".png": "image/png", ".woff2": "font/woff2"}.get(
                     os.path.splitext(full)[1], "application/octet-stream")
        headers = [("Cache-Control", "public, max-age=604800")] if ctype.startswith("font/") else ()
        self.send(200, data, ctype, headers=headers)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        # Phones drop idle keep-alive connections all the time; that's not an error.
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)

    def server_bind(self):
        # HTTPServer.server_bind does a reverse-DNS getfqdn() that stalls startup ~5 s.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class DualStackServer(Server):
    """Binds :: with IPV6_V6ONLY=0 so both IPv4 and IPv6 (including Tailscale v6) work."""
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def bind_server(port, host=None):
    if host:
        if ":" in host:
            return DualStackServer((host, port), Handler)
        return Server((host, port), Handler)
    try:
        return DualStackServer(("::", port), Handler)
    except OSError:
        return Server(("0.0.0.0", port), Handler)


def _guess_lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def cmd_doctor():
    print("Couch Command doctor")
    print(f"  Config:      {CONFIG}")
    print(f"  LAN address: http://{_guess_lan_ip()}:8787")
    checks = [
        ("PC touchpad (/dev/uinput)", os.access("/dev/uinput", os.W_OK),
         "add your user to the input group or udev rule for /dev/uinput"),
        ("PC media (busctl)", bool(shutil.which("busctl")), "comes with systemd"),
        ("PC sound (pactl)", bool(shutil.which("pactl")), "install pipewire-pulse or pulseaudio-utils"),
        ("Clipboard", can_clipboard(), "install wl-clipboard or xclip"),
        ("Live screen", bool(shutil.which("hyprctl") and shutil.which("grim")), "optional (Hyprland with grim)"),
        ("Steam library", os.path.isdir(STEAM), f"not found at {STEAM}"),
        ("Lutris library", os.path.isdir(LUTRIS), f"optional ({LUTRIS})"),
        ("TV Remote bridge", os.path.isfile(TV_BRIDGE), "optional (auxxed.tvremote plugin)"),
        ("QuickPuff socket", os.path.exists(os.environ.get("QUICKPUFF_SOCKET") or os.path.join(RUNTIME, "quickpuff.sock")),
         "optional (QuickPuff daemon)"),
        ("Desk lights CLI", bool(shutil.which("omarchy-shell") or shutil.which("openrgb")),
         "optional (omarchy-shell lights / openrgb)"),
        ("Claude CLI", bool(shutil.which("claude")), "optional (Agents tab)"),
        ("Antigravity CLI", bool(shutil.which("agy")), "optional (Agents tab)"),
    ]
    for label, ok, hint in checks:
        mark = "OK  " if ok else "SKIP"
        extra = "" if ok else f" — {hint}"
        print(f"  [{mark}] {label}{extra}")
    return 0


def cmd_pair():
    url = f"http://{_guess_lan_ip()}:{int(os.environ.get('COUCH_PORT') or 8787)}/#pair={new_pair_code()}"
    grid = qr_matrix(url)
    blank = [False] * (len(grid) + 4)
    rows = [blank, blank, *([False, False, *row, False, False] for row in grid), blank, blank]
    rows += [blank] * (len(rows) % 2)
    for top, low in zip(rows[::2], rows[1::2]):
        # Dark modules are drawn as gaps on white, so it scans on a dark or a light terminal.
        print("\x1b[97;40m" + "".join({(0, 0): "\u2588", (0, 1): "\u2580", (1, 0): "\u2584", (1, 1): " "}[(a, b)]
                                      for a, b in zip(map(int, top), map(int, low))) + "\x1b[0m")
    print(f"Point the phone's camera at this. It signs one phone in, within {PAIR_SECONDS // 60} minutes.")
    print(f"Or open {url.split('#')[0]} and use the PIN.")
    return 0


def cmd_devices(args):
    with _cfg_lock:
        cfg = load_config()
        tokens = cfg["tokens"]
        if "--revoke" in args:
            i = args.index("--revoke") + 1
            target = args[i] if i < len(args) else ""
            if not target:
                print("usage: couchd.py devices --revoke ID|all", file=sys.stderr)
                return 2
            if target == "all":
                n = len(tokens)
                cfg["tokens"] = {}
                save_config(cfg)
                print(f"Revoked {n} device(s).")
                return 0
            matches = [k for k in tokens if k.startswith(target.lower())]
            if not matches:
                print(f"No device matches {target!r}.", file=sys.stderr)
                return 1
            if len(matches) > 1:
                print(f"{target!r} matches {len(matches)} devices; give more characters.", file=sys.stderr)
                return 2
            del tokens[matches[0]]
            save_config(cfg)
            print(f"Revoked {matches[0][:8]}.")
            return 0
    if not tokens:
        print("No signed-in devices.")
        return 0
    for h, meta in sorted(tokens.items(), key=lambda kv: kv[1].get("since", 0) if isinstance(kv[1], dict) else 0, reverse=True):
        since = meta.get("since", 0) if isinstance(meta, dict) else 0
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(since)) if since else "?"
        dev = (meta.get("device") if isinstance(meta, dict) else "") or "Unknown device"
        print(f"{h[:8]}  {when}  {dev}")
    return 0


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if args else 2
    if args[0] not in ("serve", "pin", "pair", "devices", "doctor"):
        print(__doc__)
        return 2
    if args[0] == "doctor":
        return cmd_doctor()
    if args[0] == "devices":
        return cmd_devices(args[1:])
    if args[0] == "pair":
        return cmd_pair()
    if args[0] == "pin":
        with _cfg_lock:
            cfg = load_config()
            if "--new" in args:
                cfg["pin"] = f"{secrets.randbelow(10000):04d}"
                cfg["extra_pins"] = []
                cfg["tokens"] = {}
                save_config(cfg)
                print("New PIN (extra PINs removed); every phone has to sign in again.")
            for flag in ("--add", "--remove"):
                if flag in args:
                    i = args.index(flag) + 1
                    value = args[i] if i < len(args) else ""
                    if not re.fullmatch(r"\d{4}", value):
                        print("PINs are 4 digits.", file=sys.stderr)
                        return 2
                    extra = [p for p in all_pins(cfg)[1:] if p != value]
                    if flag == "--add" and value != cfg["pin"]:
                        extra.append(value)
                    cfg["extra_pins"] = extra
                    save_config(cfg)
        print("\n".join(all_pins(cfg)))
        return 0
    port = 8787
    host = None
    if "--host" in args:
        i = args.index("--host") + 1
        if i >= len(args) or not args[i]:
            print("host must be a non-empty address", file=sys.stderr)
            return 2
        host = args[i]
    if "--port" in args:
        i = args.index("--port") + 1
        try:
            port = int(args[i])
            if not 1 <= port <= 65535:
                raise ValueError
        except (IndexError, ValueError):
            print("port must be an integer 1-65535", file=sys.stderr)
            return 2
    with _cfg_lock:
        cfg = load_config()
    httpd = bind_server(port, host=host)
    threading.Thread(target=watch_input, daemon=True).start()
    TIMERS.load()
    if os.path.exists(PICTURE_FLAG):
        watch_picture(cfg)   # restarted mid-stream (an update): still owe the TV its films picture
    display_host = host or "0.0.0.0"
    print(f"Couch Command on http://{display_host}:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
