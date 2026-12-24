#!/usr/bin/env python3
"""Couch Command with a pretend home: python3 tools/demo.py [--port 8899] [--host 0.0.0.0] [--plain]

Everything on screen is made up (the TV, games, music, apps, agents), so you can try every button
without a TV, and nothing on this computer is touched. The PIN is 0000. --plain is a PC with no TV,
no bedroom and no extras, which is what a first install looks like.
"""

import json
import math
import os
import struct
import sys
import tempfile
import time
import zlib

ARGS = sys.argv[1:]
TMP = tempfile.mkdtemp(prefix="couch-demo-")
os.environ.update(XDG_STATE_HOME=os.path.join(TMP, "state"), HOME=os.path.join(TMP, "home"),
                  QUICKPUFF_SOCKET=os.path.join(TMP, "none.sock"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import couchd as c  # noqa: E402

PLAIN = "--plain" in ARGS
NOW = time.time()

# --- made-up covers -----------------------------------------------------------------------------

def poster(path, title, a, b, shape):
    words, lines = title.upper().replace("&", "AND").split(), []
    for w in words:
        if lines and len(lines[-1]) + len(w) < 10:
            lines[-1] += " " + w
        else:
            lines.append(w)
    art = {
        "moon": f'<circle cx="205" cy="150" r="74" fill="{b}"/><circle cx="178" cy="132" r="74" fill="{a}"/>',
        "hills": f'<path d="M0 300 Q75 190 160 270 T300 220 V450 H0z" fill="{b}" opacity=".55"/>'
                 f'<path d="M0 350 Q110 250 190 330 T300 300 V450 H0z" fill="{b}"/>',
        "grid": "".join(f'<path d="M{x} 0 L{150 + (x - 150) * 4} 450" stroke="{b}" stroke-width="3" opacity=".6"/>'
                        for x in range(0, 301, 30)) + f'<circle cx="150" cy="120" r="60" fill="{b}"/>',
        "rings": "".join(f'<circle cx="150" cy="170" r="{r}" fill="none" stroke="{b}" stroke-width="9"/>'
                         for r in (28, 58, 88, 118)),
        "tower": f'<path d="M120 330 L135 90 H165 L180 330z" fill="{b}"/><circle cx="150" cy="74" r="24" fill="{b}"/>'
                 f'<path d="M150 74 L320 20 V130z" fill="{b}" opacity=".35"/>',
        "blocks": "".join(f'<rect x="{30 + 84 * (i % 3)}" y="{40 + 84 * (i // 3)}" width="70" height="70" rx="12" '
                          f'fill="{b}" opacity="{.35 + .65 * ((i * 7) % 5) / 4:.2f}"/>' for i in range(9)),
        "waves": "".join(f'<path d="M0 {y} q37 -34 75 0 t75 0 t75 0 t75 0" fill="none" stroke="{b}" '
                         f'stroke-width="12"/>' for y in range(70, 300, 42)),
    }[shape]
    text = "".join(f'<text x="22" y="{428 - 38 * (len(lines) - 1 - i)}" font-family="Archivo, Impact, sans-serif" '
                   f'font-weight="900" font-size="36" fill="#fff">{t}</text>' for i, t in enumerate(lines))
    with open(path, "w") as f:
        f.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 450" width="300" height="450"><rect '
                f'width="300" height="450" fill="{a}"/>{art}<linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
                f'<stop offset=".5" stop-opacity="0"/><stop offset="1" stop-opacity=".7"/></linearGradient>'
                f'<rect width="300" height="450" fill="url(#g)"/>{text}</svg>')


GAMES = [("Harbor Nine", "Steam", "#0f3d4c", "#ff8f5a", "tower", 1.2, 2410),
         ("Lantern Keep", "Steam", "#2a1746", "#ffc65c", "moon", 20, 5230),
         ("Moss & Iron", "Steam", "#17351f", "#a8d66a", "hills", 47, 860),
         ("Night Circuit", "Steam shortcut", "#190b33", "#ff3d9a", "grid", 74, 0),
         ("Paper Tides", "Steam", "#0d4f63", "#f3ead7", "waves", 120, 305),
         ("Echo Garden", "Lutris", "#5b1f2b", "#ffb3a1", "rings", 200, 1190),
         ("Block Parade", "Ryujinx", "#e8542f", "#ffe08a", "blocks", 300, 0),
         ("Cold Orbit", "Steam", "#10182b", "#8ec5ff", "rings", 420, 90),
         ("Salt Road", "Lichii", "#7a4a21", "#ffdb9b", "hills", 600, 0),
         ("Quiet Machines", "Lutris", "#25303a", "#c7d6df", "blocks", 900, 640),
         ("Tidebreaker", "Steam", "#04334a", "#46e0d0", "waves", 1500, 45),
         ("Second Summer", "Steam", "#c2455a", "#ffe4b8", "moon", 2400, 720)]


def games():
    out = []
    for i, (name, source, a, b, shape, hours, minutes) in enumerate(GAMES):
        art = os.path.join(TMP, f"cover{i}.svg")
        if not os.path.exists(art) and i != 9:
            poster(art, name, a, b, shape)
        out.append({"id": f"{'lutris' if source == 'Lutris' else 'emu' if i in (6, 8) else 'steam'}:{100 + i}",
                    "name": name, "source": source, "played": int(NOW - hours * 3600), "minutes": minutes,
                    "art": art if i != 9 else "", "launch": ["demo", name], **({"emu": True} if i in (6, 8) else {})})
    return out


# --- a pretend desktop for the live screen (a PNG, since that is what the standard library can make) ---

def desktop_png(w=960, h=540):
    t, rows = time.time(), []
    cx, cy = POINTER["x"] * w, POINTER["y"] * h
    for y in range(h):
        row = bytearray(b"\0")
        for x in range(0, w, 4):
            v = math.sin(x / 130 + t / 3) + math.cos(y / 90 - t / 4)
            col = (int(24 + 14 * v), int(28 + 10 * v), int(58 + 30 * v))
            if 70 < x < 560 and 60 < y < 420:
                col = (236, 238, 242) if y < 92 else (250, 250, 252)
                if y > 120 and (y // 26) % 2 and x < 120 + (y * 37) % 380 and x > 100:
                    col = (176, 184, 196)
            elif 610 < x < 890 and 60 < y < 250:
                col = (242, 143, 90) if (x - 750) ** 2 + (y - 155) ** 2 < 3600 else (15, 61, 76)
            elif y > h - 34:
                col = (12, 14, 24)
            if abs(x - cx) < 7 and abs(y - cy) < 7:
                col = (255, 255, 255)
            row += bytes(max(0, min(255, k)) for k in col) * 4
        rows.append(bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 1)) + chunk(b"IEND", b""))


