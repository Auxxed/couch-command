#!/usr/bin/python3 -I
"""Files the phone can fetch must not be read whole into memory.

A cover path from Steam, Lutris, or Omakade, or a file under web/, is sent
as the HTTP body. Reading it with no cap means a huge file (or a cover path
pointed at one) can exhaust memory and kill couchd. Run:
python3 -I tests/test_serve_cap.py
"""
import http.client
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

FAIL = (
    "a file over SERVE_MAX was served whole. Read it with read_capped() so a "
    "huge cover or web file can't be loaded into memory and kill couchd"
)


def couchd():
    if "couchd" in sys.modules:
        return sys.modules["couchd"]
    root = tempfile.mkdtemp(prefix="couch-serve-home-")
    os.environ["HOME"] = root
    os.environ["XDG_STATE_HOME"] = os.path.join(root, "state")
    os.environ["QUICKPUFF_SOCKET"] = os.path.join(root, "quickpuff.sock")
    import couchd as mod
    return mod


class ServeCap(unittest.TestCase):
    def setUp(self):
        self.cd = couchd()
        self.web = tempfile.mkdtemp(prefix="couch-web-")
        self.saved_web = self.cd.WEB
        self.saved_max = getattr(self.cd, "SERVE_MAX", None)
        self.had_max = hasattr(self.cd, "SERVE_MAX")
        self.cd.WEB = self.web
        self.cd.SERVE_MAX = 32
        self.httpd = self.cd.Server(("127.0.0.1", 0), self.cd.Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.cd.WEB = self.saved_web
        if self.had_max:
            self.cd.SERVE_MAX = self.saved_max
        elif hasattr(self.cd, "SERVE_MAX"):
            del self.cd.SERVE_MAX
        shutil.rmtree(self.web, ignore_errors=True)

    def get(self, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", path, headers=headers or {})
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def test_small_web_file_is_served(self):
        with open(os.path.join(self.web, "ok.txt"), "wb") as f:
            f.write(b"hello")
        status, body = self.get("/ok.txt")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"hello")

    def test_oversize_web_file_is_refused(self):
        payload = b"x" * (self.cd.SERVE_MAX + 1)
        with open(os.path.join(self.web, "big.txt"), "wb") as f:
            f.write(payload)
        status, body = self.get("/big.txt")
        self.assertNotEqual(status, 200, FAIL)
        self.assertNotIn(payload, body)

    def test_oversize_game_art_is_refused(self):
        payload = b"y" * (self.cd.SERVE_MAX + 1)
        art = os.path.join(self.web, "cover.jpg")
        with open(art, "wb") as f:
            f.write(payload)
        saved = self.cd.find_game
        self.cd.find_game = lambda gid: {"id": gid, "name": "Big", "art": art} if gid == "steam:1" else None
        with self.cd._cfg_lock:
            before = self.cd.load_config()
        try:
            with self.cd._cfg_lock:
                cfg = self.cd.load_config()
                token = "ab" * 32
                cfg["tokens"][self.cd.token_hash(token)] = {"device": "test", "since": int(time.time())}
                self.cd.save_config(cfg)
            status, body = self.get("/api/art/steam:1", {"Cookie": f"cc_token={token}"})
        finally:
            self.cd.find_game = saved
            with self.cd._cfg_lock:
                self.cd.save_config(before)
        self.assertNotEqual(status, 200, FAIL)
        self.assertNotIn(payload, body)


if __name__ == "__main__":
    unittest.main()
