#!/usr/bin/env python3
"""Couch Command tests. Run: python3 -I tests/test_couchd.py

Uses a throwaway state dir, a fake `omarchy-shell`, fake Steam/theme files and a
fake QuickPuff daemon on a temp socket; nothing touches the real TV, display,
audio or Peak.
"""

import base64
import glob
import hashlib
import http.client
import http.server
import json
import os
import re
import socket
import sqlite3
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
import zlib

TMP = tempfile.mkdtemp(prefix="couch-test-")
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
  app|input|link|sound) echo ok ;;
esac
""")
os.chmod(os.path.join(BIN, "omarchy-shell"), 0o755)
os.environ["PATH"] = BIN + os.pathsep + os.environ["PATH"]

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import couchd  # noqa: E402


def set_ps5(value):
    with couchd._cfg_lock:
        cfg = couchd.load_config()
        cfg["ps5_input"] = value
        couchd.save_config(cfg)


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
        self.assertEqual(games[0]["art"], "")  # a shortcut with no custom art

        # Custom art from Steam's grid folder: the portrait cover wins over the wide one.
        grid = os.path.join(cfg, "grid")
        os.makedirs(grid, exist_ok=True)
        open(os.path.join(grid, "7.png"), "wb").close()
        self.assertTrue(couchd.all_games(fresh=True)[0]["art"].endswith("grid/7.png"))
        open(os.path.join(grid, "7p.jpg"), "wb").close()
        self.assertTrue(couchd.all_games(fresh=True)[0]["art"].endswith("grid/7p.jpg"))

    def test_emulator_games_from_omakade(self):
        root = os.path.join(couchd.HOME, "emu")
        os.makedirs(root, exist_ok=True)
        files = {n: os.path.join(root, n) for n in ("mkw.nup", "mps.nsp", "gow2.iso", "gone.nsp",
                                                     "hidden.iso", "pick.jpg", "scan.jpg")}
        for n, p in files.items():
            if n != "gone.nsp":
                open(p, "wb").close()
        os.makedirs(os.path.dirname(couchd.OMAKADE_DB), exist_ok=True)
        con = sqlite3.connect(couchd.OMAKADE_DB)
        con.executescript("""
            create table lichii_games (game_id text, name text, path text, cover_path text,
                                       last_played integer, hidden integer);
            create table ryujinx_games (game_id text, name text, path text, cover_path text,
                                        flatpak_app_id text, last_played integer, hidden integer);
            create table pcsx2_games (game_id text, name text, path text, serial text, cover_path text,
                                      last_played integer, hidden integer);
            create table artwork_overrides (source text, runner text, app_id text, cover_path text);
        """)
        con.execute("insert into lichii_games values (?,?,?,?,?,0)",
                    ("path:" + files["mkw.nup"], "Mario Kart World", files["mkw.nup"], files["scan.jpg"], 30))
        con.execute("insert into ryujinx_games values (?,?,?,?,?,?,0)",
                    ("01006FE013472000", "Mario Party Superstars", files["mps.nsp"], "", "", 20))
        con.execute("insert into ryujinx_games values (?,?,?,?,?,?,0)",
                    ("0100000000000001", "Deleted Game", files["gone.nsp"], "", "", 99))
        con.execute("insert into pcsx2_games values (?,?,?,?,?,?,0)",
                    ("SCES-54206", "God of War II", files["gow2.iso"], "SCES-54206", "", 10))
        con.execute("insert into pcsx2_games values (?,?,?,?,?,?,1)",
                    ("SLUS-00001", "Hidden Game", files["hidden.iso"], "SLUS-00001", "", 50))
        con.execute("insert into artwork_overrides values (?,?,?,?)",
                    ("Ryujinx", "", "01006FE013472000", files["pick.jpg"]))
        con.commit()
        con.close()
        try:
            games = {g["name"]: g for g in couchd.emulator_games()}
            self.assertEqual(sorted(games), ["God of War II", "Mario Kart World", "Mario Party Superstars"])
            self.assertEqual(games["Mario Kart World"]["launch"],
                             ["omakade", "--play", "Lichii::path:" + files["mkw.nup"]])
            self.assertEqual(games["Mario Party Superstars"]["launch"],
                             ["omakade", "--play", "Ryujinx::01006FE013472000"])
            self.assertEqual(games["God of War II"]["launch"],
                             ["omakade", "--play", "PCSX2:SCES-54206:path:" + files["gow2.iso"]])
            self.assertEqual(games["Mario Kart World"]["art"], files["scan.jpg"])
            self.assertEqual(games["Mario Party Superstars"]["art"], files["pick.jpg"])  # Omakade pick wins
            self.assertEqual(games["God of War II"]["art"], "")
            self.assertTrue(all(re.fullmatch(r"emu:\d+", g["id"]) and g["emu"] for g in games.values()))
            gid = games["God of War II"]["id"]
            self.assertEqual(couchd.find_game(gid)["name"], "God of War II")
        finally:
            os.remove(couchd.OMAKADE_DB)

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
                   "100.101.102.103", "::ffff:100.90.18.63", "fd7a:115c:a1e0::1"):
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

    def test_pc_to_ps5_turns_off(self):
        # Waking the PS5 with its controller moves the TV to it over HDMI-CEC.
        set_ps5("HDMI_3")
        try:
            self.assertEqual(self.run_watcher(["HDMI_2", "HDMI_3"]), [False])
        finally:
            set_ps5("")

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

    def test_me_says_busy_to_this_pc(self):
        # couch-update asks from 127.0.0.1 so it never restarts couchd mid-scene.
        self.assertIs(self.request("GET", "/api/me")[1]["busy"], False)
        saved = couchd.JOB.snapshot
        couchd.JOB.snapshot = lambda: {"running": True}
        try:
            self.assertIs(self.request("GET", "/api/me")[1]["busy"], True)
        finally:
            couchd.JOB.snapshot = saved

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
        self.assertEqual(state["inputs"], {"pc": "HDMI_2", "streamer": "HDMI_1", "ps5": ""})

        open(LOG, "w").close()
        self.assertEqual(self.request("POST", "/api/tv", {"action": "up"}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/key", {"key": "ok"}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/key", {"key": "ok", "long": True}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/key", {"key": "rm -rf"}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/tv/input", {"id": "streamer"}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/app", {"name": "SmartTube"}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/input", {"id": "x; reboot"}, cookie)[0], 400)
        with open(LOG) as f:
            calls = f.read().split("\n")
        self.assertIn("tv up", calls)
        self.assertIn("tv key ok", calls)
        self.assertIn("tv key ok_long", calls)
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

    def test_manual_input(self):
        # The Input sheet switches the TV to exactly what was tapped, even the PC's input,
        # without the PC button's display and sound steps.
        cookie = self.login()
        calls = []
        saved = couchd.pc_on_tv, couchd.off_pc
        couchd.pc_on_tv = lambda on, cfg: calls.append(("pc_on_tv", on))
        couchd.off_pc = lambda: calls.append("off_pc")
        open(LOG, "w").close()
        try:
            for port in ("HDMI_3", "HDMI_2", "HDMI_1"):
                status, body, _ = self.request("POST", "/api/tv/input", {"id": port, "manual": True}, cookie)
                self.assertEqual((status, body.get("input")), (200, port))
            for bad in ("x; reboot", "", None, "pc " * 30):
                self.assertEqual(self.request("POST", "/api/tv/input", {"id": bad, "manual": True}, cookie)[0], 400)
        finally:
            couchd.pc_on_tv, couchd.off_pc = saved
        self.assertEqual(calls, [])
        with open(LOG) as f:
            self.assertEqual([c for c in f.read().split("\n") if c.startswith("tv input")],
                             ["tv input HDMI_3", "tv input HDMI_2", "tv input HDMI_1"])

    def test_ps5_button(self):
        # The TV names the PS5's input over HDMI-CEC. The button finds it, remembers it
        # for when the PS5 rests, and takes the PC off the TV like the Streamer button.
        cookie = self.login()
        set_ps5("")
        named = {"online": True, "power": "Active", "input": "HDMI_1", "inputs": [
            {"id": "HDMI_1", "label": "Google OTT"}, {"id": "HDMI_3", "label": "PlayStation 5"}]}
        unnamed = {**named, "inputs": [{"id": "HDMI_1", "label": "Google OTT"}, {"id": "HDMI_3", "label": "HDMI 3"}]}
        calls = []
        saved = couchd.tv_status, couchd.pc_on_tv, couchd.tv_display_on
        couchd.pc_on_tv = lambda on, cfg: calls.append(on)
        couchd.tv_display_on = lambda: True
        open(LOG, "w").close()
        try:
            couchd.tv_status = lambda: unnamed      # never seen: say so, switch nothing
            status, body, _ = self.request("POST", "/api/tv/input", {"id": "ps5"}, cookie)
            self.assertEqual(status, 400)
            self.assertIn("PS5", json.dumps(body))
            self.assertEqual(self.request("GET", "/api/state", cookie=cookie)[1]["inputs"]["ps5"], "")
            couchd.tv_status = lambda: named        # named: found and switched to
            self.assertEqual(self.request("GET", "/api/state", cookie=cookie)[1]["inputs"]["ps5"], "HDMI_3")
            self.assertEqual(self.request("POST", "/api/tv/input", {"id": "ps5"}, cookie)[0], 200)
            couchd.tv_status = lambda: unnamed      # resting PS5, name gone: remembered
            self.assertEqual(self.request("POST", "/api/tv/input", {"id": "ps5"}, cookie)[0], 200)
            self.assertEqual(self.request("GET", "/api/state", cookie=cookie)[1]["inputs"]["ps5"], "HDMI_3")
        finally:
            couchd.tv_status, couchd.pc_on_tv, couchd.tv_display_on = saved
            set_ps5("")
        with open(LOG) as f:
            self.assertEqual(f.read().split("\n").count("tv input HDMI_3"), 2)
        self.assertEqual(calls, [False, False])

    def test_ps5_label_variants(self):
        for label, hit in (("PS5", True), ("PlayStation 5", True), ("ps 5", True),
                           ("HDMI 3", False), ("PS55 Soundbar", False), ("Google OTT", False)):
            self.assertEqual(bool(couchd.PS5_LABEL.search(label)), hit, label)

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

    def test_ps5_on_pc_port_does_not_turn_pc_on_tv(self):
        cookie = self.login()
        set_ps5("HDMI_2")
        calls = []
        saved = couchd.pc_on_tv, couchd.tv_display_on, couchd.tv_status
        couchd.pc_on_tv = lambda on, cfg: calls.append(on)
        couchd.tv_display_on = lambda: True
        couchd.tv_status = lambda: {"online": True, "power": "Active", "input": "HDMI_1",
                                    "inputs": [{"id": "HDMI_2", "label": "PS5 Game Console"}]}
        try:
            status, body, _ = self.request("POST", "/api/tv/input", {"id": "ps5"}, cookie)
            self.assertEqual((status, body.get("input")), (200, "HDMI_2"))
        finally:
            couchd.pc_on_tv, couchd.tv_display_on, couchd.tv_status = saved
            set_ps5("")
        self.assertEqual(calls, [False])

    def test_malformed_json_types_return_400(self):
        cookie = self.login()
        for path, body in (
            ("/api/tv", {"action": "volume", "value": None}),
            ("/api/tv", {"action": ["up"]}),
            ("/api/tv/input", {"id": ["pc"]}),
            ("/api/tv/key", {"key": ["up"]}),
            ("/api/audio", {"to": ["desk"]}),
            ("/api/bedroom/tv", {"action": ["up"]}),
            ("/api/bedroom/key", {"key": ["up"]}),
        ):
            status, data, _ = self.request("POST", path, body, cookie)
            self.assertEqual(status, 400, (path, body))
            self.assertFalse(data["ok"])

    def test_expired_token_rejected(self):
        cookie = self.login()
        raw_token = cookie.split("=", 1)[1]
        h = couchd.token_hash(raw_token)
        with couchd._cfg_lock:
            cfg = couchd.load_config()
            cfg["tokens"][h]["since"] = int(time.time()) - couchd.TOKEN_AGE - 10
            couchd.save_config(cfg)
        self.assertEqual(self.request("GET", "/api/state", cookie=cookie)[0], 401)

    def test_logout_revokes_session(self):
        cookie = self.login()
        self.assertEqual(self.request("GET", "/api/state", cookie=cookie)[0], 200)
        status, body, set_cookie = self.request("POST", "/api/logout", {}, cookie)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertIn("Max-Age=0", set_cookie)
        self.assertEqual(self.request("GET", "/api/state", cookie=cookie)[0], 401)

    def test_devices_cli_lists_and_revokes(self):
        cookie = self.login()
        tok = cookie.split("=", 1)[1]
        prefix = couchd.token_hash(tok)[:8]
        self.assertEqual(couchd.cmd_devices([]), 0)
        self.assertEqual(couchd.cmd_devices(["--revoke", prefix]), 0)
        self.assertEqual(self.request("GET", "/api/state", cookie=cookie)[0], 401)
        cookie2 = self.login()
        self.assertEqual(couchd.cmd_devices(["--revoke", "all"]), 0)
        self.assertEqual(self.request("GET", "/api/state", cookie=cookie2)[0], 401)

    def test_tv_quick_controls_and_link(self):
        cookie = self.login()
        open(LOG, "w").close()
        self.assertEqual(self.request("POST", "/api/tv/link", {"url": "https://youtu.be/dQw4w9WgXcQ"}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/link", {"url": "javascript:alert(1)"}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/tv/sleep", {"minutes": 30}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/sleep", {"minutes": 999}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/tv/screen", {}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/backlight", {"level": 65}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/backlight", {"level": 150}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/tv/sound", {"mode": "movie"}, cookie)[0], 200)
        self.assertEqual(self.request("POST", "/api/tv/sound", {"mode": "bogus"}, cookie)[0], 400)
        with open(LOG) as f:
            calls = f.read().splitlines()
        self.assertIn("tv link https://youtu.be/dQw4w9WgXcQ", calls)
        self.assertIn("tv sleep 30", calls)
        self.assertIn("tv picture", calls)
        self.assertIn("tv backlight 65", calls)
        self.assertIn("tv sound movie", calls)

    def test_tv_picture_route_clears_picture_flag(self):
        cookie = self.login()
        open(couchd.PICTURE_FLAG, "w").close()
        saved = couchd.tv_picture
        seen = []
        couchd.tv_picture = lambda mode: (seen.append(mode), True)[1]
        try:
            self.assertEqual(self.request("POST", "/api/tv/picture", {"mode": "bogus"}, cookie)[0], 400)
            self.assertEqual(self.request("POST", "/api/tv/picture", {"mode": "filmMaker"}, cookie)[0], 200)
        finally:
            couchd.tv_picture = saved
            try:
                os.remove(couchd.PICTURE_FLAG)
            except FileNotFoundError:
                pass
        self.assertEqual(seen, ["filmMaker"])
        self.assertFalse(os.path.exists(couchd.PICTURE_FLAG))

    def test_dual_stack_server_binds(self):
        srv = couchd.bind_server(0)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port = srv.server_address[1]
            self.assertGreater(port, 0)
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("GET", "/api/me")
            data = json.loads(c.getresponse().read())
            c.close()
            self.assertIs(data["ok"], True)
            self.assertIn("busy", data)  # IPv4-mapped ::ffff:127.0.0.1 still counts as loopback
        finally:
            srv.shutdown()
            srv.server_close()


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
        files = [p for p in glob.glob(os.path.join(root, "web", "**"), recursive=True) if os.path.isfile(p)]
        self.assertTrue(any(p.endswith(".js") for p in files))
        for path in [os.path.join(root, "couchd.py")] + files:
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


class FindRemote(WebCase):
    """Find my remote: one quick KEYCODE_PAIRING on the living-room Streamer over adb."""

    def setUp(self):
        super().setUp()
        self.log = os.path.join(TMP, "findremote-adb.log")
        self.adb = os.path.join(TMP, "findremote-adb")
        with open(self.adb, "w") as f:
            f.write(f"""#!/bin/sh