# --- the home -----------------------------------------------------------------------------------------

POINTER = {"x": 0.45, "y": 0.4}
TV = {"online": True, "power": "Active", "volume": 18, "muted": False, "input": "HDMI_1", "backlight": 60,
      "soundMode": "movie", "sleepLeft": 0, "padTarget": "streamer",
      "inputs": [{"id": "HDMI_1", "label": "Google TV", "connected": True},
                 {"id": "HDMI_2", "label": "PC", "connected": True},
                 {"id": "HDMI_3", "label": "PS5", "connected": True},
                 {"id": "HDMI_4", "label": "HDMI 4", "connected": False}],
      "streamer": {"connected": True, "on": True, "app": "com.google.android.youtube.tv",
                   "nowPlaying": {"app": "com.google.android.youtube.tv", "appName": "YouTube", "state": "playing",
                                  "title": "A quiet night train across the Alps", "artist": "Slow Rails"}}}
BED = {"on": True, "volume": 7}
STREAM = {"on": False}
RUN = {"game": None}
APPS = [("YouTube", "com.google.android.youtube.tv"), ("Netflix", "com.netflix.ninja"), ("Plex", "com.plexapp.android"),
        ("Spotify", "com.spotify.tv.android"), ("Disney+", "com.disney.disneyplus"), ("Twitch", "tv.twitch.android.app"),
        ("Prime Video", "com.amazon.amazonvideo.livingroom"), ("Browser", "com.tcl.browser")]
