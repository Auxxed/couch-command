#!/usr/bin/env python3
"""Couch Command tests. Run: python3 -I tests/test_couchd.py

Uses a throwaway state dir, a fake `omarchy-shell` and fake Steam/theme files;
nothing touches the real TV, display or audio.
"""

import http.client
import json
import os
import struct
import sys
import tempfile
import threading
import unittest

TMP = tempfile.mkdtemp(prefix="couch-test-")
os.environ["XDG_STATE_HOME"] = os.path.join(TMP, "state")
os.environ["HOME"] = os.path.join(TMP, "home")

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
        for ip in ("10.0.0.5", "192.168.1.2", "127.0.0.1", "::1", "::ffff:10.0.0.9"):
            self.assertTrue(couchd.private(ip), ip)
        for ip in ("8.8.8.8", "100.64.0.1x", ""):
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


class Server(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main(verbosity=1)
