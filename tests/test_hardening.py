#!/usr/bin/env python3
"""Tests for sign-in limits, signing phones out, uploads and other edges. Run: python3 -I tests/test_hardening.py

Everything outside couchd is faked, as in test_couchd.py, whose helpers this uses.
"""

import glob
import hashlib
import http.client
import json
import os
import signal
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_couchd as base  # noqa: E402
import test_home  # noqa: E402

couchd = base.couchd
HomeCase = test_home.HomeCase


class PinGuessing(HomeCase):
    def test_guesses_sent_all_at_once_are_still_limited(self):
        wrong = "0001" if self.pin != "0001" else "0002"
        couchd.LIMITER.fails.clear()
        codes = []
        # Hold the config lock so every request is inside login before any is judged.
        with couchd._cfg_lock:
            threads = [threading.Thread(target=lambda: codes.append(
                self.request("POST", "/api/login", {"pin": wrong})[0])) for _ in range(30)]
            for t in threads:
                t.start()
            time.sleep(1)
        for t in threads:
            t.join()
        self.assertEqual((codes.count(403), codes.count(429)), (5, 25))


class SignedOut(HomeCase):
    """Signing a phone out ends what it already has open, not only its next request."""

    def setUp(self):
        super().setUp()
        couchd.WS_PING_INTERVAL = 0.1
        couchd.monitors = lambda: [{"name": "DP-1", "width": 100, "height": 100, "x": 0, "y": 0, "scale": 1}]
        couchd.cursor_pos = lambda: (1.0, 1.0)

    def open_ws(self, cookie):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        s.sendall((f"GET /api/pc/ws HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                   f"Cookie: {cookie}\r\n\r\n").encode())
        self.assertIn(b"101", s.recv(64))
        return s

    def closes(self, s, seconds=3):
        end = time.monotonic() + seconds
        s.settimeout(0.2)
        while time.monotonic() < end:
            try:
                if not s.recv(4096):
                    return True
            except TimeoutError:
                pass
            except OSError:
                return True
        return False

    def test_an_open_screen_socket_closes(self):
        other = self.login()
        ws = self.open_ws(other)
        self.addCleanup(ws.close)
        self.assertFalse(self.closes(ws, 0.5))
        wanted = hashlib.sha256(other.split("=")[1].encode()).hexdigest()[:12]
        self.assertEqual(self.post("/api/devices/revoke", {"id": wanted})[0], 200)
        self.assertTrue(self.closes(ws))


class Uploads(HomeCase):
    def setUp(self):
        super().setUp()
        self.folder = os.path.join(base.TMP, f"up-{time.monotonic_ns()}")
        couchd.downloads_dir = lambda: self.folder
        couchd.notify = lambda *a: None

    def upload(self, name, data=b"hi"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("POST", "/api/send/file?name=" + couchd.urllib.parse.quote(name), data,
                  {"X-Couch": "1", "Cookie": self.cookie})
        r = c.getresponse()
        out = r.status, json.loads(r.read())
        c.close()
        return out

    def test_long_names_in_other_alphabets_are_saved(self):
        for name in ("写" * 150 + ".jpg", "🎉" * 120 + ".png", "a" * 200 + "." + "é" * 200):
            for _ in range(2):  # the second one needs room for " 2"
                status, got = self.upload(name)
                self.assertEqual(status, 200, got)
                self.assertLessEqual(len(got["name"].encode()), 255)
        self.assertEqual(len(os.listdir(self.folder)), 6)
        self.assertEqual(glob.glob(os.path.join(self.folder, "*.jpg"))[0][-4:], ".jpg")

    def test_a_file_that_appears_mid_save_is_not_replaced(self):
        os.makedirs(self.folder)
        theirs = os.path.join(self.folder, "image.jpg")
        with open(theirs, "w") as f:
            f.write("theirs")
        real = os.path.lexists
        # The other upload lands between the check and the save.
        couchd.os.path.lexists = lambda p: False if p == theirs else real(p)
        try:
            status, got = self.upload("image.jpg", b"mine")
        finally:
            couchd.os.path.lexists = real
        self.assertEqual((status, got["name"]), (200, "image 2.jpg"))
        with open(theirs) as f:
            self.assertEqual(f.read(), "theirs")
        self.assertEqual(sorted(os.listdir(self.folder)), ["image 2.jpg", "image.jpg"])


class Edges(HomeCase):
    def test_a_program_that_is_missing_is_an_answer_not_a_hangup(self):
        def gone(cmd, *a, **k):
            raise FileNotFoundError(2, "No such file or directory", cmd[0])
        couchd.detach = gone
        status, got = self.post("/api/send/link", {"url": "https://example.com"})
        self.assertEqual(status, 400)
        self.assertIn("xdg-open", got["error"])
        self.assertEqual(self.post("/api/tv", {"action": "volume", "value": 1e999})[0], 400)

    def test_a_timer_can_be_moved_when_five_are_set(self):
        timers = couchd.Timers()
        timers.FILE = os.path.join(base.TMP, "five.json")
        for n in range(5):
            timers.add(f"t{n}", 30, {"scene": f"{n}"})
        timers.add("t0", 60, {"scene": "0"})
        self.assertEqual(len(timers.view()), 5)
        with self.assertRaises(ValueError):
            timers.add("t5", 30, {"scene": "5"})
        self.assertEqual(len(timers.view()), 5)
        timers.drop(lambda t: True)

    def test_a_config_typo_keeps_a_copy(self):
        with open(couchd.CONFIG) as f:
            good = f.read()

        def put_back():
            with open(couchd.CONFIG, "w") as f:
                f.write(good)
        self.addCleanup(put_back)
        broken = good.rstrip()[:-1] + ",}"
        with open(couchd.CONFIG, "w") as f:
            f.write(broken)
        with couchd._cfg_lock:
            couchd.load_config()
        with open(couchd.CONFIG + ".bad") as f:
            self.assertEqual(f.read(), broken)
        self.assertEqual(os.stat(couchd.CONFIG + ".bad").st_mode & 0o777, 0o600)
        os.remove(couchd.CONFIG + ".bad")

    def test_closing_a_game_that_just_ended_signals_nobody(self):
        sent = []
        real_kill, real_running = couchd.os.kill, couchd.running_game

        def ends_under_us(max_age=3.0):
            got = {"id": "steam:1", "name": "Game"}
            couchd._running.update(at=0.0, game=None, pid=0)  # another phone's poll saw it gone
            return got
        couchd.os.kill = lambda pid, sig: sent.append(pid)
        couchd.running_game = ends_under_us
        try:
            with self.assertRaises(RuntimeError):
                couchd.close_game()
        finally:
            couchd.os.kill, couchd.running_game = real_kill, real_running
        self.assertEqual(sent, [])


if __name__ == "__main__":
    for name in ("Doors", "Media", "Sound", "PcApps", "Sending", "Power", "RunningGame", "Scenes", "Phones",
                 "OtherTvs", "Looks"):
        vars(test_home).pop(name, None)
    unittest.main()