SONG = {"playing": True, "at": time.time() - 71, "pos": 71.0, "n": 0}
SONGS = [("Lamplight", "The Night Porters", "Second Floor", 214), ("Slow Elevator", "Marguerite Vale", "Atrium", 187)]
SOUND = {"volume": 42, "muted": False, "out": "desk", "mic": False,
         "apps": [{"id": 11, "name": "Spotify", "what": "", "volume": 80, "muted": False},
                  {"id": 12, "name": "Firefox", "what": "Slow Rails", "volume": 65, "muted": False},
                  {"id": 13, "name": "Discord", "what": "", "volume": 100, "muted": True}]}


def tv(*args, timeout=5):
    verb, rest = args[0], args[1:]
    if verb == "status":
        return json.dumps(TV if TV["online"] else {"online": False, "power": "", "inputs": []})
    if verb == "apps":
        return json.dumps([{"name": n, "pkg": p} for n, p in APPS])
    if verb == "on":
        time.sleep(1.2)
        TV.update(online=True)
    elif verb in ("off", "power"):
        TV.update(online=not TV["online"] if verb == "power" else False)
    elif verb in ("up", "down"):
        TV["volume"] = max(0, min(100, TV["volume"] + (1 if verb == "up" else -1)))
    elif verb == "mute":
        TV["muted"] = not TV["muted"]
    elif verb == "volume":
        TV["volume"] = int(rest[0])
    elif verb == "input":
        TV["input"] = rest[0]
    elif verb == "sleep":
        TV["sleepLeft"] = int(rest[0]) * 60
    elif verb == "backlight":
        TV["backlight"] = int(rest[0])
    elif verb == "sound":
        TV["soundMode"] = rest[0]
    elif verb == "key" and rest[0] == "playpause":
        np = TV["streamer"]["nowPlaying"]
        if np:
            np["state"] = "paused" if np["state"] == "playing" else "playing"
    elif verb == "key" and rest[0] == "home":
        TV["streamer"].update(app="com.google.android.apps.tv.launcherx", nowPlaying={})
    elif verb == "app":
        pkg = dict(APPS)[rest[0]]
        TV["streamer"].update(app=pkg, nowPlaying={"app": pkg, "appName": rest[0], "state": "playing",
                                                   "title": "Chapter One" if rest[0] != "Spotify" else "Lamplight",
                                                   "artist": "" if rest[0] != "Spotify" else "The Night Porters"})
    return "ok"


def night(cfg, game, app=None):
    def scene(step):
        for text in ("Waking the TV", "Switching the TV to the Streamer", "Starting the stream",
                     *([f"Launching {game['name']}"] if game else [])):
            step(text)
            time.sleep(1.3)
        TV.update(online=True, input="HDMI_1")
        TV["streamer"].update(app="com.limelight", nowPlaying={})
        STREAM["on"] = True
        c.set_stream_room("living")
        if game:
            launch(game["launch"])
    return scene


def desk(cfg, tv_off, room="living"):
    def scene(step):
        step("Ending the stream")
        time.sleep(1.2)
        STREAM["on"], RUN["game"] = False, None
        TV["streamer"].update(app="com.google.android.apps.tv.launcherx")
        if tv_off:
            step("Turning the TV off")
            time.sleep(0.8)
            TV["online"] = False
    return scene


def launch(cmd):
    game = next((g for g in games() if cmd == g["launch"]), None)
    if game:
        RUN["game"] = {"id": game["id"], "name": game["name"], "art": bool(game["art"]), "since": int(time.time())}


