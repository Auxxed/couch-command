#!/usr/bin/env python3
"""Couch Command tests. Run: python3 -I tests/test_couchd.py

Uses a throwaway state dir, a fake `omarchy-shell`, fake Steam/theme files and a
fake QuickPuff daemon on a temp socket; nothing touches the real TV, display,
audio or Peak.
"""

import atexit
import glob
import http.client
import http.server
import json
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

TMP = tempfile.mkdtemp(prefix="couch-test-")
atexit.register(shutil.rmtree, TMP, True)  # don't leave a state dir in /tmp per run
os.environ["XDG_STATE_HOME"] = os.path.join(TMP, "state")
os.environ["HOME"] = os.path.join(TMP, "home")
# Never the real Peak: couchd reads this before anything else can run.
PEAK_SOCK = os.path.join(TMP, "quickpuff.sock")
os.environ["QUICKPUFF_SOCKET"] = PEAK_SOCK

# Fake omarchy-shell: logs calls, answers status/apps.
BIN = os.path.join(TMP, "bin")
os.makedirs(BIN)
LOG = os.path.join(TMP, "calls.log")
with open(os.path.join(BIN, "omarchy-shell"), "w") as f:
    f.write(f"""#!/bin/sh
echo "$*" >> {LOG}
case "$2" in
  status) echo '{{"online":true,"power":"Active","volume":12,"muted":false,"input":"HDMI_1","inputs":[{{"id":"HDMI_1","label":"Google OTT"}}]}}' ;;
  apps) echo '[{{"name":"SmartTube","pkg":"org.smarttube.stable"}}]' ;;
  app|input) echo ok ;;
esac
""")
os.chmod(os.path.join(BIN, "omarchy-shell"), 0o755)
os.environ["PATH"] = BIN + os.pathsep + os.environ["PATH"]

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import couchd  # noqa: E402


def vdf_shortcuts(entries):
    """Build a binary shortcuts.vdf like Steam writes."""
    out = b"\x00shortcuts\x00"
    for i, e in enumerate(entries):
        out += b"\x00" + str(i).encode() + b"\x00"
        out += b"\x02appid\x00" + struct.pack("<I", e["appid"])
        out += b"\x01AppName\x00" + e["name"].encode() + b"\x00"
        out += b"\x01Exe\x00" + b'"/x.exe"\x00'
        out += b"\x02LastPlayTime\x00" + struct.pack("<I", e.get("played", 0))
        out += b"\x00tags\x00\x08"
        out += b"\x08"
    return out + b"\x08\x08"


class Parsing(unittest.TestCase):
    def test_binary_vdf_and_shortcut_ids(self):
        tree = couchd.read_vdf_binary(vdf_shortcuts([{"appid": 3107381368, "name": "Atomfall", "played": 5}]))
        entry = tree["shortcuts"]["0"]
        self.assertEqual(entry["AppName"], "Atomfall")
        self.assertEqual(entry["tags"], {})
        # Steam's rungameid for a non-Steam shortcut: appid in the high 32 bits, 0x02000000 low.
        self.assertEqual((entry["appid"] << 32) | 0x02000000, 13346101351793295360)

    def test_steam_library_scan(self):
        steam = couchd.STEAM
        apps = os.path.join(steam, "steamapps")
        os.makedirs(apps, exist_ok=True)
        with open(os.path.join(apps, "appmanifest_10.acf"), "w") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"10"\n\t"name"\t\t"Game A"\n\t"LastPlayed"\t\t"200"\n}\n')
        with open(os.path.join(apps, "appmanifest_20.acf"), "w") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"20"\n\t"name"\t\t"Proton 9.0"\n}\n')
        cfg = os.path.join(steam, "userdata/1/config")
        os.makedirs(cfg, exist_ok=True)
        with open(os.path.join(cfg, "shortcuts.vdf"), "wb") as f:
            f.write(vdf_shortcuts([{"appid": 7, "name": "Pirate B", "played": 300}]))
        art = os.path.join(steam, "appcache/librarycache/10/abc")
        os.makedirs(art, exist_ok=True)
        open(os.path.join(art, "library_capsule.jpg"), "wb").close()

        games = couchd.all_games(fresh=True)
        names = [g["name"] for g in games]
        self.assertEqual(names, ["Pirate B", "Game A"])  # Proton filtered, newest first
        self.assertTrue(games[1]["art"].endswith("library_capsule.jpg"))
        self.assertEqual(games[0]["launch"], ["steam", f"steam://rungameid/{(7 << 32) | 0x02000000}"])

    def test_theme_css(self):
        theme = couchd.THEME
        os.makedirs(os.path.dirname(theme), exist_ok=True)
        with open(theme, "w") as f:
            f.write('mode = "dark"\naccent = "#123456"\n')
        css = couchd.theme_css()
        self.assertIn("--accent: #123456;", css)
        self.assertIn("--background: #151E26;", css)  # fallback

    def test_private_addresses(self):
        for ip in ("10.0.0.5", "192.168.1.2", "127.0.0.1", "::1", "::ffff:10.0.0.9",
                   "100.121.207.60", "::ffff:100.90.18.63", "fd7a:115c:a1e0::1"):
            self.assertTrue(couchd.private(ip), ip)
        for ip in ("8.8.8.8", "100.64.0.1x", "", "100.128.0.1", "2606:4700::1"):
            self.assertFalse(couchd.private(ip), ip)


class Watcher(unittest.TestCase):
    """watch_input: PC -> Streamer while the PC is on the TV puts it back on the desk."""

    def run_watcher(self, inputs, display=True, job=False, start="", pc_at=0.0):
        couchd._watch.update(last=start, pc_at=pc_at)
        seq = iter(inputs)
        calls = []
        saved = (couchd.time.sleep, couchd.tv_display_on, couchd.tv_direct_status, couchd.pc_on_tv,
                 couchd.JOB.snapshot, couchd.switch_input)

        class Done(Exception):
            pass

        def status():
            try:
                i = next(seq)
            except StopIteration:
                raise Done
            return {"online": i is not None, "input": i or ""}

        couchd.time.sleep = lambda s: None
        couchd.tv_display_on = lambda: display
        couchd.tv_direct_status = status
        couchd.pc_on_tv = lambda on, cfg: calls.append(on)
        couchd.JOB.snapshot = lambda: {"running": job}
        couchd.switch_input = lambda target: calls.append(target)
        try:
            with self.assertRaises(Done):
                couchd.watch_input()
        finally:
            (couchd.time.sleep, couchd.tv_display_on, couchd.tv_direct_status,
             couchd.pc_on_tv, couchd.JOB.snapshot, couchd.switch_input) = saved
        return calls

    def test_pc_to_streamer_turns_off(self):
        self.assertEqual(self.run_watcher(["HDMI_2", "HDMI_2", "HDMI_1"]), [False])

    def test_quick_switch_after_pc_on_tv(self):
        # The live failure: PC on TV, then back to the Streamer before the watcher
        # ever saw the PC input. on_pc() seeds it, so the first look catches it.
        self.assertEqual(self.run_watcher(["HDMI_1"], start="HDMI_2"), [False])

    def test_streamer_grabbing_tv_right_after_pc_is_undone(self):
        # Seconds after we picked the PC, a waking Streamer claims the TV over CEC:
        # switch back to the PC once instead of leaving the TV.
        import time
        calls = self.run_watcher(["HDMI_1", "HDMI_2"], start="HDMI_2", pc_at=time.monotonic())
        self.assertEqual(calls, ["HDMI_2"])

    def test_second_grab_is_a_real_switch(self):
        # The grace is used up after one switch-back, so going to the Streamer again wins.
        import time
        calls = self.run_watcher(["HDMI_1", "HDMI_2", "HDMI_1"], start="HDMI_2", pc_at=time.monotonic())
        self.assertEqual(calls, ["HDMI_2", False])

    def test_streamer_to_pc_does_nothing(self):
        self.assertEqual(self.run_watcher(["HDMI_1", "HDMI_2", "HDMI_2"]), [])

    def test_tv_off_in_between_still_counts(self):
        # A missed reading (TV busy) keeps the last known input.
        self.assertEqual(self.run_watcher(["HDMI_2", None, "HDMI_1"]), [False])

    def test_other_input_does_nothing(self):
        self.assertEqual(self.run_watcher(["HDMI_2", "HDMI_3"]), [])

    def test_idle_without_tv_display_or_during_scene(self):
        # Never reads the TV at all, so the fake status iterator is never drained.
        def stop_after(n):
            count = [0]

            def tick(_):
                count[0] += 1
                if count[0] > n:
                    raise KeyboardInterrupt
            return tick

        for kwargs in ({"display": False}, {"job": True}):
            saved = couchd.time.sleep
            couchd.time.sleep = stop_after(3)
            try:
                saved_disp, saved_snap, saved_status = couchd.tv_display_on, couchd.JOB.snapshot, couchd.tv_direct_status
                couchd.tv_display_on = lambda: kwargs.get("display", True)
                couchd.JOB.snapshot = lambda: {"running": kwargs.get("job", False)}
                couchd.tv_direct_status = lambda: self.fail("read the TV while idle")
                with self.assertRaises(KeyboardInterrupt):
                    couchd.watch_input()
            finally:
                couchd.time.sleep = saved
                couchd.tv_display_on, couchd.JOB.snapshot, couchd.tv_direct_status = saved_disp, saved_snap, saved_status