echo "$*" >> {self.log!r}
[ "$1" = devices ] && printf 'List of devices attached\\n192.0.2.9:5555\\tdevice\\n'
exit 0
""")
        os.chmod(self.adb, 0o755)
        open(self.log, "w").close()
        self.state = os.path.join(TMP, "streamer-state")
        os.makedirs(self.state, exist_ok=True)
        self.saved = couchd.ADB_CANDIDATES, couchd.STREAMER_STATE
        couchd.ADB_CANDIDATES, couchd.STREAMER_STATE = (self.adb,), self.state

    def tearDown(self):
        couchd.ADB_CANDIDATES, couchd.STREAMER_STATE = self.saved
        super().tearDown()

    def test_rings_the_streamer_remote(self):
        with open(os.path.join(self.state, "atv.json"), "w") as f:
            json.dump({"host": "192.0.2.9"}, f)
        cookie = self.login()
        self.assertEqual(self.request("POST", "/api/tv/findremote", {}, cookie)[0], 200)
        with open(self.log) as f:
            calls = f.read().splitlines()
        self.assertIn("-s 192.0.2.9:5555 shell input keyevent KEYCODE_PAIRING", calls)
        self.assertNotIn("connect 192.0.2.9:5555", calls)  # already connected: no reconnect

    def test_not_paired_says_so(self):
        try:
            os.remove(os.path.join(self.state, "atv.json"))
        except FileNotFoundError:
            pass
        cookie = self.login()
        status, body, _ = self.request("POST", "/api/tv/findremote", {}, cookie)
        self.assertEqual(status, 400)
        self.assertIn("Streamer", json.dumps(body))
        with open(self.log) as f:
            self.assertEqual(f.read(), "")

    def test_needs_sign_in(self):
        self.assertEqual(self.request("POST", "/api/tv/findremote", {})[0], 401)


class StreamNight(WebCase):
    """Game Night over the network: Moonlight on the Streamer starts Sunshine's Steam app."""

    UUID = "CED7E91B-0F0F-0625-D717-1DA22AEA2887"

    def setUp(self):
        super().setUp()
        self.log = os.path.join(TMP, "stream-adb.log")
        self.adb = os.path.join(TMP, "stream-adb")
        with open(self.adb, "w") as f:
            f.write(f"""#!/bin/sh
echo "$*" >> {self.log!r}
case "$*" in
  devices) printf 'List of devices attached\\n192.0.2.9:5555\\tdevice\\n' ;;
  *"pm path com.limelight"*) echo package:/data/app/com.limelight/base.apk ;;
  *topResumedActivity*) printf '  topResumedActivity=ActivityRecord{{6f2f2a0 u0 %s t2016}}\\n' "$(cat {self.log!r}.top)" ;;
esac
exit 0
""")
        os.chmod(self.adb, 0o755)
        open(self.log, "w").close()
        self.set_top("com.limelight/.Game")
        # Fake tv.py: records picture modes.
        self.tvlog = os.path.join(TMP, "stream-tv.log")
        self.bridge = os.path.join(TMP, "stream-tv.py")
        with open(self.bridge, "w") as f:
            f.write(f"""import json, sys
with open({self.tvlog!r}, "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
print(json.dumps({{"ok": True}}))
""")
        open(self.tvlog, "w").close()
        try:
            os.remove(couchd.PICTURE_FLAG)
        except FileNotFoundError:
            pass
        self.dir = os.path.join(TMP, "stream")
        self.sun, self.assets, self.box = (os.path.join(self.dir, d) for d in ("sunshine", "assets", "streamer"))
        for d in (self.sun, self.assets, self.box):
            os.makedirs(d, exist_ok=True)
        with open(os.path.join(self.assets, "steam.png"), "wb") as f:
            f.write(b"steam picture")
        with open(os.path.join(self.sun, "apps.json"), "w") as f:
            json.dump({"apps": [{"name": "Steam", "image-path": "steam.png"}, {"name": "Desktop"}]}, f)
        with open(os.path.join(self.sun, "sunshine_state.json"), "w") as f:
            json.dump({"root": {"uniqueid": self.UUID}}, f)
        with open(os.path.join(self.box, "atv.json"), "w") as f:
            json.dump({"host": "192.0.2.9"}, f)
        self.screens = []
        self.saved = (couchd.ADB_CANDIDATES, couchd.STREAMER_STATE, couchd.SUNSHINE_DIR, couchd.SUNSHINE_ASSETS,
                      couchd.streaming, couchd.detach, couchd.sunshine, couchd.TV_BRIDGE, couchd.watch_picture)
        self.saved_status = couchd.tv_status
        self.set_input("HDMI_1")
        couchd.tv_status = lambda: {"online": True, "power": "Active", "input": self.input}
        couchd.TV_BRIDGE = self.bridge
        self.watched = []
        couchd.watch_picture = self.watched.append
        couchd.ADB_CANDIDATES, couchd.STREAMER_STATE = (self.adb,), self.box
        couchd.SUNSHINE_DIR, couchd.SUNSHINE_ASSETS = self.sun, self.assets
        couchd.streaming = lambda: "BEDROOM" in self.screens
        self.launched, self.api = [], []
        couchd.detach = self.launched.append
        couchd.sunshine = lambda path, body=None: self.api.append(path) or {"status": True}

    def test_volume_moves_by_one_whatever_the_plugins_step(self):
        cookie = self.login()
        self.addCleanup(setattr, couchd, "tv_driver", couchd.tv_driver)  # tearDown puts tv_status back
        self.addCleanup(setattr, couchd, "tv", couchd.tv)
        room = {"online": True, "volume": 24}
        sent = []

        def tv(verb, *rest, **_):
            sent.append((verb, *rest))
            if verb == "volume":
                room["volume"] = rest[0]
            return "ok"
        couchd.tv_driver, couchd.tv, couchd.tv_status = lambda cfg=None: "plugin", tv, lambda: dict(room)

        def press(act):
            self.assertEqual(self.request("POST", "/api/tv", {"action": act}, cookie)[0], 200)
            return sent[-1]
        self.assertEqual([press(a) for a in ("up", "up", "down")], [("volume", 25), ("volume", 26), ("volume", 25)])
        room["volume"] = 100
        self.assertEqual(press("up"), ("volume", 100))
        room["volume"] = 0
        self.assertEqual(press("down"), ("volume", 0))
        room.update(online=False)
        self.assertEqual(press("up"), ("up",))  # no reading to count from: leave it to the plugin
        couchd.tv_driver, room["online"] = lambda cfg=None: "roku", True
        self.assertEqual(press("down"), ("down",))

    def test_menus_sends_buttons_to_the_tv_itself(self):
        cookie = self.login()
        driver, couchd.tv_driver = couchd.tv_driver, lambda cfg=None: "plugin"
        self.addCleanup(setattr, couchd, "tv_driver", driver)
        sent, old = [], couchd.tv
        couchd.tv = lambda *a, **k: sent.append(a) or "ok"
        self.addCleanup(setattr, couchd, "tv", old)
        for key in ("right", "ok", "settings"):
            self.assertEqual(self.request("POST", "/api/tv/key", {"key": key, "menus": True}, cookie)[0], 200)
        with open(self.tvlog) as f:
            self.assertEqual(f.read().split("\n")[:3], ["button RIGHT", "button ENTER", "button QMENU"])
        self.assertEqual(sent, [])  # none of them went to the box on screen
        self.assertEqual(self.request("POST", "/api/tv/key", {"key": "next", "menus": True}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/tv/key", {"key": "ok"}, cookie)[0], 200)
        self.assertEqual(sent, [("key", "ok")])
        with open(self.bridge, "w") as f:
            f.write('print(\'{"ok": false, "error": "TV did not answer"}\')')
        status, body, _ = self.request("POST", "/api/tv/key", {"key": "ok", "menus": True}, cookie)
        self.assertGreaterEqual(status, 400)
        self.assertIn("didn't take", body["error"])

    def tearDown(self):
        try:
            os.remove(couchd.PICTURE_FLAG)
        except FileNotFoundError:
            pass
        (couchd.ADB_CANDIDATES, couchd.STREAMER_STATE, couchd.SUNSHINE_DIR, couchd.SUNSHINE_ASSETS,
         couchd.streaming, couchd.detach, couchd.sunshine, couchd.TV_BRIDGE, couchd.watch_picture) = self.saved
        couchd.tv_status = self.saved_status
        super().tearDown()

    def set_input(self, port):
        self.input = port

    def set_top(self, activity):
        with open(self.log + ".top", "w") as f:
            f.write(activity)

    def pictures(self):
        with open(self.tvlog) as f:
            return [line.split()[1] for line in f.read().splitlines() if line.startswith("picturemode")]

    def adb_calls(self):
        with open(self.log) as f:
            return f.read().splitlines()

    def test_app_ids_follow_sunshine(self):
        # Name + SHA-256 of the picture; no picture of its own = the name alone.
        steam = zlib.crc32(("Steam" + hashlib.sha256(b"steam picture").hexdigest()).encode())
        steam = abs(steam - (1 << 32) if steam >= 1 << 31 else steam)
        self.assertEqual(couchd.sunshine_app_id("Steam"), str(steam))
        desk = zlib.crc32(b"Desktop")
        self.assertEqual(couchd.sunshine_app_id("Desktop"), str(abs(desk - (1 << 32) if desk >= 1 << 31 else desk)))
        self.assertEqual(couchd.sunshine_app_id("Nope"), "")
        # Two apps that hash the same: the second adds its place in the list.
        with open(os.path.join(self.sun, "apps.json"), "w") as f:
            json.dump({"apps": [{"name": "Twin"}, {"name": "Twin"}]}, f)
        self.assertEqual(couchd.sunshine_app_id("Twin"), couchd._crc_id("Twin"))
        self.assertEqual(couchd.sunshine_uuid(), self.UUID)

    def run_scene(self, game=None):
        steps = []
        cfg = {**couchd.DEFAULTS}
        saved = couchd.switch_input, couchd.tv_status
        inputs = []
        couchd.switch_input = inputs.append
        couchd.tv_status = lambda: {"online": True, "power": "Active", "inputs": [{"id": "HDMI_1"}]}
        try:
            couchd.stream_night(cfg, game)(steps.append)
        finally:
            couchd.switch_input, couchd.tv_status = saved
        return steps, inputs

    def test_game_night_streams_big_picture(self):
        # Sunshine's prep makes the screen once Moonlight asks for the app.
        self.screens.append("BEDROOM")
        steps, inputs = self.run_scene()
        self.assertEqual(inputs, ["HDMI_1"])           # the TV goes to the Streamer, not the PC
        start = [c for c in self.adb_calls() if "ShortcutTrampoline" in c]
        self.assertEqual(len(start), 1)
        self.assertIn(f"--es UUID {self.UUID}", start[0])
        self.assertIn(f"--es AppId {couchd.sunshine_app_id('Steam')}", start[0])
        self.assertIn("-s 192.0.2.9:5555 shell am start -n com.limelight/.ShortcutTrampoline", start[0])
        self.assertEqual(self.launched, [])
        self.assertIn("Starting the stream", steps)
        # Game Optimizer once Moonlight shows the stream; the films picture is owed afterwards.
        self.assertEqual(self.pictures(), ["game"])
        self.assertTrue(os.path.exists(couchd.PICTURE_FLAG))
        self.assertEqual(len(self.watched), 1)

    def test_films_picture_only_comes_back_over_moonlight(self):
        cfg = {**couchd.DEFAULTS}
        open(couchd.PICTURE_FLAG, "w").close()
        self.set_top("com.spocky.projengmenu/.ui.home.MainActivity")   # home screen: maybe HDR
        self.assertFalse(couchd.restore_picture(cfg))
        self.assertEqual(self.pictures(), [])
        self.set_top("com.limelight/.AppView")                         # Moonlight's menu: SDR
        self.assertTrue(couchd.restore_picture(cfg))
        self.assertEqual(self.pictures(), ["filmMaker"])
        self.assertFalse(os.path.exists(couchd.PICTURE_FLAG))
        self.assertTrue(couchd.restore_picture(cfg))                   # nothing owed: no second write
        self.assertEqual(self.pictures(), ["filmMaker"])

    def test_films_picture_never_lands_on_another_input(self):
        cfg = {**couchd.DEFAULTS}
        open(couchd.PICTURE_FLAG, "w").close()
        self.set_top("com.limelight/.AppView")
        self.set_input("HDMI_2")                                       # switched to the PS5 mid-stream
        self.assertFalse(couchd.restore_picture(cfg))
        self.assertEqual(self.pictures(), [])
        self.assertTrue(os.path.exists(couchd.PICTURE_FLAG))           # still owed for later
        self.set_input("HDMI_1")
        self.assertTrue(couchd.restore_picture(cfg))
        self.assertEqual(self.pictures(), ["filmMaker"])

    def test_watch_puts_the_films_picture_back_when_the_stream_ends(self):
        cfg = {**couchd.DEFAULTS}
        open(couchd.PICTURE_FLAG, "w").close()
        self.set_top("com.limelight/.AppView")
        saved_sleep = couchd.time.sleep
        couchd.time.sleep = lambda s: saved_sleep(0.01)
        try:
            self.saved[-1](cfg)    # the real watch_picture
            wait = time.monotonic() + 5
            while os.path.exists(couchd.PICTURE_FLAG) and time.monotonic() < wait:
                saved_sleep(0.05)
        finally:
            couchd.time.sleep = saved_sleep
        self.assertFalse(os.path.exists(couchd.PICTURE_FLAG))
        self.assertEqual(self.pictures(), ["filmMaker"])

    def test_no_game_picture_when_turned_off(self):
        self.screens.append("BEDROOM")
        steps = []
        saved = couchd.switch_input, couchd.tv_status
        couchd.switch_input = lambda target: None
        couchd.tv_status = lambda: {"online": True, "power": "Active"}
        try:
            couchd.stream_night({**couchd.DEFAULTS, "stream_picture": ""}, None)(steps.append)
        finally:
            couchd.switch_input, couchd.tv_status = saved
        self.assertEqual(self.pictures(), [])
        self.assertNotIn("Game picture on the TV", steps)

    def test_play_a_game_on_the_tv(self):
        self.screens.append("BEDROOM")
        game = {"name": "Vampire Survivors", "launch": ["steam", "steam://rungameid/1794680"]}
        saved = couchd.time.sleep
        couchd.time.sleep = lambda s: None
        try:
            steps, _ = self.run_scene(game)
        finally:
            couchd.time.sleep = saved
        self.assertEqual(self.launched, [game["launch"]])
        self.assertIn("Launching Vampire Survivors", steps)

    def test_stream_that_never_comes_says_so(self):
        saved = couchd.wait_for
        couchd.wait_for = lambda check, seconds, step=0.5: check()
        try:
            with self.assertRaises(RuntimeError) as e:
                self.run_scene()
        finally:
            couchd.wait_for = saved
        self.assertIn("paired", str(e.exception))

    def test_no_moonlight_on_the_streamer(self):
        with open(self.adb, "w") as f:
            f.write(f"""#!/bin/sh
echo "$*" >> {self.log!r}
[ "$1" = devices ] && printf 'List of devices attached\\n192.0.2.9:5555\\tdevice\\n'
exit 0
""")
        with self.assertRaises(RuntimeError) as e:
            self.run_scene()
        self.assertIn("Moonlight", str(e.exception))
        self.assertFalse([c for c in self.adb_calls() if "ShortcutTrampoline" in c])

    def test_back_to_desk_ends_the_stream(self):
        self.screens.append("BEDROOM")
        saved = couchd.off_pc, couchd.set_audio, couchd.set_tv_display, couchd.close_big_picture, couchd.switch_input
        couchd.off_pc = couchd.close_big_picture = lambda: None
        couchd.set_audio = couchd.set_tv_display = couchd.switch_input = lambda *a: None
        try:
            couchd.back_to_desk({**couchd.DEFAULTS}, False)(lambda s: None)
        finally:
            couchd.off_pc, couchd.set_audio, couchd.set_tv_display, couchd.close_big_picture, couchd.switch_input = saved
        self.assertEqual(self.api, ["/api/apps/close"])
        self.assertIn("-s 192.0.2.9:5555 shell input keyevent KEYCODE_HOME", self.adb_calls())
        self.assertEqual(self.pictures(), [])   # no Game picture was set, so none to undo

    def test_back_to_desk_restores_the_films_picture_before_home(self):
        self.screens.append("BEDROOM")
        open(couchd.PICTURE_FLAG, "w").close()
        self.set_top("com.limelight/.AppView")
        saved = couchd.off_pc, couchd.set_audio, couchd.set_tv_display, couchd.close_big_picture, couchd.switch_input
        couchd.off_pc = couchd.close_big_picture = lambda: None
        couchd.set_audio = couchd.set_tv_display = couchd.switch_input = lambda *a: None
        try:
            couchd.back_to_desk({**couchd.DEFAULTS}, False)(lambda s: None)
        finally:
            couchd.off_pc, couchd.set_audio, couchd.set_tv_display, couchd.close_big_picture, couchd.switch_input = saved
        self.assertEqual(self.pictures(), ["filmMaker"])
        self.assertFalse(os.path.exists(couchd.PICTURE_FLAG))

    def test_back_to_desk_stream_does_not_hijack_headphones_and_restores_picture_when_stopped(self):
        open(couchd.PICTURE_FLAG, "w").close()
        self.set_top("com.limelight/.AppView")
        audio_calls = []
        saved = (couchd.off_pc, couchd.tv_display_on, couchd.audio_target, couchd.set_audio,
                 couchd.set_tv_display, couchd.close_big_picture, couchd.close_party, couchd.switch_input)
        couchd.off_pc = couchd.close_big_picture = couchd.close_party = lambda: None
        couchd.tv_display_on = lambda: False
        couchd.audio_target = lambda: ""  # e.g. USB headphones
        couchd.set_audio = audio_calls.append
        couchd.set_tv_display = couchd.switch_input = lambda *a: None
        try:
            couchd.back_to_desk({**couchd.DEFAULTS}, False)(lambda s: None)
        finally:
            (couchd.off_pc, couchd.tv_display_on, couchd.audio_target, couchd.set_audio,
             couchd.set_tv_display, couchd.close_big_picture, couchd.close_party, couchd.switch_input) = saved
        self.assertEqual(audio_calls, [])
        self.assertEqual(self.pictures(), ["filmMaker"])
        self.assertFalse(os.path.exists(couchd.PICTURE_FLAG))

    def test_adb_disconnects_offline_device(self):
        with open(self.adb, "w") as f:
            f.write(f"""#!/bin/sh
echo "$*" >> {self.log!r}
[ "$1" = devices ] && printf 'List of devices attached\\n192.0.2.9:5555\\toffline\\n'
exit 0
""")
        couchd.adb_shell("192.0.2.9", "Streamer", "echo", "ok")
        calls = self.adb_calls()
        self.assertIn("disconnect 192.0.2.9:5555", calls)
        self.assertIn("connect 192.0.2.9:5555", calls)
        self.assertLess(calls.index("disconnect 192.0.2.9:5555"), calls.index("connect 192.0.2.9:5555"))

    def test_start_moonlight_error_output_fails_fast(self):
        with open(self.adb, "w") as f:
            f.write(f"""#!/bin/sh
echo "$*" >> {self.log!r}
case "$*" in
  devices) printf 'List of devices attached\\n192.0.2.9:5555\\tdevice\\n' ;;
  *"pm path com.limelight"*) echo package:/data/app/com.limelight/base.apk ;;
  *"am start"*) echo 'Error: Activity class does not exist.' ;;
esac
exit 0
""")
        with self.assertRaises(RuntimeError) as e:
            couchd.start_moonlight("Steam")
        self.assertIn("couldn't start Moonlight", str(e.exception))

    def test_route_picks_streaming_by_default(self):
        cookie = self.login()
        picked = []
        saved = couchd.stream_night, couchd.game_night
        couchd.stream_night = lambda cfg, game: (picked.append("stream"), lambda step: None)[1]
        couchd.game_night = lambda cfg, game: (picked.append("hdmi"), lambda step: None)[1]
        try:
            self.assertEqual(self.request("POST", "/api/gamenight", {}, cookie)[0], 200)
            wait = time.monotonic() + 3
            while couchd.JOB.snapshot()["running"] and time.monotonic() < wait:
                time.sleep(0.05)
        finally:
            couchd.stream_night, couchd.game_night = saved
        self.assertEqual(picked, ["stream"])
        state = self.request("GET", "/api/state", cookie=cookie)[1]
        self.assertEqual((state["gameNight"], state["stream"]), ("stream", False))
        self.assertEqual(state["streamApps"], ["Steam", "Desktop"])

    def test_bedroom_stream_night_and_end_stream(self):
        bed_dir = os.path.join(self.dir, "bed-state")
        os.makedirs(bed_dir, exist_ok=True)
        with open(os.path.join(bed_dir, "atv.json"), "w") as f:
            json.dump({"host": "192.0.2.11"}, f)
        with open(self.adb, "w") as f:
            f.write(f"""#!/bin/sh
echo "$*" >> {self.log!r}
case "$*" in
  devices) printf 'List of devices attached\\n192.0.2.9:5555\\tdevice\\n192.0.2.11:5555\\tdevice\\n' ;;
  *"pm path com.limelight"*) echo package:/data/app/com.limelight/base.apk ;;
esac
exit 0
""")
        self.screens.append("BEDROOM")
        power_calls = []
        saved = couchd.BEDROOM_STATE, couchd.bedroom_power, couchd.set_audio, couchd.set_tv_display
        couchd.BEDROOM_STATE = bed_dir
        couchd.bedroom_power = lambda cfg, act: power_calls.append(act) or act
        couchd.set_audio = lambda *a: self.fail("bedroom stream touched living-room audio")
        couchd.set_tv_display = lambda *a: self.fail("bedroom stream touched living-room display")
        try:
            steps = []
            couchd.bedroom_stream_night({**couchd.DEFAULTS}, None, "Desktop")(steps.append)
            self.assertEqual(power_calls, ["on"])
            self.assertEqual(couchd.stream_room(), "bedroom")
            starts = [c for c in self.adb_calls() if "ShortcutTrampoline" in c]
            self.assertEqual(len(starts), 1)
            self.assertIn("-s 192.0.2.11:5555", starts[0])
            self.assertIn("Desktop", starts[0])
            couchd.back_to_desk({**couchd.DEFAULTS}, True, "bedroom")(lambda s: None)
            self.assertEqual(power_calls, ["on", "off"])
            self.assertIn("-s 192.0.2.11:5555 shell input keyevent KEYCODE_HOME", self.adb_calls())
            self.assertEqual(couchd.stream_room(is_streaming=True), "")
        finally:
            couchd.BEDROOM_STATE, couchd.bedroom_power, couchd.set_audio, couchd.set_tv_display = saved
            couchd.clear_stream_room()

    def test_route_gamenight_bedroom_and_validation(self):
        cookie = self.login()
        picked = []
        saved = couchd.bedroom_stream_night
        couchd.bedroom_stream_night = lambda cfg, game, app=None: (picked.append(("bedroom", app)), lambda step: None)[1]
        try:
            self.assertEqual(self.request("POST", "/api/gamenight", {"room": "garage"}, cookie)[0], 400)
            self.assertEqual(self.request("POST", "/api/gamenight", {"room": "bedroom", "app": "bad;app"}, cookie)[0], 400)
            self.assertEqual(self.request("POST", "/api/gamenight", {"room": "bedroom", "app": "Desktop"}, cookie)[0], 200)
            wait = time.monotonic() + 3
            while couchd.JOB.snapshot()["running"] and time.monotonic() < wait:
                time.sleep(0.05)
        finally:
            couchd.bedroom_stream_night = saved
        self.assertEqual(picked, [("bedroom", "Desktop")])

    def test_tv_cable_connected_and_state_flag(self):
        cookie = self.login()
        saved = couchd.tv_status, couchd.tv_display_on
        try:
            couchd.tv_display_on = lambda: False
            couchd.tv_status = lambda: {"online": False, "display": {"connected": False}}
            self.assertFalse(self.request("GET", "/api/state", cookie=cookie)[1]["tvCable"])
            couchd.tv_status = lambda: {"online": False, "display": {"connected": True}}
            self.assertTrue(self.request("GET", "/api/state", cookie=cookie)[1]["tvCable"])
            # Display active overrides even if status omits display metadata.
            couchd.tv_display_on = lambda: True
            couchd.tv_status = lambda: {"online": False}
            self.assertTrue(self.request("GET", "/api/state", cookie=cookie)[1]["tvCable"])
        finally:
            couchd.tv_status, couchd.tv_display_on = saved

    def test_party_night_streams_cable_free(self):
        steps, inputs, placed, ran = [], [], [], []
        hdmi_calls = []
        saved = (couchd.run, couchd.switch_input, couchd.start_moonlight, couchd.monitor_id,
                 couchd.clients, couchd.place_on_tv, couchd.close_party, couchd.set_tv_display,
                 couchd.set_audio, couchd.tv_status, couchd.shutil.which, couchd.time.sleep)
        self.screens.clear()

        def fake_run(cmd, timeout=15):
            ran.append(cmd)
            return True, ""

        def fake_moonlight(app, **kw):
            ran.append(["moonlight", app])
            self.screens.append("BEDROOM")

        couchd.run = fake_run
        couchd.switch_input = inputs.append
        couchd.start_moonlight = fake_moonlight
        couchd.monitor_id = lambda out=None: 9 if out == couchd.STREAM_OUTPUT else None
        couchd.clients = lambda: [{"address": "0x1"}]
        couchd.place_on_tv = lambda before, seconds=90, output=None: placed.append((before, output))
        couchd.close_party = lambda: ran.append(["close_party"])
        couchd.set_tv_display = lambda on: hdmi_calls.append(("display", on))
        couchd.set_audio = lambda to: hdmi_calls.append(("audio", to))
        couchd.tv_status = lambda: {"online": True, "power": "Active", "input": "HDMI_1",
                                    "display": {"connected": False}}
        couchd.shutil.which = lambda b: "/usr/bin/brave" if b == "brave" else None
        couchd.time.sleep = lambda _: None
        try:
            couchd.party_night({**couchd.DEFAULTS, "stream_picture": ""})(steps.append)
        finally:
            (couchd.run, couchd.switch_input, couchd.start_moonlight, couchd.monitor_id,
             couchd.clients, couchd.place_on_tv, couchd.close_party, couchd.set_tv_display,
             couchd.set_audio, couchd.tv_status, couchd.shutil.which, couchd.time.sleep) = saved
        self.assertEqual(inputs, ["HDMI_1"])
        self.assertIn(["systemctl", "--user", "start", "last-call"], ran)
        self.assertIn(["moonlight", couchd.PARTY_APP], ran)
        self.assertEqual(hdmi_calls, [])
        self.assertEqual(placed, [({"0x1"}, couchd.STREAM_OUTPUT)])
        self.assertEqual(len(self.launched), 1)
        self.assertIn(f"--app={couchd.PARTY_URL}", self.launched[0])

    def test_party_night_uses_hdmi_only_when_configured_and_cabled(self):
        steps, inputs, placed, hdmi_calls, moonlight_calls = [], [], [], [], []
        saved = (couchd.run, couchd.switch_input, couchd.start_moonlight, couchd.clients,
                 couchd.place_on_tv, couchd.close_party, couchd.set_tv_display, couchd.set_audio,
                 couchd.on_pc, couchd.focus_tv, couchd.tv_status, couchd.shutil.which, couchd.time.sleep)
        couchd.run = lambda cmd, timeout=15: (True, "")
        couchd.switch_input = inputs.append
        couchd.start_moonlight = lambda app, **kw: moonlight_calls.append(app)
        couchd.clients = lambda: [{"address": "0x2"}]
        couchd.place_on_tv = lambda before, seconds=90, output=None: placed.append((before, output))
        couchd.close_party = lambda: None
        couchd.set_tv_display = lambda on: hdmi_calls.append(("display", on))
        couchd.set_audio = lambda to: hdmi_calls.append(("audio", to))
        couchd.on_pc = lambda cfg: hdmi_calls.append(("on_pc",))
        couchd.focus_tv = lambda: hdmi_calls.append(("focus_tv",))
        couchd.tv_status = lambda: {"online": True, "power": "Active", "input": "HDMI_2",
                                    "display": {"connected": True}}
        couchd.shutil.which = lambda b: "/usr/bin/brave" if b == "brave" else None
        couchd.time.sleep = lambda _: None
        try:
            couchd.party_night({**couchd.DEFAULTS, "game_night": "hdmi"})(steps.append)
        finally:
            (couchd.run, couchd.switch_input, couchd.start_moonlight, couchd.clients,
             couchd.place_on_tv, couchd.close_party, couchd.set_tv_display, couchd.set_audio,
             couchd.on_pc, couchd.focus_tv, couchd.tv_status, couchd.shutil.which, couchd.time.sleep) = saved
        self.assertEqual(moonlight_calls, [])
        self.assertEqual(inputs, ["HDMI_2"])
        self.assertIn(("display", True), hdmi_calls)
        self.assertIn(("audio", "tv"), hdmi_calls)
        self.assertEqual(placed, [({"0x2"}, None)])

    def test_back_to_desk_closes_party_before_ending_stream(self):
        order = []
        self.screens.append("BEDROOM")
        saved = (couchd.close_party, couchd.end_stream, couchd.off_pc, couchd.tv_display_on,
                 couchd.audio_target, couchd.set_tv_display, couchd.close_big_picture, couchd.switch_input)
        couchd.close_party = lambda: order.append("close_party")
        couchd.end_stream = lambda cfg, room=None: order.append("end_stream")
        couchd.off_pc = couchd.close_big_picture = lambda: None
        couchd.tv_display_on = lambda: False
        couchd.audio_target = lambda: ""
        couchd.set_tv_display = couchd.switch_input = lambda *a: None
        try:
            couchd.back_to_desk({**couchd.DEFAULTS}, False)(lambda s: None)
        finally:
            (couchd.close_party, couchd.end_stream, couchd.off_pc, couchd.tv_display_on,
             couchd.audio_target, couchd.set_tv_display, couchd.close_big_picture, couchd.switch_input) = saved
        self.assertEqual(order, ["close_party", "end_stream"])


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
        self.assertEqual(self.post("/api/bedroom/key", {"key": "ok", "long": True})[0], 200)
        self.assertEqual(self.post("/api/bedroom/key", {"key": "explode"})[0], 400)
        lines = self.onn_log(3)
        # Taps go through the atv helper and the long press through adb: two channels, so
        # only the order within each one is fixed.
        self.assertEqual([l for l in lines if l.startswith("atv ")],
                         ['atv {"op": "key", "key": "DPAD_UP"}', 'atv {"op": "key", "key": "DPAD_CENTER"}'])
        self.assertEqual([l for l in lines if l.startswith("adb ")], ['adb longpress DPAD_CENTER'])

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

    def test_bedroom_link_and_nowplaying(self):
        self.assertEqual(self.post("/api/bedroom/link", {"url": "https://youtu.be/abc123"})[0], 200)
        self.assertEqual(self.post("/api/bedroom/link", {"url": "file:///etc/passwd"})[0], 400)
        self.assertEqual(self.onn_log(1), ["adb open https://youtu.be/abc123"])
        couchd._onn_np["at"] = 0.0
        status, body, _ = self.request("GET", "/api/bedroom/nowplaying", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertIn("nowPlaying", body)

    def test_needs_sign_in(self):
        self.assertEqual(self.request("GET", "/api/bedroom")[0], 401)
        self.assertEqual(self.request("POST", "/api/bedroom/key", {"key": "up"})[0], 401)


class AppNames(unittest.TestCase):
    def test_names(self):
        self.assertEqual(couchd.app_name("com.netflix.ninja"), "Netflix")
        self.assertEqual(couchd.app_name("com.example.coolapp"), "Example")
        self.assertEqual(couchd.app_name("org.videolan.vlc"), "Videolan")
        self.assertTrue(couchd.HIDDEN_APPS.match("dev.projectivy.blueprint.app"))
        self.assertFalse(couchd.HIDDEN_APPS.match("com.netflix.ninja"))


class FakeDevice(couchd.VirtualInput):
    """VirtualInput writing to a pipe instead of /dev/uinput, decoded back into events."""

    def __init__(self):
        super().__init__()
        self.r, w = os.pipe()
        self.fd = w

    def _open(self):
        pass

    def events(self):
        os.set_blocking(self.r, False)
        try:
            data = os.read(self.r, 1 << 16)
        except BlockingIOError:
            return []
        size = struct.calcsize("llHHi")
        return [struct.unpack("llHHi", data[i:i + size])[2:] for i in range(0, len(data), size)]


class PcInput(WebCase):
    """The PC tab: a virtual mouse and keyboard, and the pointer moved onto the TV."""

    def setUp(self):
        super().setUp()
        self.dev = FakeDevice()
        self.saved = (couchd.PC_INPUT, couchd.monitors, couchd.cursor_pos, couchd.move_cursor)
        couchd.PC_INPUT = self.dev
        self.moves = []
        self.cursor = [100.0, 100.0]
        couchd.cursor_pos = lambda: tuple(self.cursor)
        couchd.move_cursor = lambda x, y: (self.moves.append((int(x), int(y))), self.cursor.__setitem__(slice(None), [x, y]))
        self.screens = [{"name": "DP-2", "description": "Desk", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.25}]
        couchd.monitors = lambda: self.screens
        couchd._pointer_home["pos"] = None

    def tearDown(self):
        couchd.PC_INPUT, couchd.monitors, couchd.cursor_pos, couchd.move_cursor = self.saved
        super().tearDown()

    def test_move_scroll_and_clicks(self):
        cookie = self.login()
        self.assertEqual(self.request("POST", "/api/pc/move", {"dx": 5, "dy": -3}, cookie)[0], 200)
        self.assertEqual(self.dev.events(), [(2, 0, 5), (2, 1, -3), (0, 0, 0)])
        # Hi-res wheel every time, a classic click once 120 units add up.
        self.request("POST", "/api/pc/move", {"wheel": 80}, cookie)
        self.assertEqual(self.dev.events(), [(2, 11, 80), (0, 0, 0)])
        self.request("POST", "/api/pc/move", {"wheel": 50}, cookie)
        self.assertEqual(self.dev.events(), [(2, 11, 50), (2, 8, 1), (0, 0, 0)])
        self.request("POST", "/api/pc/button", {"button": "right"}, cookie)
        self.assertEqual(self.dev.events(), [(1, 0x111, 1), (0, 0, 0), (1, 0x111, 0), (0, 0, 0)])
        self.request("POST", "/api/pc/key", {"key": "esc"}, cookie)
        self.assertEqual(self.dev.events(), [(1, 1, 1), (0, 0, 0), (1, 1, 0), (0, 0, 0)])

    def test_text_uses_shift_and_skips_what_it_cant_type(self):
        cookie = self.login()
        status, body, _ = self.request("POST", "/api/pc/text", {"text": "aB é"}, cookie)
        self.assertEqual((status, body["skipped"]), (200, 1))
        keys = [(code, value) for kind, code, value in self.dev.events() if kind == 1]
        self.assertEqual(keys, [(30, 1), (30, 0), (42, 1), (48, 1), (48, 0), (42, 0), (57, 1), (57, 0)])

    def test_refuses_bad_input(self):
        cookie = self.login()
        for path, body in (("/api/pc/button", {"button": "side"}),
                           ("/api/pc/button", {"button": "left", "action": "hold"}),
                           ("/api/pc/key", {"key": "ctrl+alt+delete"}),
                           ("/api/pc/text", {"text": ""}),
                           ("/api/pc/text", {"text": "x" * 501}),
                           ("/api/pc/move", {"dx": "9"}),
                           ("/api/pc/move", {"dx": True})):
            self.assertEqual(self.request("POST", path, body, cookie)[0], 400, (path, body))
        self.assertEqual(self.dev.events(), [])
        self.request("POST", "/api/pc/move", {"dx": 10 ** 9}, cookie)
        self.assertEqual(self.dev.events()[0], (2, 0, 4000))  # clamped
        self.assertEqual(self.request("POST", "/api/pc/move", {"dx": 1})[0], 401)

    def test_pointer_goes_to_the_tv_and_back(self):
        cookie = self.login()
        # Nothing on the TV: the pointer stays put.
        self.assertEqual(self.request("POST", "/api/pc/pointer", {"tv": True}, cookie)[1]["screen"], "desk")
        self.assertEqual(self.moves, [])
        # A stream's virtual screen at 8000x0, 1920x1080 at scale 1: centre, then home again.
        self.screens.append({"name": couchd.STREAM_SCREEN, "description": "Headless", "x": 8000, "y": 0,
                             "width": 1920, "height": 1080, "scale": 1})
        self.assertEqual(self.request("POST", "/api/pc/pointer", {"tv": True}, cookie)[1]["screen"], "tv")
        self.assertEqual(self.moves, [(8960, 540)])
        self.request("POST", "/api/pc/pointer", {"tv": False}, cookie)
        self.assertEqual(self.moves[-1], (100, 100))
        # Leaving the tab lets go of every button in case a release got lost.
        released = [(code, value) for kind, code, value in self.dev.events() if kind == 1]
        self.assertEqual(released, [(0x110, 0), (0x111, 0), (0x112, 0), (42, 0)])

    def test_key_with_modifiers(self):
        cookie = self.login()
        # Ctrl+c presses Ctrl (29), c (46), releases c, releases Ctrl.
        self.assertEqual(self.request("POST", "/api/pc/key", {"key": "c", "mods": ["ctrl"]}, cookie)[0], 200)
        keys = [(code, value) for kind, code, value in self.dev.events() if kind == 1]
        self.assertEqual(keys, [(29, 1), (46, 1), (46, 0), (29, 0)])
        # Alt+Tab works with named keys too.
        self.assertEqual(self.request("POST", "/api/pc/key", {"key": "tab", "mods": ["alt"]}, cookie)[0], 200)
        keys = [(code, value) for kind, code, value in self.dev.events() if kind == 1]
        self.assertEqual(keys, [(56, 1), (15, 1), (15, 0), (56, 0)])
        # Single character without mods or unknown modifier is rejected.
        for bad in ({"key": "c"}, {"key": "esc", "mods": ["hyper"]}, {"key": "esc", "mods": "ctrl"}):
            self.assertEqual(self.request("POST", "/api/pc/key", bad, cookie)[0], 400, bad)

    def test_monitors_focus_and_point(self):
        cookie = self.login()
        self.screens.extend([
            {"name": "DP-3", "description": "BenQ", "model": "BenQ EX2710R",
             "x": 1536, "y": 0, "width": 2560, "height": 1440, "scale": 1.25, "focused": True},
            {"name": couchd.STREAM_SCREEN, "description": "Headless", "model": "",
             "x": 3584, "y": 0, "width": 1920, "height": 1080, "scale": 1, "focused": False},
        ])
        self.assertEqual(self.request("GET", "/api/pc/monitors")[0], 401)
        status, body, _ = self.request("GET", "/api/pc/monitors", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual([m["label"] for m in body["monitors"]], ["DP-2", "DP-3", "Stream"])
        # Cursor is at (100, 100) inside DP-2, so DP-2 is reported active.
        self.assertEqual(body["active"], "DP-2")
        # Focusing DP-3 moves the cursor to its logical center (1536 + 2048/2, 1152/2).
        status, body, _ = self.request("POST", "/api/pc/focus", {"monitor": "DP-3"}, cookie)
        self.assertEqual((status, body["monitor"]), (200, "DP-3"))
        self.assertEqual(self.moves[-1], (2560, 576))
        # Tapping at (0.5, 0.25) on DP-3 moves there and left-clicks.
        status, body, _ = self.request(
            "POST", "/api/pc/point",
            {"monitor": "DP-3", "x": 0.5, "y": 0.25, "button": "left", "action": "click"}, cookie,
        )
        self.assertEqual(status, 200)
        self.assertAlmostEqual(body["x"], 2560, delta=1)
        self.assertAlmostEqual(body["y"], 288, delta=1)
        self.assertEqual([(c, v) for k, c, v in self.dev.events() if k == 1], [(0x110, 1), (0x110, 0)])
        # Hover-only point moves without clicking.
        self.assertEqual(self.request("POST", "/api/pc/point", {"monitor": "DP-2", "x": 0.0, "y": 0.0}, cookie)[0], 200)
        self.assertEqual(self.moves[-1], (0, 0))
        self.assertEqual(self.dev.events(), [])
        # Bad monitor / coords / button refused.
        for bad in ({"monitor": "NOPE", "x": 0.5, "y": 0.5},
                    {"monitor": "DP-2", "x": "half", "y": 0.5},
                    {"monitor": "DP-2", "x": True, "y": 0.5},
                    {"monitor": "DP-2", "x": 0.5, "y": 0.5, "button": "side"}):
            self.assertEqual(self.request("POST", "/api/pc/point", bad, cookie)[0], 400, bad)

    def test_screen_frame_and_stream(self):
        cookie = self.login()
        fake_jpg = b"\xff\xd8\xff\xe0FAKEJPEG\xff\xd9"
        calls = []
        saved_cap = couchd.capture_screen
        couchd.capture_screen = lambda mon, hd=False: (calls.append((mon, hd)), fake_jpg)[1]
        try:
            # Single frame requires auth, rejects unknown monitor, serves JPEG for valid monitor.
            self.assertEqual(self.request("GET", "/api/pc/screen/frame?monitor=DP-2")[0], 401)
            self.assertEqual(self.request("GET", "/api/pc/screen/frame?monitor=MISSING", cookie=cookie)[0], 404)
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            c.request("GET", "/api/pc/screen/frame?monitor=DP-2&hd=1", headers={"Cookie": cookie})
            r = c.getresponse()
            raw = r.read()
            c.close()
            self.assertEqual((r.status, r.getheader("Content-Type"), raw), (200, "image/jpeg", fake_jpg))
            self.assertEqual(calls[-1], ("DP-2", True))

            # MJPEG stream sends boundary + JPEG part, and releases viewer on disconnect.
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            c.request("GET", "/api/pc/screen/stream?monitor=DP-2", headers={"Cookie": cookie})
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            self.assertIn("multipart/x-mixed-replace", r.getheader("Content-Type") or "")
            chunk = r.read(128)
            r.close()
            c.close()
            self.assertIn(b"--frame\r\nContent-Type: image/jpeg\r\n", chunk)
            self.assertIn(fake_jpg, chunk)
            deadline = time.monotonic() + 2.0
            while couchd.SCREEN_HUB.total_viewers > 0 and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(couchd.SCREEN_HUB.total_viewers, 0)
        finally:
            couchd.capture_screen = saved_cap

    def _ws_connect(self, cookie=None, origin=None):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        key = base64.b64encode(b"0123456789abcdef").decode()
        headers = [
            "GET /api/pc/ws HTTP/1.1",
            f"Host: 127.0.0.1:{self.port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        if cookie:
            headers.append(f"Cookie: {cookie}")
        if origin is not None:
            headers.append(f"Origin: {origin}")
        sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1) if b"\r\n\r\n" in buf else (buf, b"")
        return sock, head.decode("latin1"), rest

    def _ws_send(self, sock, obj):
        payload = json.dumps(obj).encode("utf-8")
        mask = b"\x12\x34\x56\x78"
        n = len(payload)
        if n < 126:
            hdr = bytes([0x81, 0x80 | n])
        else:
            hdr = struct.pack("!BBH", 0x81, 0x80 | 126, n)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        sock.sendall(hdr + mask + masked)

    def _ws_recv(self, sock, buf):
        def read_n(n):
            nonlocal buf
            while len(buf) < n:
                chunk = sock.recv(65536)
                if not chunk:
                    raise EOFError("closed")
                buf += chunk
            out, buf = buf[:n], buf[n:]
            return out

        while True:
            b1, b2 = read_n(2)
            op = b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", read_n(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", read_n(8))[0]
            payload = read_n(length) if length else b""
            if op == 0x9:  # reply to server ping
                mask = b"\x01\x02\x03\x04"
                sock.sendall(bytes([0x8A, 0x80 | len(payload)]) + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))
                continue
            return op, payload, buf

    def test_pc_ws_auth_and_instant_monitor_swaps(self):
        cookie = self.login()
        self.screens.extend([
            {"name": "DP-3", "description": "BenQ", "model": "BenQ EX2710R",
             "x": 1536, "y": 0, "width": 2560, "height": 1440, "scale": 1.25, "focused": False},
            {"name": couchd.STREAM_SCREEN, "description": "Headless", "model": "",
             "x": 3584, "y": 0, "width": 1920, "height": 1080, "scale": 1, "focused": False},
        ])
        # Unauthenticated, cross-origin, and non-upgrade requests are rejected.
        sock, head, _ = self._ws_connect()
        sock.close()
        self.assertIn("401", head.splitlines()[0])
        sock, head, _ = self._ws_connect(cookie=cookie, origin="http://evil.example")
        sock.close()
        self.assertIn("403", head.splitlines()[0])
        self.assertEqual(self.request("GET", "/api/pc/ws", cookie=cookie)[0], 400)

        saved_cap = couchd.capture_screen
        couchd.capture_screen = lambda mon, hd=False: f"\xff\xd8{mon}:{'hd' if hd else 'sd'}\xff\xd9".encode("latin1")
        try:
            sock, head, buf = self._ws_connect(cookie=cookie, origin=f"http://127.0.0.1:{self.port}")
            try:
                self.assertIn("101 Switching Protocols", head.splitlines()[0])
                op, data, buf = self._ws_recv(sock, buf)
                self.assertEqual(op, 0x1)
                initial = json.loads(data)
                self.assertEqual(initial["type"], "monitors")
                self.assertEqual([m["name"] for m in initial["monitors"]], ["DP-2", "DP-3", couchd.STREAM_SCREEN])

                # Rapidly swap monitors & HD 12 times (> MAX_SCREEN_VIEWERS) on one socket.
                order = [("DP-2", False), ("DP-3", False), (couchd.STREAM_SCREEN, False), ("DP-3", True)] * 3
                for gen, (mon, hd) in enumerate(order, start=1):
                    self._ws_send(sock, {"type": "watch", "monitor": mon, "hd": hd, "focus": True, "gen": gen})
                    got_frame = None
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        op, data, buf = self._ws_recv(sock, buf)
                        if op == 0x2:
                            f_gen, f_seq = struct.unpack_from("!II", data, 0)
                            if f_gen == gen:
                                got_frame = data[8:]
                                self._ws_send(sock, {"type": "ack", "gen": f_gen, "seq": f_seq})
                                break
                    self.assertEqual(got_frame, f"\xff\xd8{mon}:{'hd' if hd else 'sd'}\xff\xd9".encode("latin1"))
                    self.assertEqual(couchd.SCREEN_HUB.total_viewers, 1)

                # Input works over the same WebSocket.
                self._ws_send(sock, {"type": "key", "key": "esc"})
                self._ws_send(sock, {"type": "pause"})
                self._ws_send(sock, {"type": "ping", "t": 42})
                while True:
                    op, data, buf = self._ws_recv(sock, buf)
                    if op == 0x1 and json.loads(data).get("type") == "pong":
                        break
                self.assertEqual(couchd.SCREEN_HUB.total_viewers, 0)
                self.assertTrue(any(k == 1 and c == couchd.PC_KEYS["esc"] for k, c, _ in self.dev.events()))
            finally:
                sock.close()
            # Wait for the WS handler's finally block (which releases held keys/buttons)
            # before tearDown swaps PC_INPUT out from under it.
            self.assertTrue(couchd.wait_for(
                lambda: couchd.SCREEN_HUB.total_viewers == 0
                and any(k == 1 and c == couchd.KEY_SHIFT and v == 0 for k, c, v in self.dev.events()),
                2.0, 0.02,
            ))
        finally:
            couchd.capture_screen = saved_cap


class Goodnight(WebCase):
    """Goodnight: every ticked part on its own; one failing doesn't stop the rest."""

    def setUp(self):
        super().setUp()
        self.calls = []
        self.names = ("living_off", "bedroom_off", "peak_night", "lights_off", "onn_host", "run")
        self.saved = {n: getattr(couchd, n) for n in self.names} | {"SLEEP_DELAY": couchd.SLEEP_DELAY}
        couchd.living_off = lambda cfg, step: self.calls.append("living")
        couchd.bedroom_off = lambda cfg, step: self.calls.append("bedroom")
        couchd.peak_night = lambda: self.calls.append("peak")

        def lights():
            self.calls.append("lights")
            raise RuntimeError("no answer")
        couchd.lights_off = lights
        couchd.onn_host = lambda: "192.0.2.7"
        couchd.run = lambda cmd, timeout=10: (self.calls.append(" ".join(cmd)), (True, ""))[1]
        couchd.SLEEP_DELAY = 0.05

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(couchd, n, v)
        super().tearDown()

    def wait_job(self):
        self.assertTrue(couchd.wait_for(lambda: not couchd.JOB.snapshot()["running"], 5, 0.02))
        return couchd.JOB.snapshot()

    def test_runs_every_part_and_reports_the_one_that_failed(self):
        cookie = self.login()
        body = {"living": True, "bedroom": True, "peak": True, "lights": True, "sleep": True}
        self.assertEqual(self.request("POST", "/api/goodnight", body, cookie)[0], 200)
        job = self.wait_job()
        self.assertEqual(job["name"], "Goodnight")
        self.assertIn("desk lights (no answer)", job["error"])
        self.assertTrue(couchd.wait_for(lambda: "systemctl suspend" in self.calls, 2, 0.02))
        self.assertEqual(self.calls, ["living", "bedroom", "peak", "lights", "systemctl suspend"])

    def test_only_what_is_ticked(self):
        cookie = self.login()
        self.request("POST", "/api/goodnight", {"peak": True}, cookie)
        job = self.wait_job()
        self.assertEqual((job["error"], self.calls), ("", ["peak"]))

    def test_refusals(self):
        cookie = self.login()
        self.assertEqual(self.request("POST", "/api/goodnight", {}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/goodnight", {"sleep": "yes"}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/goodnight", {"living": True})[0], 401)
        self.assertEqual(self.calls, [])

    def test_options(self):
        cookie = self.login()
        status, body, _ = self.request("GET", "/api/goodnight", None, cookie)
        self.assertEqual(status, 200)
        self.assertEqual(set(body) - {"ok"}, {"bedroom", "peak", "lights"})


class Agents(WebCase):
    """Agents tab: Claude & Gemini Remote Control, and the Agents plugin's usage records."""

    def setUp(self):
        super().setUp()
        self.root = os.path.join(TMP, "agents")
        shutil.rmtree(self.root, ignore_errors=True)
        self.usage = os.path.join(self.root, "usage")
        self.home = os.path.join(self.root, "claude")
        self.work = os.path.join(self.root, "Work")
        self.gemini_cfg = os.path.join(self.root, "gemini-config.json")
        for d in (self.usage, self.home, self.work):
            os.makedirs(d)
        self.saved = (couchd.AGENT_USAGE, couchd.CLAUDE_HOME, couchd.GEMINI_CONFIG,
                      couchd.run, couchd.load_config)
        couchd.AGENT_USAGE, couchd.CLAUDE_HOME, couchd.GEMINI_CONFIG = self.usage, self.home, self.gemini_cfg
        self.calls = []
        self.unit = {"state": "inactive", "pid": 0}
        self.gemini_unit = {"state": "inactive", "pid": 0}
        real_load = couchd.load_config
        couchd.load_config = lambda: real_load() | {"claude_dir": self.work, "claude_mode": "auto", "gemini_name": ""}

        def fake_run(cmd, timeout=10):
            self.calls.append(cmd)
            if cmd[:3] == ["systemctl", "--user", "show"]:
                u = self.gemini_unit if cmd[3] == couchd.GEMINI_UNIT else self.unit
                return True, f"ActiveState={u['state']}\nMainPID={u['pid']}\n"
            if cmd[0] == "systemd-run":
                self.unit.update(state="active", pid=4242)
                self.write_pointer(4242)
            if cmd[:3] == ["systemctl", "--user", "stop"]:
                u = self.gemini_unit if cmd[3] == couchd.GEMINI_UNIT else self.unit
                u.update(state="inactive", pid=0)
            if cmd[:3] == ["agy", "remote-control", "start"]:
                self.gemini_unit.update(state="active", pid=5353)
                name = cmd[cmd.index("--name") + 1] if "--name" in cmd else "desk-orbital-axis"
                self.write_gemini_cfg(name)
            if cmd[:3] == ["agy", "remote-control", "stop"]:
                self.gemini_unit.update(state="inactive", pid=0)
            return True, ""
        couchd.run = fake_run

    def tearDown(self):
        couchd.AGENT_USAGE, couchd.CLAUDE_HOME, couchd.GEMINI_CONFIG, couchd.run, couchd.load_config = self.saved
        super().tearDown()

    def write_pointer(self, pid, env="env_01ABC"):
        d = os.path.join(self.home, "projects", re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(self.work)))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "bridge-pointer.json"), "w") as f:
            json.dump({"environmentId": env, "pid": pid, "dir": self.work}, f)

    def write_gemini_cfg(self, hostname):
        with open(self.gemini_cfg, "w") as f:
            json.dump({"userSettings": {"cliRemoteControlHostname": hostname}}, f)

    def record(self, agent_id, **rec):
        with open(os.path.join(self.usage, agent_id + ".json"), "w") as f:
            json.dump({"id": agent_id, "name": agent_id.title(), "ready": True,
                       "updatedAt": "2026-11-29T07:00:00+00:00"} | rec, f)

    def test_switches_can_be_hidden_and_usage_stays(self):
        have, couchd._have = couchd._have, lambda *names: True
        try:
            cfg = couchd.load_config()
            self.assertEqual(couchd.capabilities(cfg)["agents"], {"claude": True, "gemini": True, "usage": True})
            self.assertEqual(couchd.capabilities(cfg | {"agent_switches": False})["agents"],
                             {"claude": False, "gemini": False, "usage": True})
        finally:
            couchd._have = have

    def test_usage_ready_agents_claude_first_and_no_repeats(self):
        weekly = {"label": "Weekly", "title": "Shared Weekly", "percent": 0.18, "resetsAt": "2026-12-03T16:56:06Z"}
        self.record("grok", limits=[weekly, {"label": "Chat", "percent": 0.11, "resetsAt": ""}])
        self.record("grok-bot", limits=[weekly])                       # only Grok's pool again
        self.record("agy", name="Gemini", tierLabel="Pro",
                    limits=[{"label": "Session (5-hour)", "title": "Session", "percent": 0.45},
                            {"label": "Bad", "percent": True}])        # bool percent ignored
        self.record("claude", tierLabel="Max 5x", limits=[{"label": "Session (5-hour)", "percent": 1.4}])
        self.record("codex", ready=False, limits=[{"label": "x", "percent": 0.5}])  # not signed in
        self.record("cursor", limits=[])                               # nothing to show
        with open(os.path.join(self.usage, "broken.json"), "w") as f:
            f.write("{not json")
        usage = couchd.agent_usage(now=datetime_ts("2026-11-29T07:10:00+00:00"))
        self.assertEqual([a["id"] for a in usage], ["claude", "agy", "grok"])
        self.assertEqual(usage[0]["limits"][0]["percent"], 1.0)        # clamped
        self.assertEqual(usage[0]["age"], 600)
        self.assertEqual(len(usage[1]["limits"]), 1)                   # bool percent skipped
        self.assertEqual(usage[2]["limits"][0]["label"], "Shared Weekly")
        # Future updatedAt clamps age to 0 instead of going negative.
        future_usage = couchd.agent_usage(now=datetime_ts("2026-11-29T06:00:00+00:00"))
        self.assertEqual(future_usage[0]["age"], 0)

    def test_claude_link_only_from_the_running_server(self):
        cfg = couchd.load_config()
        self.write_pointer(999)                                        # an old server's record
        self.assertEqual(couchd.claude_remote(cfg), {"on": False, "ready": False,
                                                     "folder": self.work, "mode": "auto"})
        self.unit.update(state="active", pid=999)
        state = couchd.claude_remote(cfg)
        self.assertEqual(state["link"], "https://claude.ai/code?environment=env_01ABC")
        self.write_pointer(999, env="env_1?x=<script>")
        self.assertFalse(couchd.claude_remote(cfg)["ready"])
        # Non-dict bridge-pointer JSON doesn't crash, and _display_folder respects path boundaries.
        d = os.path.join(self.home, "projects", re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(self.work)))
        with open(os.path.join(d, "bridge-pointer.json"), "w") as f:
            f.write("[]")
        self.assertFalse(couchd.claude_remote(cfg)["ready"])
        self.assertEqual(couchd._display_folder(couchd.HOME + "2"), couchd.HOME + "2")

    def test_turn_on_and_off_from_the_phone(self):
        cookie = self.login()
        status, body, _ = self.request("POST", "/api/agents/claude", {"on": True}, cookie)
        self.assertEqual(status, 200)
        self.assertTrue(body["claude"]["ready"])
        start = next(c for c in self.calls if c[0] == "systemd-run")
        self.assertIn(f"WorkingDirectory={os.path.realpath(self.work)}", start)
        self.assertIn("StandardOutput=null", start)
        self.assertEqual(start[-4:], ["claude", "remote-control", "--permission-mode", "auto"])
        # On again: no second server.
        self.request("POST", "/api/agents/claude", {"on": True}, cookie)
        self.assertEqual(sum(c[0] == "systemd-run" for c in self.calls), 1)
        status, body, _ = self.request("POST", "/api/agents/claude", {"on": False}, cookie)
        self.assertEqual((status, body["claude"]["on"]), (200, False))
        self.assertIn(["systemctl", "--user", "stop", couchd.CLAUDE_UNIT], self.calls)

    def test_gemini_remote_on_and_off_from_the_phone(self):
        cookie = self.login()
        status, body, _ = self.request("GET", "/api/agents", None, cookie)
        self.assertEqual(status, 200)
        self.assertEqual(body["gemini"], {"on": False, "ready": False, "name": ""})
        status, body, _ = self.request("POST", "/api/agents/gemini", {"on": True}, cookie)
        self.assertEqual(status, 200)
        self.assertEqual(body["gemini"], {"on": True, "ready": True,
                                          "name": "desk-orbital-axis", "link": couchd.GEMINI_LINK})
        self.assertIn(["agy", "remote-control", "start", "--session"], self.calls)
        # On again: no second start.
        self.request("POST", "/api/agents/gemini", {"on": True}, cookie)
        self.assertEqual(sum(c[:3] == ["agy", "remote-control", "start"] for c in self.calls), 1)
        # Off stops the daemon.
        status, body, _ = self.request("POST", "/api/agents/gemini", {"on": False}, cookie)
        self.assertEqual((status, body["gemini"]["on"]), (200, False))
        self.assertIn(["agy", "remote-control", "stop"], self.calls)
        # Custom gemini_name is forwarded to --name.
        couchd.load_config = lambda: self.saved[4]() | {"claude_dir": self.work, "claude_mode": "auto",
                                                        "gemini_name": "living-room-pc"}
        status, body, _ = self.request("POST", "/api/agents/gemini", {"on": True}, cookie)
        self.assertEqual((status, body["gemini"]["name"]), (200, "living-room-pc"))
        self.assertIn(["agy", "remote-control", "start", "--session", "--name", "living-room-pc"], self.calls)
        # Bad hostname in config.json is ignored.
        self.write_gemini_cfg("bad name <script>")
        self.assertEqual(couchd.gemini_hostname(), "")

    def test_refusals(self):
        cookie = self.login()
        self.assertEqual(self.request("POST", "/api/agents/claude", {"on": "yes"}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/agents/claude", {"on": True})[0], 401)
        self.assertEqual(self.request("POST", "/api/agents/gemini", {"on": "yes"}, cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/agents/gemini", {"on": True})[0], 401)
        self.assertEqual(self.request("GET", "/api/agents")[0], 401)
        couchd.load_config = lambda: self.saved[4]() | {"claude_dir": self.work, "claude_mode": "yolo"}
        self.assertEqual(self.request("POST", "/api/agents/claude", {"on": True}, cookie)[0], 400)
        self.assertFalse(any(c[0] == "systemd-run" for c in self.calls))
        couchd.load_config = lambda: self.saved[4]() | {"claude_dir": self.work, "claude_mode": "auto",
                                                        "gemini_name": "../bad name"}
        self.assertEqual(self.request("POST", "/api/agents/gemini", {"on": True}, cookie)[0], 400)
        self.assertFalse(any(c[:3] == ["agy", "remote-control", "start"] for c in self.calls))


class BrowserFullscreen(unittest.TestCase):
    def setUp(self):
        self.saved = (couchd.browser_state, couchd.browser_fullscreen_button, couchd.adb_shell,
                      couchd.auto_fullscreen_browser, couchd.streamer_host)
        with couchd._fullscreen_lock:
            couchd._fullscreen_gen.clear()

    def tearDown(self):
        (couchd.browser_state, couchd.browser_fullscreen_button, couchd.adb_shell,
         couchd.auto_fullscreen_browser, couchd.streamer_host) = self.saved
        with couchd._fullscreen_lock:
            couchd._fullscreen_gen.clear()

    def test_parse_browser_state(self):
        sample = """
  ACTIVITY com.tcl.browser/.portal.home.activity.MainPageActivity fc2fc55 pid=19489 userId=0 uid=10118 displayId=0(type=INTERNAL)
      mResumed=false mStopped=true mFinished=false
  ACTIVITY com.tcl.browser/.portal.browse.activity.BrowsePageActivity 21ce03d pid=19489 userId=0 uid=10118 displayId=0(type=INTERNAL)
      mResumed=true mStopped=false mFinished=false
          InsetsSource id=3 type=ime frame=[0,0][0,0] visibleFrame=[0,1080][1920,1080] visible=false flags=
                  com.tcl.browser.view.VirtualCursorLayout{42a25a4 V.ED..... ........ 1,1-1919,1079 #7f0b0204 app:id/flVideoContainer}
                  com.tcl.common.view.BrowseHereLoading{6786ab4 G.ED..... ......I. 0,476-1920,604}
@@AUDIO@@
  AudioPlaybackConfiguration piid:4991 deviceId:1188 type:AAudio u/pid:10118/19489 state:started attr:AudioAttributes: usage=USAGE_MEDIA content=CONTENT_TYPE_UNKNOWN
"""
        st = couchd.parse_browser_state(sample)
        self.assertEqual(st, {"resumed": "BrowsePageActivity", "uid": "10118",
                              "fullscreen": True, "loading": False, "ime": False, "audio": True})

        not_fs = sample.replace("42a25a4 V.ED.....", "42a25a4 G.ED.....").replace("6786ab4 G.ED.....", "6786ab4 V.ED.....")
        not_fs = not_fs.replace("visible=false", "visible=true").replace("u/pid:10118/19489", "u/pid:99999/1")
        st2 = couchd.parse_browser_state(not_fs)
        self.assertEqual(st2, {"resumed": "BrowsePageActivity", "uid": "10118",
                               "fullscreen": False, "loading": True, "ime": True, "audio": False})

        native = """
  ACTIVITY com.tcl.browser/.portal.browse.activity.PlayWebVideoActivity a1b2 pid=19489 userId=0 uid=10118 displayId=0
      mResumed=true mStopped=false mFinished=false
@@AUDIO@@
"""
        self.assertTrue(couchd.parse_browser_state(native)["fullscreen"])
        self.assertEqual(couchd.parse_browser_state("")["resumed"], "")

    def test_parse_fullscreen_button(self):
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<hierarchy rotation="0">'
            '<node text="Exit full screen" content-desc="" bounds="[0,0][100,50]" />'
            '<node text="" content-desc="Full screen" bounds="[1400,600][1460,660]" />'
            '</hierarchy>'
            'UI hierchary dumped to: /data/local/tmp/couch-ui.xml'
        )
        self.assertEqual(couchd.parse_fullscreen_button(xml), (1430, 630))

        bh_btn = '<hierarchy><node text="Fullscreen" bounds="[850,100][1070,150]" /></hierarchy>'
        self.assertEqual(couchd.parse_fullscreen_button(bh_btn), (960, 125))
        self.assertIsNone(couchd.parse_fullscreen_button('<hierarchy><node text="Play" bounds="[0,0][100,100]" /></hierarchy>'))
        self.assertIsNone(couchd.parse_fullscreen_button("not xml"))

    def test_auto_fullscreen_sends_key_f_when_audio_starts(self):
        states = iter([
            {"resumed": "BrowsePageActivity", "uid": "10118", "fullscreen": False, "loading": True, "ime": False, "audio": False},
            {"resumed": "BrowsePageActivity", "uid": "10118", "fullscreen": False, "loading": False, "ime": False, "audio": True},
            {"resumed": "BrowsePageActivity", "uid": "10118", "fullscreen": True, "loading": False, "ime": False, "audio": True},
        ])
        calls = []
        couchd.browser_state = lambda h, n: next(states)
        couchd.adb_shell = lambda h, n, *a, **kw: (calls.append((h, a)), "")[1]
        with couchd._fullscreen_lock:
            couchd._fullscreen_gen["10.0.0.36"] = 1
        ok = couchd.auto_fullscreen_browser("10.0.0.36", "Streamer", 1,
                                            initial_wait=0, poll_step=0, max_wait=2, post_wait=0)
        self.assertTrue(ok)
        self.assertEqual(calls, [("10.0.0.36", ("input", "keyevent", "KEYCODE_F"))])

    def test_auto_fullscreen_falls_back_to_tapping_button(self):
        states = iter([
            {"resumed": "BrowsePageActivity", "uid": "10118", "fullscreen": False, "loading": False, "ime": False, "audio": True},
            {"resumed": "BrowsePageActivity", "uid": "10118", "fullscreen": False, "loading": False, "ime": False, "audio": True},
            {"resumed": "BrowsePageActivity", "uid": "10118", "fullscreen": True, "loading": False, "ime": False, "audio": True},
        ])
        calls = []
        couchd.browser_state = lambda h, n: next(states)
        couchd.browser_fullscreen_button = lambda h, n: (960, 125)
        couchd.adb_shell = lambda h, n, *a, **kw: (calls.append(a), "")[1]
        with couchd._fullscreen_lock:
            couchd._fullscreen_gen["10.0.0.36"] = 1
        ok = couchd.auto_fullscreen_browser("10.0.0.36", "Streamer", 1,
                                            initial_wait=0, poll_step=0, max_wait=2, post_wait=0)
        self.assertTrue(ok)
        self.assertEqual(calls, [("input", "keyevent", "KEYCODE_F"), ("input", "tap", "960", "125")])

    def test_auto_fullscreen_waits_for_previous_fullscreen_to_unload(self):
        states = iter([
            {"resumed": "BrowsePageActivity", "uid": "10118", "fullscreen": True, "loading": False, "ime": False, "audio": True},
            {"resumed": "BrowsePageActivity", "uid": "10118", "fullscreen": False, "loading": False, "ime": False, "audio": True},
            {"resumed": "BrowsePageActivity", "uid": "10118", "fullscreen": True, "loading": False, "ime": False, "audio": True},
        ])
        calls = []
        couchd.browser_state = lambda h, n: next(states)
        couchd.adb_shell = lambda h, n, *a, **kw: (calls.append(a), "")[1]
        with couchd._fullscreen_lock:
            couchd._fullscreen_gen["10.0.0.36"] = 1
        ok = couchd.auto_fullscreen_browser("10.0.0.36", "Streamer", 1,
                                            initial_wait=0, poll_step=0, max_wait=2, post_wait=0, old_fs_grace=5.0)
        self.assertTrue(ok)
        self.assertEqual(calls, [("input", "keyevent", "KEYCODE_F")])

    def test_auto_fullscreen_stops_when_user_leaves_browser_or_superseded(self):
        states = iter([
            {"resumed": "BrowsePageActivity", "uid": "10118", "fullscreen": False, "loading": True, "ime": False, "audio": False},
            {"resumed": "", "uid": "", "fullscreen": False, "loading": False, "ime": False, "audio": False},
        ])
        calls = []
        couchd.browser_state = lambda h, n: next(states)
        couchd.adb_shell = lambda h, n, *a, **kw: (calls.append(a), "")[1]
        with couchd._fullscreen_lock:
            couchd._fullscreen_gen["10.0.0.36"] = 1
        ok = couchd.auto_fullscreen_browser("10.0.0.36", "Streamer", 1,
                                            initial_wait=0, poll_step=0, max_wait=2, post_wait=0)
        self.assertFalse(ok)
        self.assertEqual(calls, [])

    def test_schedule_skips_youtube_and_cancels_previous(self):
        started = []
        done = threading.Event()
        couchd.auto_fullscreen_browser = lambda h, n, g: (started.append((h, n, g)), done.set())
        couchd.schedule_browser_fullscreen("10.0.0.36", "Streamer", "https://kotoplay.to/watch/peach-girl/7?lang=dub")
        self.assertTrue(done.wait(2))
        self.assertEqual(started, [("10.0.0.36", "Streamer", 1)])
        # A YouTube link cancels the previous generation without starting a watcher.
        couchd.schedule_browser_fullscreen("10.0.0.36", "Streamer", "https://youtu.be/dQw4w9WgXcQ")
        self.assertEqual(len(started), 1)
        self.assertFalse(couchd._fullscreen_gen_current("10.0.0.36", 1))


def datetime_ts(iso):
    import datetime
    return datetime.datetime.fromisoformat(iso).timestamp()


if __name__ == "__main__":
    unittest.main(verbosity=1)