def players(max_age=1.0):
    title, artist, album, length = SONGS[SONG["n"] % 2]
    pos = SONG["pos"] + (time.time() - SONG["at"] if SONG["playing"] else 0)
    art = os.path.join(TMP, f"album{SONG['n'] % 2}.png")
    return [{"id": "spotify", "app": "Spotify", "status": "playing" if SONG["playing"] else "paused", "title": title,
             "artist": artist, "album": album, "length": length, "position": round(min(pos, length), 1), "track": "/t",
             "canNext": True, "canPrevious": True, "canSeek": True, "art": c._art_key("file://" + art)}]


def media_action(data):
    action, p = data.get("action"), players()[0]
    SONG.update(pos=p["position"], at=time.time())
    if action in ("playpause", "play", "pause"):
        SONG["playing"] = {"play": True, "pause": False}.get(action, not SONG["playing"])
    elif action in ("next", "previous"):
        SONG.update(n=SONG["n"] + 1, pos=0.0)
    elif action == "seek":
        SONG["pos"] = float(data["to"])
    return {}


def album_art():
    for i, (a, b) in enumerate((((70, 24, 96), (255, 150, 70)), ((12, 74, 92), (240, 226, 190)))):
        n, rows = 300, []
        for y in range(n):
            row = bytearray(b"\0")
            for x in range(n):
                d = math.hypot(x - 150, y - (190 if i == 0 else 110))
                k = 1.0 if d < 70 else max(0.0, 1 - (d - 70) / 170) * (0.75 if int(d / 14) % 2 else 0.35)
                row += bytes(int(a[j] + (b[j] - a[j]) * k) for j in range(3))
            rows.append(bytes(row))

        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        with open(os.path.join(TMP, f"album{i}.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 2, 0, 0, 0))
                    + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b""))


def sound_view():
    outs = [("desk", "Desk speakers"), ("hp", "Wireless headphones"), ("tv", "Living room TV")]
    return {"available": True, "volume": SOUND["volume"], "muted": SOUND["muted"], "output": dict(outs)[SOUND["out"]],
            "outputs": [{"id": i, "name": n, "volume": SOUND["volume"], "muted": False, "active": i == SOUND["out"]}
                        for i, n in outs], "apps": SOUND["apps"], "mic": {"name": "Desk mic", "muted": SOUND["mic"]}}


def sound_route(path, data):
    if path.endswith("/volume"):
        SOUND.update({"muted": data["muted"]} if "muted" in data else {"volume": int(data["value"])})
    elif path.endswith("/output"):
        SOUND["out"] = data["id"]
    elif path.endswith("/mic"):
        SOUND["mic"] = data["muted"]
    else:
        app = next(a for a in SOUND["apps"] if a["id"] == data["id"])
        app.update({"muted": data["muted"]} if "muted" in data else {"volume": int(data["value"])})
    return {}


PEAK = {"running": True, "connected": True, "error": "", "family": "peak", "state": "Idle", "stateId": 5, "temp": 74,
        "units": "F", "left": None, "total": None, "battery": 82, "charging": False, "profile": 1, "resting": False,
        "handedOff": False, "cleanDue": False, "demo": False, "lantern": True, "brightness": 140, "stealth": False,
        "lanternTimeout": 1800, "themeLight": False, "musicLight": False, "visualizer": False, "savedLights": [],
        "profiles": [{"index": i, "name": n, "temp": t, "time": s, "color": col, "cycle": None, "lightId": None}
                     for i, (n, t, s, col) in enumerate((("Low", 490, 50, "#3b9eff"), ("Medium", 510, 45, "#3dd68c"),
                                                         ("High", 530, 40, "#ff4d4d"), ("Max", 545, 30, "#ffffff")))]}