class WebCase(unittest.TestCase):
    """A couchd web server on a free port, plus sign-in helpers."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = couchd.Server(("127.0.0.1", 0), couchd.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def request(self, method, path, body=None, cookie="", header=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if header:
            headers["X-Couch"] = "1"
        if cookie:
            headers["Cookie"] = cookie
        c.request(method, path, json.dumps(body) if body is not None else None, headers)
        r = c.getresponse()
        data = r.read()
        c.close()
        try:
            data = json.loads(data)
        except ValueError:
            pass
        return r.status, data, r.getheader("Set-Cookie") or ""

    def setUp(self):
        couchd.LIMITER.fails.clear()
        with couchd._cfg_lock:
            self.pin = couchd.load_config()["pin"]

    def login(self):
        status, _, cookie = self.request("POST", "/api/login", {"pin": self.pin})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        return cookie.split(";")[0]


class Server(WebCase):
    def test_static_and_theme_open(self):
        status, body, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Couch Command", body)
        self.assertEqual(self.request("GET", "/../couchd.py")[0], 404)
        self.assertEqual(self.request("GET", "/theme.css")[0], 200)

    def test_api_needs_sign_in(self):
        self.assertEqual(self.request("GET", "/api/state")[0], 401)
        self.assertEqual(self.request("POST", "/api/tv", {"action": "up"})[0], 401)
        self.assertFalse(self.request("GET", "/api/me")[1]["authed"])

    def test_post_needs_header(self):
        self.assertEqual(self.request("POST", "/api/login", {"pin": self.pin}, header=False)[0], 403)

    def test_wrong_pin_lockout(self):
        wrong = f"{(int(self.pin) + 1) % 10000:04d}"
        for _ in range(5):
            self.assertEqual(self.request("POST", "/api/login", {"pin": wrong})[0], 403)
        # Locked out now, even with the right PIN.
        self.assertEqual(self.request("POST", "/api/login", {"pin": self.pin})[0], 429)

    def test_signed_in_flow(self):
        cookie = self.login()
        self.assertTrue(self.request("GET", "/api/me", cookie=cookie)[1]["authed"])
        status, state, _ = self.request("GET", "/api/state", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(state["tv"]["volume"], 12)
        self.assertEqual(state["inputs"], {"pc": "HDMI_2", "streamer": "HDMI_1"})

        open(LOG, "w").close()
        self.assertEqual(self.request("POST", "/api/tv", {"action": "up"}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/key", {"key": "ok"}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/key", {"key": "rm -rf"}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/tv/input", {"id": "streamer"}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/app", {"name": "SmartTube"}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/input", {"id": "x; reboot"}, cookie)[0], 400)
        with open(LOG) as f:
            calls = f.read().split("\n")
        self.assertIn("tv up", calls)
        self.assertIn("tv key ok", calls)
        self.assertIn("tv input HDMI_1", calls)
        self.assertIn("tv app SmartTube", calls)

        self.assertEqual(self.request("GET", "/api/apps", cookie=cookie)[1]["apps"][0]["name"], "SmartTube")

    def test_pc_and_streamer_buttons(self):
        # PC puts display + sound on the TV; Streamer takes them off (when on).
        cookie = self.login()
        calls = []
        saved = couchd.pc_on_tv, couchd.tv_display_on
        couchd.pc_on_tv = lambda on, cfg: calls.append(on)
        couchd.tv_display_on = lambda: True
        try:
            self.assertEqual(self.request("POST", "/api/tv/input", {"id": "pc"}, cookie)[0], 200)
            self.assertEqual(self.request("POST", "/api/tv/input", {"id": "streamer"}, cookie)[0], 200)
        finally:
            couchd.pc_on_tv, couchd.tv_display_on = saved
        self.assertEqual(calls, [True, False])

    def test_extra_pin_signs_in(self):
        with couchd._cfg_lock:
            cfg = couchd.load_config()
            extra = "0000" if cfg["pin"] != "0000" else "1111"
            cfg["extra_pins"] = [extra, "bad"]
            couchd.save_config(cfg)
        try:
            self.assertEqual(self.request("POST", "/api/login", {"pin": extra})[0], 200)
            self.assertEqual(self.request("POST", "/api/login", {"pin": "bad"})[0], 403)
        finally:
            with couchd._cfg_lock:
                cfg = couchd.load_config()
                cfg["extra_pins"] = []
                couchd.save_config(cfg)

    def test_new_pin_signs_everyone_out(self):
        cookie = self.login()
        with couchd._cfg_lock:
            cfg = couchd.load_config()
            cfg["tokens"] = {}
            couchd.save_config(cfg)
        self.assertEqual(self.request("GET", "/api/state", cookie=cookie)[0], 401)

    def test_config_is_private(self):
        self.assertEqual(os.stat(couchd.CONFIG).st_mode & 0o777, 0o600)


# --- Peak: a fake QuickPuff daemon ------------------------------------------------------

def jline(obj):
    return (json.dumps(obj) + "\n").encode()


# Shaped like the real daemon's status, extras and all (trimmed for size).
STATUS = {
    "connected": True, "device_name": "QuickPuff", "family": "peak",
    "operating_state": "Idle", "operating_state_id": 5,
    "state_elapsed_s": None, "state_total_s": None,
    "heater_temp_f": 79, "heater_temp_c": 26.28, "battery": 26, "charge_source": "Unplugged",
    "current_profile": 2, "resting": False, "handed_off": False, "clean_due": True,
    "ui": {"units": "F", "sounds": True},
    "profiles": [
        {"index": 0, "name": "HASH (FlavorSaver)", "temp_f": 470, "temp_c": 243.3, "time": 40,
         "color": "#FF4FA3", "vapor": "bold", "light_id": "9b06e44717d4",
         "cycle": {"style": "lava", "colors": ["#FF4FA3", "#a855f7", "#3b9eff"], "tempo": 0.7, "inhale": False}},
        {"index": 1, "name": "TerpBlaster", "temp_f": 510, "temp_c": 265.6, "time": 35, "color": "#a855f7",
         "cycle": None, "light_id": "1f26a23206d4"},
        {"index": 2, "name": "High", "temp_f": 530, "temp_c": 276.7, "time": 30, "color": "#ff6a1a"},
        {"index": 3, "name": "WHITEHOT", "temp_f": 545, "temp_c": 285.0, "time": 30, "color": "#ffffff"},
    ],
    "lantern": False, "brightness": {"base": 225, "mid": 225, "glass": 225, "logo": 225},
    "stealth": False, "lantern_timeout": 600.0, "theme_light": False, "music_light": True, "visualizer": False,
    "saved_lights": [
        {"id": "289553d12410", "name": "vapor v2", "saved_at": 1791498973, "style": "lava",
         "colors": ["#ff4fa3", "#a855f7", "#3b9eff", "#13ff61", "#4227ff"], "family": "peak", "raw": "00ff"},
        {"id": "aa11bb22cc33", "name": "Exclusive glow", "style": "custom", "colors": []},
    ],
    "serial": "SECRET-SERIAL", "device_mac": "AA:BB:CC:DD:EE:FF", "devices": [{"mac": "AA:BB"}],
    "telemetry": {"x": 1}, "heat_trace": [1, 2, 3],
}

PEAK_KEYS = {"running", "connected", "name", "family", "state", "stateId", "temp", "units", "left",
             "total", "battery", "charging", "profile", "profiles", "resting", "handedOff",
             "cleanDue", "demo", "lantern", "brightness", "stealth", "lanternTimeout", "themeLight",
             "musicLight", "visualizer", "savedLights"}
# Every command couchd may send, and the argument names each one may carry.
ALLOWED = {
    "status": set(), "set_profile": {"index"}, "stop_heat": set(),
    "start_lantern": set(), "stop_lantern": set(), "set_brightness": {"level"},
    "set_stealth": {"enable"}, "set_lantern_timeout": {"seconds"},
    "set_profile_color": {"index", "hex"},
    "set_profile_cycle": {"index", "style", "colors", "tempo", "inhale"},
    "apply_saved_light": {"id", "index"},
    "set_theme_light": {"enable"}, "set_music_light": {"enable"}, "set_visualizer": {"enable"},
}


class FakeQuickPuff:
    """Stands in for QuickPuff's socket. Like the real daemon it pushes a status
    event the moment a client connects, then answers one request per line.
    Every request is recorded; `script` can replace the answer with raw chunks
    (bytes are sent, numbers are pauses in seconds)."""

    def __init__(self, path):
        self.path = path
        self.requests = []
        self.reset()
        if os.path.exists(path):
            os.remove(path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(16)
        threading.Thread(target=self.serve, daemon=True).start()

    def reset(self):
        self.requests.clear()
        self.connections = 0
        self.status = json.loads(json.dumps(STATUS))
        self.script = None

    def close(self):
        self.sock.close()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self.client, args=(conn,), daemon=True).start()

    def client(self, conn):
        try:
            with conn:
                conn.sendall(jline({"event": "status", "data": self.status}))
                raw = conn.makefile("rb").readline()
                if not raw:
                    return
                req = json.loads(raw)
                self.requests.append(req)
                for chunk in (self.script or self.answer)(req):
                    if isinstance(chunk, (int, float)):
                        time.sleep(chunk)
                    else:
                        conn.sendall(chunk)
        except OSError:
            pass  # couchd gave up first

    def answer(self, req):
        cmd, rid = req.get("cmd"), req.get("id")
        if cmd == "status":
            return [jline({"id": rid, "ok": True, "result": self.status})]
        if cmd == "set_profile":
            self.status["current_profile"] = req["args"]["index"]
            return [jline({"id": rid, "ok": True, "result": {"current_profile": req["args"]["index"]}})]
        if cmd in ALLOWED:
            return [jline({"id": rid, "ok": True, "result": {"ok": True}})]
        return [jline({"id": rid, "ok": False, "error": f"unknown command {cmd}"})]

    def cmds(self):
        return [r.get("cmd") for r in self.requests]


class Peak(WebCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fake = FakeQuickPuff(PEAK_SOCK)

    @classmethod
    def tearDownClass(cls):
        cls.fake.close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.fake.reset()
        self.cookie = self.login()
        self.saved = couchd.PEAK_SOCKET, couchd.PEAK_READ_TIMEOUT, couchd.PEAK_WRITE_TIMEOUT

    def tearDown(self):
        couchd.PEAK_SOCKET, couchd.PEAK_READ_TIMEOUT, couchd.PEAK_WRITE_TIMEOUT = self.saved

    def peak(self):
        status, body, _ = self.request("GET", "/api/peak", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        return body["peak"]

    def post(self, path, body=None):
        status, data, _ = self.request("POST", path, {} if body is None else body, self.cookie)
        return status, data

    def test_points_at_the_fake(self):
        self.assertEqual(couchd.PEAK_SOCKET, PEAK_SOCK)

    def test_status_is_trimmed(self):
        self.fake.status["profiles"][1]["name"] = "x" * 80 + "\n\x1b"
        self.fake.status["profiles"][2]["color"] = "red; background: url(x)"
        self.fake.status["profiles"].append({"index": 7, "name": "nope"})
        p = self.peak()
        self.assertEqual(set(p), PEAK_KEYS)
        self.assertNotIn("SECRET", json.dumps(p))
        self.assertNotIn("AA:BB", json.dumps(p))
        self.assertEqual((p["state"], p["stateId"], p["temp"], p["units"]), ("Idle", 5, 79, "F"))
        self.assertEqual((p["battery"], p["charging"], p["profile"]), (26, False, 2))
        self.assertTrue(p["connected"] and p["running"] and p["cleanDue"])
        self.assertIsNone(p["left"])
        self.assertEqual([q["index"] for q in p["profiles"]], [0, 1, 2, 3])
        self.assertEqual(p["profiles"][0], {
            "index": 0, "name": "HASH (FlavorSaver)", "temp": 470, "time": 40, "color": "#ff4fa3",
            "cycle": {"style": "lava", "colors": ["#ff4fa3", "#a855f7", "#3b9eff"], "tempo": 0.7, "inhale": False},
            "lightId": "9b06e44717d4"})
        self.assertEqual(p["profiles"][1]["name"], "x" * 32)
        self.assertIsNone(p["profiles"][2]["color"])

    def test_celsius_and_charging(self):
        self.fake.status.update(ui={"units": "C"}, heater_temp_c=211.6, charge_source="USB")
        p = self.peak()
        self.assertEqual((p["units"], p["temp"], p["charging"]), ("C", 212, True))
        self.assertEqual([q["temp"] for q in p["profiles"]], [243, 266, 277, 285])

    def test_countdown_while_heating(self):
        self.fake.status.update(operating_state="Preheating", operating_state_id=7,
                                state_elapsed_s=10.25, state_total_s=40.0, heater_temp_f=312)
        p = self.peak()
        self.assertEqual((p["stateId"], p["left"], p["total"], p["temp"]), (7, 29.8, 40.0, 312))
        self.fake.status.update(operating_state="Ready", operating_state_id=8,
                                state_elapsed_s=50, state_total_s=30)
        self.assertEqual(self.peak()["left"], 0.0)
        # Not heating: no countdown even if the numbers are there.
        self.fake.status.update(operating_state="Cooling", operating_state_id=9)
        p = self.peak()
        self.assertIsNone(p["left"])
        self.assertIsNone(p["total"])

    def test_not_connected_resting_and_demo(self):
        self.fake.status.update(connected=False, resting=True, operating_state="Resting",
                                operating_state_id=-1, heater_temp_f=None, demo={"active": True})
        p = self.peak()
        self.assertEqual((p["running"], p["connected"], p["resting"], p["temp"], p["demo"]),
                         (True, False, True, None, True))

    def test_pushed_events_before_the_reply(self):
        def script(req):
            big = jline({"event": "status", "data": self.fake.status | {"pad": "y" * 6000}})
            reply = jline({"id": req["id"], "ok": True, "result": self.fake.status})
            return [big, big, jline({"event": "wrapped", "id": 1, "data": {}}), big,
                    reply[:100], 0.05, reply[100:]]  # and the reply in two pieces
        self.fake.script = script
        self.assertEqual(self.peak()["temp"], 79)

    def test_profile_and_stop(self):
        self.assertEqual(self.post("/api/peak/profile", {"index": 3}), (200, {"ok": True, "profile": 3}))
        self.assertEqual(self.fake.requests[-1], {"id": 1, "cmd": "set_profile", "args": {"index": 3}})
        self.assertEqual(self.fake.cmds(), ["status", "set_profile"])  # checks it isn't heating first
        self.assertEqual(self.peak()["profile"], 3)
        self.fake.reset()
        self.assertEqual(self.post("/api/peak/stop")[0], 200)
        self.assertEqual(self.fake.requests, [{"id": 1, "cmd": "stop_heat", "args": {}}])

    def test_profile_input_is_checked(self):
        for body in ({"index": 4}, {"index": -1}, {"index": "2"}, {"index": 1.0}, {"index": True},
                     {"index": None}, {}, {"index": [1]}):
            status, data = self.post("/api/peak/profile", body)
            self.assertEqual(status, 400, body)
            self.assertFalse(data["ok"])
        self.assertEqual(self.fake.requests, [])

    def test_no_profile_switch_while_heating(self):
        for state in (7, 8, 9):
            self.fake.reset()
            self.fake.status["operating_state_id"] = state
            status, data = self.post("/api/peak/profile", {"index": 0})
            self.assertEqual(status, 400)
            self.assertIn("heating", data["error"])
            self.assertEqual(self.fake.cmds(), ["status"])

    def test_stop_never_waits_on_the_last_status(self):
        # Idle by the last reading: the stop still goes out (that reading may be stale).
        self.fake.status["operating_state_id"] = 5
        self.assertEqual(self.post("/api/peak/stop")[0], 200)
        self.assertEqual(self.fake.cmds(), ["stop_heat"])

    def test_only_allowed_commands_can_reach_quickpuff(self):
        self.assertEqual(set(couchd.PEAK_COMMANDS), set(ALLOWED))
        sneak = {"cmd": "start_heat", "command": "boost_heat", "args": {"x": 1}}
        attempts = [
            ("POST", "/api/peak/profile", {"index": 1, **sneak}),
            ("POST", "/api/peak/stop", sneak),
            ("POST", "/api/peak/lantern", {"on": True, **sneak}),
            ("POST", "/api/peak/stealth", {"on": False, **sneak}),
            ("POST", "/api/peak/theme-light", {"on": True, **sneak}),
            ("POST", "/api/peak/music-light", {"on": True, **sneak}),
            ("POST", "/api/peak/visualizer", {"on": True, **sneak}),
            ("POST", "/api/peak/brightness", {"level": 100, **sneak}),
            ("POST", "/api/peak/lantern-timeout", {"seconds": 600, **sneak}),
            ("POST", "/api/peak/color", {"index": 1, "hex": "#a855f7", **sneak}),
            ("POST", "/api/peak/cycle", {"index": 1, "style": "fade", "colors": ["#ff0000"], "tempo": 0.5,
                                         "inhale": False, **sneak}),
            ("POST", "/api/peak/light", {"index": 1, "id": "289553d12410", **sneak}),
            ("POST", "/api/peak/light", {"index": 1, "id": "start_heat"}),
            ("POST", "/api/peak/cycle", {"index": 1, "style": "start_heat", "colors": ["#ff0000"],
                                         "tempo": 0.5, "inhale": False}),
            ("POST", "/api/peak", {"cmd": "start_heat"}),
            ("POST", "/api/peak/start", {}), ("POST", "/api/peak/heat", {}),
            ("POST", "/api/peak/start_heat", {}), ("POST", "/api/peak/boost_heat", {}),
            ("POST", "/api/peak/boost", {}), ("POST", "/api/peak/cmd", {"cmd": "start_heat"}),
            ("POST", "/api/peak/ambient", {"which": "start_heat", "on": True}),
            ("POST", "/api/peak/set_profile_cycle", {}), ("POST", "/api/peak/start_lantern", {}),
            ("POST", "/api/peak/stop/../start_heat", {}), ("POST", "/api/peak/profile/start_heat", {"index": 0}),
            ("POST", "/api/peak/lantern/start_heat", {"on": True}),
            ("GET", "/api/peak?cmd=start_heat", None), ("GET", "/api/peak/start_heat", None),
            ("GET", "/api/peak/status?cmd=boost_heat", None), ("GET", "/api/peak/lantern", None),
        ]
        for method, path, body in attempts:
            self.request(method, path, body, self.cookie)
        sent = self.fake.cmds()
        self.assertTrue(set(sent) <= set(ALLOWED), sent)
        self.assertTrue({"start_lantern", "set_stealth", "set_profile_cycle", "apply_saved_light"} <= set(sent))
        for req in self.fake.requests:
            self.assertEqual(set(req), {"id", "cmd", "args"})
            self.assertEqual(set(req["args"]), ALLOWED[req["cmd"]], req)
        # And the function itself refuses anything else before opening the socket.
        before = self.fake.connections
        for cmd in ("start_heat", "boost_heat", "save_light", "delete_saved_light", "set_profile_temp",
                    "poke", "power_off", "", None):
            with self.assertRaises(ValueError):
                couchd.peak_request(cmd)
        time.sleep(0.05)
        self.assertEqual(self.fake.connections, before)

    def test_heat_commands_are_nowhere_in_the_code(self):
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
        for path in [os.path.join(root, "couchd.py")] + glob.glob(os.path.join(root, "web", "*")):
            with open(path, errors="replace") as f:
                text = f.read()
            for word in ("start_heat", "boost_heat", "/api/peak/heat", "/api/peak/start"):
                self.assertNotIn(word, text, path)

    def test_daemon_missing(self):
        couchd.PEAK_SOCKET = os.path.join(TMP, "nobody-home.sock")
        p = self.peak()
        self.assertEqual((p["running"], p["connected"]), (False, False))
        self.assertIn("isn't running", p["error"])
        status, data = self.post("/api/peak/stop")
        self.assertEqual(status, 400)
        self.assertIn("isn't running", data["error"])
        # A socket file left behind by a daemon that died: refused, same answer.
        stale = os.path.join(TMP, "stale.sock")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(stale)
        s.close()
        couchd.PEAK_SOCKET = stale
        self.assertFalse(self.peak()["running"])

    def test_bad_answers_become_a_quiet_error(self):
        couchd.PEAK_READ_TIMEOUT = couchd.PEAK_WRITE_TIMEOUT = 0.4
        huge = b'{"event":"status","data":"' + b"z" * (couchd.PEAK_MAX_LINE + 10) + b'"}\n'
        cases = {
            "too big": [huge],
            "too big, no newline": [b"{" + b'"a":' * 10 + b"z" * (couchd.PEAK_MAX_LINE + 10)],
            "too much": [jline({"event": "status", "data": "e" * (couchd.PEAK_MAX_LINE - 100)})] * 9,
            "garbled": [b"this is not json\n"],
            "not utf-8": [b'{"id":1,"ok":true,"result":"\xff\xfe"}\n'],
            "not an object": [b"[1, 2, 3]\n"],
            "too deep": [b"[" * 200000 + b"\n"],
            "hangs up": [],
            "too slow": [1.0],
            "daemon error": [jline({"id": 1, "ok": False, "error": "Peak not connected"})],
            "result not a status": [jline({"id": 1, "ok": True, "result": [1, 2]})],
        }
        for name, chunks in cases.items():
            self.fake.reset()
            self.fake.script = lambda req, chunks=chunks: chunks
            start = time.monotonic()
            p = self.peak()
            self.assertLess(time.monotonic() - start, 3, name)
            self.assertEqual((p["running"], p["connected"]), (True, False), name)
            self.assertTrue(p["error"], name)
            if name == "result not a status":
                continue  # a fine answer to a stop
            status, data = self.post("/api/peak/stop")
            self.assertEqual(status, 400, name)
            self.assertFalse(data["ok"], name)
        self.fake.script = lambda req: [jline({"id": 1, "ok": False, "error": "Peak not connected"})]
        self.assertEqual(self.post("/api/peak/stop")[1]["error"], "Peak not connected")

    def test_sign_in_required(self):
        self.assertEqual(self.request("GET", "/api/peak")[0], 401)
        self.assertEqual(self.request("POST", "/api/peak/profile", {"index": 1})[0], 401)
        self.assertEqual(self.request("POST", "/api/peak/stop", {})[0], 401)
        self.assertEqual(self.request("POST", "/api/peak/stop", {}, "cc_token=" + "0" * 64)[0], 401)
        for path, body in LIGHT_ROUTES:
            self.assertEqual(self.request("POST", path, body)[0], 401, path)
            self.assertEqual(self.request("POST", path, body, self.cookie, header=False)[0], 403, path)
        # Signed in but without the header a browser can't send cross-site.
        self.assertEqual(self.request("POST", "/api/peak/stop", {}, self.cookie, header=False)[0], 403)
        self.assertEqual(self.fake.requests, [])

    # --- lights ---------------------------------------------------------------------

    def bad(self, path, body):
        """A rejected light request: 400, and nothing at all sent to QuickPuff."""
        self.fake.reset()
        status, data = self.post(path, body)
        self.assertEqual(status, 400, (path, body))
        self.assertFalse(data["ok"])
        self.assertEqual(self.fake.requests, [], (path, body))

    def sent(self, path, body):
        """An accepted light request; returns what reached QuickPuff."""
        self.fake.reset()
        status, data = self.post(path, body)
        self.assertEqual(status, 200, (path, body, data))
        return [(r["cmd"], r["args"]) for r in self.fake.requests]

    def test_lights_in_the_status(self):
        st = self.fake.status
        st["saved_lights"] += [{"id": "289553d12410", "name": "dupe"}, {"id": "../etc", "name": "x"},
                               {"id": "ok_1", "name": "\x1bname" + "n" * 60, "colors": ["red", "#ABCDEF"]}, "junk"]
        st["profiles"][2].update(cycle={"style": "Bad Style!", "colors": ["#fff", "#123456"], "tempo": 9},
                                 light_id="no spaces allowed")
        p = self.peak()
        self.assertEqual((p["lantern"], p["brightness"], p["stealth"], p["lanternTimeout"]), (False, 225, False, 600))
        self.assertEqual((p["themeLight"], p["musicLight"], p["visualizer"]), (False, True, False))
        self.assertEqual(p["savedLights"], [
            {"id": "289553d12410", "name": "vapor v2", "style": "lava",
             "colors": ["#ff4fa3", "#a855f7", "#3b9eff", "#13ff61", "#4227ff"]},
            {"id": "aa11bb22cc33", "name": "Exclusive glow", "style": "custom", "colors": []},
            {"id": "ok_1", "name": "name" + "n" * 36, "style": "", "colors": ["#abcdef"]},
        ])
        self.assertNotIn("raw", json.dumps(p))
        self.assertEqual(p["profiles"][1]["cycle"], None)
        self.assertEqual(p["profiles"][2]["cycle"], {"style": "", "colors": ["#123456"], "tempo": 1.0, "inhale": False})
        self.assertIsNone(p["profiles"][2]["lightId"])
        # No brightness from the Peak yet: the panel's 80.
        del st["brightness"]
        st["lantern_timeout"] = None
        p = self.peak()
        self.assertEqual((p["brightness"], p["lanternTimeout"]), (80, None))

    def test_lantern_and_switches(self):
        self.assertEqual(self.sent("/api/peak/lantern", {"on": True}), [("start_lantern", {})])
        self.assertEqual(self.sent("/api/peak/lantern", {"on": False}), [("stop_lantern", {})])
        for path, cmd in (("/api/peak/stealth", "set_stealth"), ("/api/peak/theme-light", "set_theme_light"),
                          ("/api/peak/music-light", "set_music_light"), ("/api/peak/visualizer", "set_visualizer")):
            for on in (True, False):
                self.assertEqual(self.sent(path, {"on": on}), [(cmd, {"enable": on})])
        for path in ("/api/peak/lantern", "/api/peak/stealth", "/api/peak/theme-light",
                     "/api/peak/music-light", "/api/peak/visualizer"):
            for body in ({}, {"on": "true"}, {"on": 1}, {"on": 0}, {"on": None}, {"on": [True]}, {"enable": True}):
                self.bad(path, body)

    def test_brightness(self):
        for level in (0, 128, 255):
            self.assertEqual(self.sent("/api/peak/brightness", {"level": level}), [("set_brightness", {"level": level})])
        for level in (-1, 256, 12.5, 100.0, "100", True, None, [100]):
            self.bad("/api/peak/brightness", {"level": level})
        self.bad("/api/peak/brightness", {})

    def test_lantern_timeout(self):
        for seconds in couchd.PEAK_LANTERN_STOPS:
            self.assertEqual(self.sent("/api/peak/lantern-timeout", {"seconds": seconds}),
                             [("set_lantern_timeout", {"seconds": seconds})])
        for seconds in (0, 59, 61, 1800.0, "1800", True, 28801, 86400, None):
            self.bad("/api/peak/lantern-timeout", {"seconds": seconds})

    def test_profile_color(self):
        self.assertEqual(self.sent("/api/peak/color", {"index": 2, "hex": "#A855F7"}),
                         [("set_profile_color", {"index": 2, "hex": "#a855f7"})])
        for hex_color in ("a855f7", "#a855f", "#a855f77", "#a855f7\n", "#gggggg", "red", "#fff", 0xa855f7,
                          None, "#a855f7; background:red", " #a855f7"):
            self.bad("/api/peak/color", {"index": 2, "hex": hex_color})
        for index in (4, -1, "2", 2.0, True, None):
            self.bad("/api/peak/color", {"index": index, "hex": "#a855f7"})

    def test_cycle(self):
        body = {"index": 0, "style": "lava", "colors": ["#FF4FA3", "#a855f7"], "tempo": 0.456, "inhale": True}
        self.assertEqual(self.sent("/api/peak/cycle", body), [
            ("status", {}),
            ("set_profile_cycle", {"index": 0, "style": "lava", "colors": ["#ff4fa3", "#a855f7"],
                                   "tempo": 0.46, "inhale": True})])
        for tempo, clamped in ((5, 1.0), (0, 0.1), (-3.5, 0.1), (1, 1.0)):
            self.assertEqual(self.sent("/api/peak/cycle", body | {"tempo": tempo})[1][1]["tempo"], clamped)
        self.assertEqual(len(self.sent("/api/peak/cycle", body | {"colors": ["#000000"] * 6})[1][1]["colors"]), 6)
        for change in ({"style": "plasma"}, {"style": "Lava"}, {"style": 3}, {"style": None},
                       {"colors": []}, {"colors": ["#000000"] * 7}, {"colors": "#ff0000"}, {"colors": None},
                       {"colors": ["#ff0000", "nope"]}, {"colors": ["#ff0000", None]},
                       {"tempo": "fast"}, {"tempo": True}, {"tempo": None}, {"tempo": float("nan")},
                       {"tempo": float("inf")}, {"inhale": "yes"}, {"inhale": 1}, {"index": 4}):
            self.bad("/api/peak/cycle", body | change)
        missing = dict(body)
        del missing["inhale"]
        self.bad("/api/peak/cycle", missing)

    def test_cycle_styles_on_a_proxy(self):
        self.fake.status["family"] = "proxy"
        body = {"index": 0, "colors": ["#ff0000"], "tempo": 0.5, "inhale": False}
        for style in ("breathe", "lava", "confetti"):
            self.fake.reset()
            self.fake.status["family"] = "proxy"
            status, data = self.post("/api/peak/cycle", body | {"style": style})
            self.assertEqual(status, 400, style)
            self.assertIn("Proxy", data["error"])
            self.assertEqual(self.fake.cmds(), ["status"])
        for style in couchd.PEAK_PROXY_STYLES:
            self.fake.reset()
            self.fake.status["family"] = "proxy"
            self.assertEqual(self.post("/api/peak/cycle", body | {"style": style})[0], 200)
            self.assertEqual(self.fake.cmds(), ["set_profile_cycle"])  # every device plays these: no lookup
        self.fake.reset()
        self.assertEqual(self.peak()["family"], "peak")
        self.assertEqual(self.sent("/api/peak/cycle", body | {"style": "confetti"})[1][0], "set_profile_cycle")

    def test_saved_light_is_looked_up(self):
        self.assertEqual(self.sent("/api/peak/light", {"index": 3, "id": "289553d12410"}),
                         [("status", {}), ("apply_saved_light", {"id": "289553d12410", "index": 3})])
        # Well-formed but not one QuickPuff lists: refused after one status read.
        for ident in ("ffffffffffff", "289553D12410", "start_heat"):
            self.fake.reset()
            status, data = self.post("/api/peak/light", {"index": 0, "id": ident})
            self.assertEqual(status, 400, ident)
            self.assertEqual(self.fake.cmds(), ["status"], ident)
        # A listed entry with a malformed id can't be applied either.
        self.fake.reset()
        self.fake.status["saved_lights"].append({"id": "../../x", "name": "evil"})
        self.assertEqual(self.post("/api/peak/light", {"index": 0, "id": "../../x"})[0], 400)
        self.assertEqual(self.fake.requests, [])
        for ident in ("", "a" * 65, "two words", "x\n", 12, None, ["289553d12410"]):
            self.bad("/api/peak/light", {"index": 0, "id": ident})
        self.bad("/api/peak/light", {"index": 9, "id": "289553d12410"})

    def test_lights_work_mid_session(self):
        # Unlike profiles: the Peak glows while it heats, and QuickPuff allows it.
        self.fake.status.update(operating_state_id=8, operating_state="Ready")
        for path, body in LIGHT_ROUTES:
            self.assertEqual(self.post(path, body)[0], 200, path)

    def test_no_debounce_or_merging_in_couchd(self):
        # The phone debounces; couchd sends exactly what it's asked, in order.
        for level in (10, 20, 30, 40, 50):
            self.post("/api/peak/brightness", {"level": level})
        self.assertEqual([r["args"]["level"] for r in self.fake.requests], [10, 20, 30, 40, 50])


LIGHT_ROUTES = [
    ("/api/peak/lantern", {"on": True}), ("/api/peak/stealth", {"on": True}),
    ("/api/peak/theme-light", {"on": True}), ("/api/peak/music-light", {"on": False}),
    ("/api/peak/visualizer", {"on": True}), ("/api/peak/brightness", {"level": 90}),
    ("/api/peak/lantern-timeout", {"seconds": 900}), ("/api/peak/color", {"index": 0, "hex": "#3b9eff"}),
    ("/api/peak/cycle", {"index": 0, "style": "spin", "colors": ["#ff0000", "#00ff00"], "tempo": 0.3, "inhale": False}),
    ("/api/peak/light", {"index": 0, "id": "aa11bb22cc33"}),
]


# --- bedroom: onn box + Roku TV --------------------------------------------------------
#
# A fake bridge (atv.py logs what it is sent and reports a state, adb.py logs its
# arguments), a fake adb that lists launcher apps, and a fake Roku ECP server on
# localhost. The onn's address is from TEST-NET, so nothing can reach a real box.

BRIDGE_DIR = os.path.join(TMP, "home", ".config/omarchy/plugins/auxxed.tvremote/bridge")
FAKE_ADB = os.path.join(TMP, "fake-adb")
ONN_LOG = os.path.join(TMP, "onn.log")


def write_fake_bridge():
    os.makedirs(BRIDGE_DIR, exist_ok=True)
    with open(os.path.join(BRIDGE_DIR, "atv.py"), "w") as f:
        f.write(f"""import json, sys