def peak_route(path, data):
    what = path.rsplit("/", 1)[1]
    if what == "profile":
        PEAK["profile"] = data["index"]
    elif what == "lantern":
        PEAK["lantern"] = data["on"]
    elif what == "brightness":
        PEAK["brightness"] = data["level"]
    return {}


def usage(now=None):
    def at(h):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + h * 3600))
    return [{"id": "claude", "name": "Claude", "tier": "Max", "stale": False, "age": 60, "limits": [
        {"label": "Session", "percent": 0.38, "resetsAt": at(2.4)}, {"label": "Week", "percent": 0.81, "resetsAt": at(71)}]}]


class FakeInput:
    def move(self, dx=0, dy=0, wheel=0, hwheel=0):
        POINTER.update(x=max(0, min(1, POINTER["x"] + dx / 1920)), y=max(0, min(1, POINTER["y"] + dy / 1080)))

    def text(self, text):
        return sum(ch not in c.KEYMAP for ch in text)

    def button(self, *a, **k): pass
    def key(self, *a, **k): pass
    def release(self): pass
    def close(self): pass


def fake_run(cmd, timeout=10):
    print("  would run:", " ".join(map(str, cmd))[:110], flush=True)
    return True, ""


def claude(cfg):
    return {"on": AGENT["on"], "ready": AGENT["on"], "folder": "~/Projects", "mode": "auto",
            "link": "https://claude.ai/code" if AGENT["on"] else ""}


def claude_set(cfg, on, wait=20):
    time.sleep(1)
    AGENT["on"] = on
    return claude(cfg)


AGENT = {"on": True}
CAPS = c.capabilities


def capabilities(cfg):
    caps = {**CAPS(cfg), "host": "den", "input": True, "screen": True, "media": True, "sound": True, "clipboard": True}
    if PLAIN:
        return {**caps, "tv": False, "features": [], "bedroom": False, "night": {"living": False, "bedroom": False},
                "party": False, "peak": False, "lights": False, "agents": {"claude": False, "gemini": False, "usage": False}}
    return {**caps, "tv": True, "features": list(c.TV_FEATURES["plugin"]), "bedroom": True, "peak": "--peak" in ARGS,
            "setup": {"driver": "auto", "using": "plugin", "host": "", "plugin": True},
            "night": {"living": True, "bedroom": True}, "party": False, "lights": True,
            "agents": {"claude": True, "gemini": False, "usage": True}}