print(json.dumps({{"event": "state", "connected": True, "error": "", "on": True,
                  "app": "com.netflix.ninja", "volume": 0, "max": 0, "muted": False}}), flush=True)
for line in sys.stdin:
    with open({ONN_LOG!r}, "a") as log:
        log.write("atv " + line)
    if json.loads(line).get("op") == "quit":
        break
""")
    with open(os.path.join(BRIDGE_DIR, "adb.py"), "w") as f:
        f.write(f"""import json, sys
with open({ONN_LOG!r}, "a") as log:
    log.write("adb " + " ".join(sys.argv[1:]) + "\\n")
print(json.dumps({{"ok": True}}))
""")
    with open(FAKE_ADB, "w") as f:
        f.write("""#!/bin/sh
case "$*" in
  devices) printf 'List of devices attached\\n192.0.2.7:5555\\tdevice\\n' ;;
  *query-activities*) printf 'com.netflix.ninja/.MainActivity\\ncom.spocky.projengmenu/.ui.home.MainActivity\\n'
    printf 'tv.projectivy.plugin.wallpaperprovider.overflight/.Main\\ncom.esaba.downloader/.ui.MainActivity\\n'
    printf 'flar2.homebutton/.MainActivity\\ncom.android.tv.settings/.MainSettings\\norg.smarttube.stable/com.liskovsoft.Splash\\n' ;;
esac
""")
    os.chmod(FAKE_ADB, 0o755)
    state = couchd.BEDROOM_STATE
    os.makedirs(state, exist_ok=True)
    with open(os.path.join(state, "atv.json"), "w") as f:
        json.dump({"host": "192.0.2.7", "cert": "ab" * 32, "mac": "02:00:00:00:00:07"}, f)
    open(os.path.join(state, "atv-cert.pem"), "w").close()


class FakeRoku:
    """Roku ECP: device-info, active-app and key presses (403 in Limited mode)."""

    def __init__(self):
        fake = self
        self.mode, self.power, self.app, self.keys = "limited", "PowerOn", "tvinput.hdmi1", []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, text=""):
                body = text.encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/query/device-info":
                    return self.reply(200, f"<device-info><serial-number>X1</serial-number>"
                                           f"<user-device-name>Bed TV</user-device-name>"
                                           f"<power-mode>{fake.power}</power-mode>"
                                           f"<ecp-setting-mode>{fake.mode}</ecp-setting-mode></device-info>")
                if self.path == "/query/active-app":
                    if fake.app == "home":
                        return self.reply(200, '<active-app><app id="562859" type="home">Roku Dynamic Menu</app></active-app>')
                    return self.reply(200, f'<active-app><app id="{fake.app}" type="tvin">bedroom Onn 4k</app></active-app>')
                self.reply(404)

            def do_POST(self):
                if fake.mode == "limited":
                    return self.reply(403, "ECP command not allowed in Limited mode.")
                fake.keys.append(self.path)
                self.reply(200)

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


class Bedroom(WebCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        write_fake_bridge()
        cls.roku = FakeRoku()
        cls.saved = couchd.ROKU_PORT, couchd.ADB_CANDIDATES
        couchd.ROKU_PORT = cls.roku.port
        couchd.ADB_CANDIDATES = (FAKE_ADB,)

    @classmethod
    def tearDownClass(cls):
        with couchd.ONN.lock:
            couchd.ONN.stop_locked()
        couchd.ROKU_PORT, couchd.ADB_CANDIDATES = cls.saved
        cls.roku.close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        with couchd._cfg_lock:
            cfg = couchd.load_config()
            cfg["roku_host"] = "127.0.0.1"
            cfg["bedroom_input"] = ""
            couchd.save_config(cfg)
        self.roku.mode, self.roku.power, self.roku.app = "limited", "PowerOn", "tvinput.hdmi1"
        self.roku.keys.clear()
        couchd._roku["at"] = 0.0
        couchd._onn_apps["apps"] = []
        open(ONN_LOG, "w").close()
        self.cookie = self.login()

    def post(self, path, body):
        couchd._roku["at"] = 0.0
        return self.request("POST", path, body, cookie=self.cookie)[:2]

    def onn_log(self, want, seconds=3):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            with open(ONN_LOG) as f:
                lines = f.read().splitlines()
            if len(lines) >= want:
                return lines
            time.sleep(0.05)
        with open(ONN_LOG) as f:
            return f.read().splitlines()

    def test_state_reports_tv_and_onn_and_learns_the_input(self):
        status, body = self.request("GET", "/api/bedroom", cookie=self.cookie)[:2]
        self.assertEqual(status, 200)
        self.assertEqual(body["tv"]["power"], "PowerOn")
        self.assertFalse(body["tv"]["keys"])
        self.assertTrue(body["tv"]["onOnn"])  # the HDMI input the Roku calls "...onn..."
        self.assertEqual(couchd.load_config()["bedroom_input"], "tvinput.hdmi1")
        self.assertEqual(couchd.load_config()["roku_serial"], "X1")
        for _ in range(40):
            onn = self.request("GET", "/api/bedroom", cookie=self.cookie)[1]["onn"]
            if onn["connected"]:
                break
            time.sleep(0.05)
        self.assertTrue(onn["paired"])
        self.assertEqual(onn["appName"], "Netflix")

    def test_roku_home_is_named(self):
        self.roku.app = "home"
        tv = self.request("GET", "/api/bedroom", cookie=self.cookie)[1]["tv"]
        self.assertEqual(tv["appName"], "Roku home")
        self.assertFalse(tv["onOnn"])

    def test_keys_go_to_the_onn(self):
        self.assertEqual(self.post("/api/bedroom/key", {"key": "up"})[0], 200)
        self.assertEqual(self.post("/api/bedroom/key", {"key": "ok"})[0], 200)
        self.assertEqual(self.post("/api/bedroom/key", {"key": "explode"})[0], 400)
        self.assertEqual(self.onn_log(2), ['atv {"op": "key", "key": "DPAD_UP"}',
                                           'atv {"op": "key", "key": "DPAD_CENTER"}'])

    def test_play_pause_goes_to_the_media_session(self):
        self.assertEqual(self.post("/api/bedroom/key", {"key": "playpause"})[0], 200)
        self.assertEqual(self.onn_log(1), ["adb media play-pause"])

    def test_limited_tv_power_goes_over_cec_only(self):
        status, body = self.post("/api/bedroom/tv", {"action": "power"})
        self.assertEqual((status, body.get("power")), (200, "off"))  # it was on
        self.assertEqual(self.onn_log(1), ['atv {"op": "key", "key": "SLEEP"}'])
        self.assertEqual(self.roku.keys, [])

    def test_limited_tv_volume_goes_through_the_onn(self):
        self.assertEqual(self.post("/api/bedroom/tv", {"action": "up"})[0], 200)
        self.assertEqual(self.post("/api/bedroom/tv", {"action": "mute"})[0], 200)
        self.assertEqual(self.onn_log(2), ['atv {"op": "key", "key": "VOLUME_UP"}',
                                           'atv {"op": "key", "key": "VOLUME_MUTE"}'])
        self.assertEqual(self.roku.keys, [])
        status, body = self.post("/api/bedroom/input", {"id": "onn"})
        self.assertEqual(status, 400)
        self.assertIn("Network access set to Default", body["error"])

    def test_tv_that_takes_keys(self):
        self.roku.mode = "default"
        self.assertEqual(self.post("/api/bedroom/tv", {"action": "up"})[0], 200)
        self.assertEqual(self.post("/api/bedroom/tv", {"action": "mute"})[0], 200)
        self.request("GET", "/api/bedroom", cookie=self.cookie)  # learns HDMI 1
        self.assertEqual(self.post("/api/bedroom/input", {"id": "roku"})[0], 200)
        self.roku.app, self.roku.power = "home", "DisplayOff"
        status, body = self.post("/api/bedroom/tv", {"action": "power"})
        self.assertEqual((status, body.get("power")), (200, "on"))
        self.assertEqual(self.roku.keys, ["/keypress/VolumeUp", "/keypress/VolumeMute", "/keypress/Home",
                                          "/keypress/PowerOn", "/keypress/InputHDMI1"])
        self.assertIn('atv {"op": "key", "key": "WAKEUP"}', self.onn_log(1))

    def test_apps_hide_launchers_and_open_by_package(self):
        status, body = self.request("GET", "/api/bedroom/apps", cookie=self.cookie)[:2]
        self.assertEqual(status, 200)
        self.assertEqual(body["apps"], [{"name": "Downloader", "pkg": "com.esaba.downloader"},
                                        {"name": "Netflix", "pkg": "com.netflix.ninja"},
                                        {"name": "SmartTube", "pkg": "org.smarttube.stable"}])
        self.assertEqual(self.post("/api/bedroom/app", {"pkg": "com.netflix.ninja"})[0], 200)
        self.assertEqual(self.post("/api/bedroom/app", {"pkg": "com.android.tv.settings"})[0], 400)
        self.assertEqual(self.post("/api/bedroom/app", {"pkg": "x; reboot"})[0], 400)
        self.assertEqual(self.onn_log(1), ["adb launch com.netflix.ninja"])

    def test_typing(self):
        self.assertEqual(self.post("/api/bedroom/type", {"text": "star wars"})[0], 200)
        self.assertEqual(self.onn_log(1), ["adb text star wars"])

    def test_needs_sign_in(self):
        self.assertEqual(self.request("GET", "/api/bedroom")[0], 401)
        self.assertEqual(self.request("POST", "/api/bedroom/key", {"key": "up"})[0], 401)


# Fake Switchboard bridge: logs what it was asked and as whom, answers like the real one.
SB_LOG = os.path.join(TMP, "switchboard.log")
FAKE_SB = os.path.join(TMP, "switchboard.py")
with open(FAKE_SB, "w") as f:
    f.write("""import json, os, sys