def main():
    host = ARGS[ARGS.index("--host") + 1] if "--host" in ARGS else "127.0.0.1"
    port = int(ARGS[ARGS.index("--port") + 1]) if "--port" in ARGS else 8899
    web = ARGS[ARGS.index("--web") + 1] if "--web" in ARGS else c.WEB
    if "--theme" in ARGS:  # a folder's colors.toml, to see it in another desktop theme
        c.THEME = ARGS[ARGS.index("--theme") + 1]
    album_art()
    apps = ("Files", "Firefox", "Spotify", "Steam", "Text Editor", "Terminal", "Calendar", "Photos", "Discord",
            "Settings", "Calculator", "Music", "Maps", "Mail")
    vars(c).update(
        WEB=web, tv=tv, run=fake_run, detach=launch, PC_INPUT=FakeInput(), all_games=lambda fresh=False: games(),
        running_game=lambda max_age=3.0: None if PLAIN or not RUN["game"] else dict(RUN["game"]),
        close_game=lambda force=False: RUN.update(game=None) or {"closing": "it"}, stream_night=night,
        bedroom_stream_night=night, back_to_desk=desk, streaming=lambda: STREAM["on"], media_players=players,
        media_action=media_action, sound_view=sound_view, sound_route=sound_route, capabilities=capabilities,
        tv_display_on=lambda: False, tv_cable_connected=lambda status=None: False, audio_target=lambda: "desk",
        sunshine_apps=lambda: ["Steam", "Desktop"], watch_input=lambda: None, tv_picture=lambda mode: True,
        tv_button=lambda key: None, tv_driver=lambda cfg=None: "none" if PLAIN else "plugin",
        monitors=lambda: [{"name": "DP-1", "description": "Desk", "width": 1920, "height": 1080, "x": 0, "y": 0,
                           "scale": 1, "focused": True}],
        cursor_pos=lambda: (POINTER["x"] * 1920, POINTER["y"] * 1080),
        move_cursor=lambda x, y: POINTER.update(x=x / 1920, y=y / 1080),
        capture_screen=lambda name, hd=False: desktop_png(), find_remote=lambda: None,
        pc_monitors=lambda: {"available": True, "monitors": [{"name": "DP-1", "label": "Desk", "width": 1920,
                                                              "height": 1080, "focused": True}], "active": "DP-1"},
        desk_apps=lambda fresh=False: {f"{i:016x}": {"id": f"{i:016x}", "name": n, "about": "", "argv": ["demo"],
                                                     "icon": "", "path": ""} for i, n in enumerate(apps)},
        peak_card=lambda: dict(PEAK) if "--peak" in ARGS else {"running": False}, peak_route=peak_route,
        claude_remote=claude, claude_remote_set=claude_set, agent_usage=usage,
        gemini_remote=lambda cfg: {"on": False, "ready": False, "name": ""},
        goodnight_options=lambda: {"bedroom": True, "peak": "--peak" in ARGS, "lights": True},
        goodnight=lambda cfg, parts: desk(cfg, True), power_action=lambda action, delay=0: {},
        set_clipboard=lambda text: CLIP.update(text=text), get_clipboard=lambda: CLIP["text"],
        downloads_dir=lambda: os.path.join(TMP, "downloads"), notify=lambda *a: None, find_rokus=lambda s=2.0: [
            {"host": "192.168.1.40", "name": "Den Roku TV"}],
        vitals=lambda: {"cpu": 18 + int(9 * math.sin(time.time())), "cpuTemp": 52, "memory": 41, "memoryGb": 32,
                        "gpu": {"load": 34, "temp": 58, "memory": 37}, "diskFreeGb": 412, "uptime": 187000},
        roku_status=lambda cfg, max_age=1.5: {"online": True, "power": "PowerOn", "name": "Bedroom TV",
                                              "app": "tvinput.hdmi1", "appName": "onn", "keys": True},
        onn_now_playing=lambda: {"app": "com.netflix.ninja", "appName": "Netflix", "state": "paused",
                                 "title": "The Long Winter, Part 2", "artist": ""},
        onn_apps=lambda fresh=False: [{"name": n, "pkg": p} for n, p in APPS[:5]],
        bedroom_route=lambda path, data: {})
    c.ONN.status = lambda: {"paired": True, "connected": True, "on": True, "app": "com.netflix.ninja",
                            "appName": "Netflix", "error": "", "volume": 7, "max": 15, "muted": False}
    with c._cfg_lock:
        cfg = c.load_config()
        cfg.update(pin="0000", bedroom_input="tvinput.hdmi1")
        c.save_config(cfg)
    if not PLAIN:
        c.save_scene({"name": "Movie night", "icon": "film", "color": "red", "steps": [
            {"do": "tv_power", "on": True}, {"do": "tv_picture", "mode": "filmMaker"}, {"do": "tv_volume", "value": 24},
            {"do": "lights", "on": False}, {"do": "tv_app", "name": "Plex"}]})
        c.save_scene({"name": "Dinner music", "icon": "music", "color": "yellow", "steps": [
            {"do": "pc_output", "id": "tv", "name": "Living room TV"}, {"do": "pc_volume", "value": 30},
            {"do": "media", "action": "play"}]})
    httpd = c.bind_server(port, host=host)
    print(f"Demo on http://{host}:{port}  PIN 0000", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


CLIP = {"text": "https://example.com/a-link-from-the-desk"}

if __name__ == "__main__":
    main()