with open(LOG, "a") as log:
    log.write(json.dumps({"args": sys.argv[1:], "via": os.environ.get("SWITCHBOARD_VIA")}) + "\\n")
cmd, text = sys.argv[1], " ".join(sys.argv[2:])
if cmd == "commands":
    print(json.dumps({"groups": [], "routines": [{"name": "movie night", "steps": ["tv on"]},
        {"name": " good night ", "steps": []}, "junk", {"name": 5}, {"name": ""}]}))
elif cmd == "quiet" and text == "nope":
    print(json.dumps({"ok": False, "reply": "I don't know how to do that yet."}))
elif cmd == "quiet" and text != "silent":
    print("warming up")
    print(json.dumps({"ok": True, "reply": "Did: " + text}))
""".replace("LOG", repr(SB_LOG)))


class Switchboard(WebCase):
    def setUp(self):
        super().setUp()
        self.cookie = self.login()
        self.saved = couchd.SWITCHBOARD
        couchd.SWITCHBOARD = FAKE_SB
        open(SB_LOG, "w").close()

    def tearDown(self):
        couchd.SWITCHBOARD = self.saved

    def calls(self):
        with open(SB_LOG) as f:
            return [json.loads(line) for line in f if line.strip()]

    def say(self, text, **kw):
        return self.request("POST", "/api/say", {"text": text}, kw.get("cookie", self.cookie), kw.get("header", True))[:2]

    def test_never_the_real_one(self):
        self.assertTrue(self.saved.startswith(os.environ["HOME"]), self.saved)

    def test_say_runs_quiet_as_the_phone(self):
        status, body = self.say("  lights\npurple ")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "reply": "Did: lights purple", "done": True})
        self.assertEqual(self.calls(), [{"args": ["quiet", "lights purple"], "via": "phone"}])

    def test_say_not_understood(self):
        status, body = self.say("nope")
        self.assertEqual(status, 200)
        self.assertFalse(body["done"])
        self.assertEqual(body["reply"], "I don't know how to do that yet.")

    def test_say_needs_text_sign_in_and_header(self):
        self.assertEqual(self.say("   ")[0], 400)
        self.assertEqual(self.say("tv off", cookie="")[0], 401)
        self.assertEqual(self.say("tv off", header=False)[0], 403)
        self.assertEqual(self.calls(), [])

    def test_say_caps_length(self):
        self.say("x" * 1000)
        self.assertEqual(len(self.calls()[0]["args"][1]), 300)

    def test_say_without_an_answer(self):
        status, body = self.say("silent")
        self.assertEqual(status, 400)
        self.assertIn("didn't answer", body["error"])

    def test_routines_for_buttons(self):
        status, body, _ = self.request("GET", "/api/switchboard", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "available": True, "routines": ["movie night", "good night"]})
        self.assertEqual(self.calls()[0]["args"], ["commands"])
        self.assertEqual(self.request("GET", "/api/switchboard")[0], 401)

    def test_not_installed(self):
        couchd.SWITCHBOARD = os.path.join(TMP, "missing.py")
        status, body, _ = self.request("GET", "/api/switchboard", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertFalse(body["available"])
        status, body = self.say("tv off")
        self.assertEqual(status, 400)
        self.assertIn("isn't installed", body["error"])


class Recap(WebCase):
    def setUp(self):
        super().setUp()
        self.cookie = self.login()
        self.saved = couchd.RECAP
        couchd.RECAP = os.path.join(TMP, "recap", "latest.html")
        os.makedirs(os.path.dirname(couchd.RECAP), exist_ok=True)

    def tearDown(self):
        if os.path.exists(couchd.RECAP):
            os.remove(couchd.RECAP)
        couchd.RECAP = self.saved

    def get(self, cookie=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", "/api/recap", headers={"Cookie": self.cookie if cookie is None else cookie})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, body, r.getheader("Content-Type"), r.getheader("Content-Security-Policy")

    def test_never_the_real_one(self):
        self.assertTrue(self.saved.startswith(os.environ["HOME"]), self.saved)

    def test_serves_the_page_sandboxed(self):
        with open(couchd.RECAP, "w") as f:
            f.write("<!doctype html><title>Build Log</title><script>1</script>")
        status, body, ctype, csp = self.get()
        self.assertEqual(status, 200)
        self.assertIn(b"Build Log", body)
        self.assertTrue(ctype.startswith("text/html"))
        # Opaque origin: the page's own script can never call this app's API.
        self.assertTrue(csp.startswith("sandbox allow-scripts;"), csp)
        self.assertNotIn("allow-same-origin", csp)
        self.assertIn("default-src 'none'", csp)  # no fetch/XHR anywhere

    def test_needs_sign_in(self):
        with open(couchd.RECAP, "w") as f:
            f.write("<p>private</p>")
        status, body, _, _ = self.get(cookie="")
        self.assertEqual(status, 401)
        self.assertNotIn(b"private", body)

    def test_missing_page_explains(self):
        status, body, ctype, csp = self.get()
        self.assertEqual(status, 404)
        self.assertIn(b"Sunday", body)
        self.assertTrue(csp.startswith("sandbox"))

    def test_too_big(self):
        with open(couchd.RECAP, "wb") as f:
            f.truncate(couchd.RECAP_MAX + 1)
        self.assertEqual(self.get()[0], 413)

    def test_app_links_it(self):
        with open(os.path.join(couchd.WEB, "index.html")) as f:
            self.assertIn('href="/api/recap"', f.read())


class AppNames(unittest.TestCase):
    def test_names(self):
        self.assertEqual(couchd.app_name("com.netflix.ninja"), "Netflix")
        self.assertEqual(couchd.app_name("com.example.coolapp"), "Example")
        self.assertEqual(couchd.app_name("org.videolan.vlc"), "Videolan")
        self.assertTrue(couchd.HIDDEN_APPS.match("dev.projectivy.blueprint.app"))
        self.assertFalse(couchd.HIDDEN_APPS.match("com.netflix.ninja"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
