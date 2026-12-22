#!/usr/bin/env python3
"""Tests for what version 2 added: PC media, sound, apps, sending things over, scenes, timers,
pairing, other TVs and the looks. Run: python3 -I tests/test_home.py

Everything outside couchd is faked, as in test_couchd.py, whose helpers this uses.
"""

import glob
import hashlib
import http.client
import http.server
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_couchd as base  # noqa: E402

couchd = base.couchd
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")


def wait_for(test, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.02)
    return False


class HomeCase(base.WebCase):
    """Signed in, with couchd's functions put back after each test."""

    def setUp(self):
        super().setUp()
        self.kept = dict(vars(couchd))
        self.ran, self.started = [], []
        couchd.run = lambda cmd, timeout=10: (self.ran.append(list(cmd)), (True, ""))[1]
        couchd.detach = lambda cmd, *a, **k: self.started.append(list(cmd))
        self.cookie = self.login()

    def tearDown(self):
        wait_for(lambda: not couchd.JOB.snapshot()["running"])
        for name, value in self.kept.items():
            setattr(couchd, name, value)
        couchd._media.update(at=0.0, players=[], stuck={})
        couchd._running.update(at=0.0, game=None)
        couchd.forget_main_tv()

    def get(self, path):
        return self.request("GET", path, cookie=self.cookie)[:2]

    def post(self, path, body=None):
        return self.request("POST", path, body or {}, self.cookie)[:2]


class Doors(HomeCase):
    def test_every_new_route_needs_sign_in_and_the_header(self):
        for path in ("caps", "now", "media/art/" + "a" * 20, "sound", "vitals", "scenes", "devices", "pcapps",
                     "pcapps/icon/" + "a" * 16):
            self.assertEqual(self.request("GET", "/api/" + path)[0], 401, path)
        for path in ("media", "sound/volume", "pcapps/open", "send/link", "send/text", "send/clipboard", "send/file",
                     "power", "scenes/save", "scenes/run", "timers/add", "devices/revoke", "pair", "settings",
                     "tv/find", "game/close"):
            self.assertEqual(self.request("POST", "/api/" + path, {})[0], 401, path)
            self.assertEqual(self.request("POST", "/api/" + path, {}, self.cookie, header=False)[0], 403, path)
        self.assertEqual(self.ran + self.started, [])

    def test_only_the_big_bodies_may_be_big(self):
        big = {"text": "x" * 20000}
        couchd.set_clipboard = lambda text: self.started.append(len(text))
        self.assertEqual(self.post("/api/send/text", big)[0], 200)
        self.assertEqual(self.started, [20000])
        self.assertEqual(self.post("/api/media", {"action": "play", **big})[0], 400)


BUS = {
    "list": [{"name": "org.mpris.MediaPlayer2.tapedeck.instance_1"}, {"name": "org.mpris.MediaPlayer2.playerctld"},
             {"name": "org.freedesktop.Notifications"}],
    "props": {"type": "a{sv}", "data": [{
        "PlaybackStatus": {"type": "s", "data": "Playing"}, "Position": {"type": "x", "data": 63000000},
        "CanGoNext": {"type": "b", "data": True}, "CanGoPrevious": {"type": "b", "data": False},
        "CanSeek": {"type": "b", "data": True},
        "Metadata": {"type": "a{sv}", "data": {
            "mpris:trackid": {"type": "o", "data": "/t/1"}, "xesam:title": {"type": "s", "data": "Night Drive"},
            "xesam:artist": {"type": "as", "data": ["A", "B"]}, "xesam:album": {"type": "s", "data": "Roads"},
            "mpris:length": {"type": "x", "data": 241000000}, "mpris:artUrl": {"type": "s", "data": ""}}}}]},
    "identity": {"type": "s", "data": "Tape Deck"},
}


class Media(HomeCase):
    def setUp(self):
        super().setUp()
        self.calls = []
        self.art = os.path.join(base.TMP, "art.png")
        self.bus = json.loads(json.dumps(BUS))

        def bus(*args, timeout=3):
            self.calls.append(args)
            if args[0] == "list":
                return self.bus["list"]
            if args[0] == "get-property":
                return self.bus["identity"]
            return self.bus["props"] if "GetAll" in args else {}
        couchd._bus = bus
        couchd._media.update(at=0.0, players=[])

    def meta(self):
        return self.bus["props"]["data"][0]["Metadata"]["data"]

    def test_reads_what_is_playing(self):
        got = self.get("/api/now")[1]["media"]
        self.assertEqual(len(got), 1)
        p = got[0]
        self.assertEqual((p["app"], p["status"], p["title"], p["artist"], p["length"], p["position"]),
                         ("Tape Deck", "playing", "Night Drive", "A, B", 241.0, 63.0))
        self.assertEqual((p["canNext"], p["canPrevious"], p["canSeek"]), (True, False, True))

    def test_a_player_that_hangs_does_not_hold_up_the_phone(self):
        self.bus["list"].append({"name": "org.mpris.MediaPlayer2.frozen"})
        answer, asked = couchd._bus, []

        def bus(*args, timeout=3):
            if "org.mpris.MediaPlayer2.frozen" in args:
                asked.append(timeout)
                return None
            return answer(*args, timeout=timeout)
        couchd._bus = bus
        couchd._media["stuck"] = {}
        for _ in range(3):
            couchd._media["at"] = 0.0
            self.assertEqual([p["app"] for p in self.get("/api/now")[1]["media"]], ["Tape Deck"])
        self.assertEqual(asked, [1])  # one short wait, then it's left alone for a while
        couchd._media["stuck"] = {n: 0 for n in couchd._media["stuck"]}
        couchd._media["at"] = 0.0
        self.get("/api/now")
        self.assertEqual(asked, [1, 1])

    def test_buttons_and_seeking(self):
        self.assertEqual(self.post("/api/media", {"action": "playpause"})[0], 200)
        self.assertEqual(self.calls[-1][-1], "PlayPause")
        self.assertEqual(self.post("/api/media", {"action": "seek", "to": 9999})[0], 200)
        self.assertEqual(self.calls[-1][-4:], ("SetPosition", "ox", "/t/1", "241000000"))  # held to the track's length
        del self.meta()["mpris:trackid"]
        self.assertEqual(self.post("/api/media", {"action": "seek", "to": 3})[0], 200)
        self.assertEqual(self.calls[-1][-4:], ("Seek", "x", "--", "-60000000"))
        for bad in ({"action": "Raise"}, {"action": "seek", "to": "3"}, {"action": "seek"}, {"action": "play", "id": "x"}):
            self.assertEqual(self.post("/api/media", bad)[0], 400, bad)

    def test_art_is_only_ever_a_picture_a_player_named(self):
        def art_of(url):
            self.meta()["mpris:artUrl"] = {"type": "s", "data": url}
            couchd._media["at"] = 0.0
            return self.get("/api/now")[1]["media"][0]["art"]
        with open(self.art, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"0" * 50)
        key = art_of("file://" + self.art)
        self.assertEqual(self.get("/api/media/art/" + key)[0], 200)
        self.assertEqual(self.get("/api/media/art/" + "0" * 20)[0], 404)
        secret = os.path.join(couchd.STATE_DIR, "config.json")
        self.assertEqual(self.get("/api/media/art/" + art_of("file://" + secret))[0], 404)  # not a picture
        self.assertEqual(art_of("http://example.com/x.png"), "")
        self.assertEqual(art_of("javascript:alert(1)"), "")


class Sound(HomeCase):
    def setUp(self):
        super().setUp()
        level = {"front-left": {"value_percent": "42%"}, "front-right": {"value_percent": "40%"}}
        self.answers = {
            ("info",): {"default_sink_name": "alsa.desk", "default_source_name": "alsa.mic"},
            ("list", "sinks"): [{"name": "alsa.desk", "description": "Desk", "mute": False, "volume": level},
                                {"name": "bluez.hp", "description": "Headphones", "mute": True, "volume": level}],
            ("list", "sink-inputs"): [{"index": 7, "mute": False, "volume": level, "properties": {
                "application.name": "Firefox", "media.name": "A video"}}],
            ("list", "sources"): [{"name": "alsa.mic", "description": "Mic", "mute": True}]}
        couchd._pactl = lambda *args: self.answers.get(args)

    def test_view(self):
        s = self.get("/api/sound")[1]
        self.assertEqual((s["volume"], s["muted"], s["output"], len(s["outputs"])), (42, False, "Desk", 2))
        self.assertEqual(s["apps"], [{"id": 7, "name": "Firefox", "what": "A video", "volume": 42, "muted": False}])
        self.assertEqual(s["mic"], {"name": "Mic", "muted": True})
        self.answers.clear()
        self.assertFalse(self.get("/api/sound")[1]["available"])

    def test_changes(self):
        for path, body, want in (
                ("volume", {"value": 250}, ["set-sink-volume", "@DEFAULT_SINK@", "100%"]),
                ("volume", {"muted": True}, ["set-sink-mute", "@DEFAULT_SINK@", "1"]),
                ("output", {"id": "bluez.hp"}, ["set-default-sink", "bluez.hp"]),
                ("app", {"id": 7, "value": 30}, ["set-sink-input-volume", "7", "30%"]),
                ("mic", {"muted": False}, ["set-source-mute", "@DEFAULT_SOURCE@", "0"])):
            self.assertEqual(self.post("/api/sound/" + path, body)[0], 200, path)
            self.assertEqual(self.ran[-1], ["pactl", *want])
        count = len(self.ran)
        for path, body in (("volume", {"value": "50"}), ("volume", {}), ("volume", {"value": True}),
                           ("output", {"id": "--help"}), ("output", {"id": 3}), ("app", {"id": "7", "value": 1}),
                           ("app", {"id": True, "value": 1}), ("mic", {"muted": "yes"})):
            self.assertEqual(self.post("/api/sound/" + path, body)[0], 400, (path, body))
        self.assertEqual(len(self.ran), count)


class PcApps(HomeCase):
    def test_lists_real_apps_and_opens_only_those(self):
        root = os.path.join(base.TMP, "data", "applications")
        os.makedirs(root, exist_ok=True)
        entries = {"paint": "Name=Paint\nExec=paint --new %U\nIcon=none", "gone": "Name=Gone\nExec=x\nNoDisplay=true",
                   "cut": "Name=Cut\nExec=cut \"a b\" 100%% %f\n[Desktop Action new]\nName=Other\nExec=rm",
                   "need": "Name=Need\nExec=need\nTryExec=not-installed-here"}
        for name, text in entries.items():
            with open(os.path.join(root, name + ".desktop"), "w") as f:
                f.write(f"[Desktop Entry]\nType=Application\n{text}\n")
        couchd._data_dirs = lambda: [os.path.join(base.TMP, "data")]
        apps = self.get("/api/pcapps?fresh=1")[1]["apps"]
        self.assertEqual([a["name"] for a in apps], ["Cut", "Paint"])
        self.assertNotIn("argv", apps[0])
        self.assertEqual(self.post("/api/pcapps/open", {"id": apps[1]["id"]})[0], 200)
        self.assertEqual(self.post("/api/pcapps/open", {"id": apps[0]["id"]})[0], 200)
        self.assertEqual(self.started, [["paint", "--new"], ["cut", "a b", "100%"]])
        for bad in ("paint", "", None, ["x"], "../../etc"):
            self.assertEqual(self.post("/api/pcapps/open", {"id": bad})[0], 400)
        couchd._desk_apps["at"] = 0.0


class Sending(HomeCase):
    def setUp(self):
        super().setUp()
        self.folder = os.path.join(base.TMP, "downloads", self._testMethodName)
        couchd.downloads_dir = lambda: self.folder

    def upload(self, name, data, headers=None, length=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.putrequest("POST", "/api/send/file?name=" + name)
            for k, v in {"X-Couch": "1", "Cookie": self.cookie, **(headers or {})}.items():
                c.putheader(k, v)
            c.putheader("Content-Length", str(len(data) if length is None else length))
            c.endheaders()
            c.send(data)
            if length is not None and length > len(data):
                return None
            return c.getresponse().status
        finally:
            c.close()

    def names(self):
        return sorted(os.listdir(self.folder)) if os.path.isdir(self.folder) else []

    def test_files_land_whole_and_never_replace_one(self):
        data = os.urandom(3 << 20)
        self.assertEqual(self.upload("a%20photo.jpg", data), 200)
        self.assertEqual(self.upload("a%20photo.jpg", b"second"), 200)
        self.assertEqual(self.names(), ["a photo 2.jpg", "a photo.jpg"])
        with open(os.path.join(self.folder, "a photo.jpg"), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).digest(), hashlib.sha256(data).digest())

    def test_names_cannot_leave_the_folder(self):
        for name in ("..%2F..%2F.bashrc", "%2Fetc%2Fpasswd", "..", "", "a%00b%0Ac", "x%5C..%5Cy.txt"):
            self.assertEqual(self.upload(name, b"x"), 200, name)
        self.assertEqual(self.names(), ["abc", "bashrc", "file", "file 2", "passwd", "y.txt"])
        self.assertEqual(couchd.clean_filename("x" * 300 + ".jpeg")[-5:], ".jpeg")
        self.assertEqual(len(couchd.clean_filename("x" * 300 + ".jpeg")), 120)

    def test_a_dropped_or_refused_upload_leaves_nothing(self):
        self.assertIsNone(self.upload("half.bin", b"x" * 1000, length=5000))
        self.assertTrue(wait_for(lambda: os.path.isdir(self.folder) and not self.names()))
        self.assertEqual(self.upload("big.bin", b"", {"X-Couch": "0"}), 403)
        self.assertEqual(self.upload("big.bin", b"", {"Cookie": ""}), 401)
        couchd.FILE_MAX = 10
        self.assertEqual(self.upload("big.bin", b"x" * 11), 400)
        self.assertEqual(self.names(), [])

    def test_links_and_text(self):
        self.assertEqual(self.post("/api/send/link", {"url": "https://example.com/a?b=c"})[0], 200)
        self.assertEqual(self.started, [["xdg-open", "https://example.com/a?b=c"]])
        for bad in ("file:///etc/passwd", "--help", "javascript:1", "https://a b", None, "steam://run/1"):
            self.assertEqual(self.post("/api/send/link", {"url": bad})[0], 400, bad)
        self.assertEqual(len(self.started), 1)
        self.assertEqual(self.post("/api/send/text", {"text": ""})[0], 400)


class Power(HomeCase):
    def test_only_the_four_and_no_way_to_unlock(self):
        self.kept_timer = threading.Timer
        fired = []
        couchd.threading = type("T", (), {**{k: getattr(threading, k) for k in dir(threading) if k[0] != "_"},
                                          "Timer": lambda delay, fn: type("X", (), {"start": lambda s: fired.append(fn)})()})
        try:
            for action in ("sleep", "restart", "off"):
                self.assertEqual(self.post("/api/power", {"action": action})[0], 200)
                fired.pop()()
            self.assertEqual([c[1] for c in self.ran if c[0] == "systemctl"], ["suspend", "reboot", "poweroff"])
            for bad in ("unlock", "", None, "hibernate"):
                self.assertEqual(self.post("/api/power", {"action": bad})[0], 400, bad)
        finally:
            couchd.threading = threading
        with open(couchd.__file__) as f:
            text = f.read()
        self.assertNotRegex(text, r"unlock-session|--unlock|loginctl\W+unlock")


class RunningGame(HomeCase):
    GAME = {"id": "steam:10", "name": "Game A", "source": "Steam", "art": "", "launch": []}

    def test_launcher_command_lines(self):
        read = couchd._game_from_cmdline
        self.assertEqual(read(b"/x/reaper\0SteamLaunch\0AppId=570\0--\0game\0")[0], "steam:570")
        self.assertIn(f"steam:{(9 << 32) | 0x02000000}", read(b"/x/reaper\0SteamLaunch\0AppId=9\0--\0g\0"))
        self.assertEqual(read(b"lutris-wrapper: My Game\0"), ["name:My Game"])
        for other in (b"", b"steam\0-silent\0", b"vim\0AppId=570\0", b"omakade\0--play\0"):
            self.assertEqual(read(other), [])

    def test_finds_and_closes_only_that_tree(self):
        # A stand-in for Steam's reaper, with the "game" as its child, and a bystander.
        child = "import subprocess,sys,time; p=subprocess.Popen(['sleep','30']); print(p.pid,flush=True); p.wait()"
        fake = subprocess.Popen([sys.executable, "-c", child, "SteamLaunch", "AppId=10", "--"],
                                stdout=subprocess.PIPE, text=True)
        other = subprocess.Popen(["sleep", "30"])
        try:
            game_pid = int(fake.stdout.readline())
            couchd.all_games = lambda fresh=False: [self.GAME]
            couchd._running["at"] = 0.0
            got = self.get("/api/now")[1]["game"]
            self.assertEqual((got["id"], got["name"]), ("steam:10", "Game A"))
            self.assertLess(abs(got["since"] - time.time()), 30)
            self.assertEqual(self.post("/api/game/close")[0], 200)
            self.assertEqual(fake.wait(timeout=5), 0)
            self.assertFalse(os.path.exists(f"/proc/{game_pid}"))
            self.assertIsNone(other.poll())
            couchd._running["at"] = 0.0
            self.assertEqual(self.post("/api/game/close")[0], 400)
        finally:
            for p in (fake, other):
                p.kill()
                p.wait()
            fake.stdout.close()


class Scenes(HomeCase):
    def setUp(self):
        super().setUp()
        for f in (couchd.SCENES, couchd.TIMERS.FILE):
            if os.path.exists(f):
                os.remove(f)
        couchd.TIMERS.items = []
        self.did = []
        couchd.do_step = lambda cfg, s, say: (say(s["do"]), self.did.append(s))

    def save(self, *steps, **more):
        return self.post("/api/scenes/save", {"name": "Film", "icon": "film", "color": "red",
                                              "steps": list(steps), **more})

    def test_make_change_run_delete(self):
        status, got = self.save({"do": "tv_volume", "value": 20}, {"do": "lights", "on": False})
        self.assertEqual(status, 200)
        sid = got["id"]
        self.assertEqual(self.save({"do": "wait", "seconds": 1}, id=sid, name="Movie")[1]["id"], sid)
        scenes = self.get("/api/scenes")[1]["scenes"]
        self.assertEqual([(s["name"], s["steps"]) for s in scenes], [("Movie", [{"do": "wait", "seconds": 1}])])
        self.assertEqual(self.post("/api/scenes/run", {"scene": sid})[0], 200)
        self.assertTrue(wait_for(lambda: self.did))
        self.assertEqual(self.post("/api/scenes/delete", {"id": sid})[0], 200)
        self.assertEqual(self.post("/api/scenes/run", {"scene": sid})[0], 400)

    def test_steps_can_only_be_what_the_app_offers(self):
        for bad in ({"do": "shell", "cmd": "rm"}, {"do": "tv_volume", "value": 101}, {"do": "tv_volume", "value": True},
                    {"do": "power", "action": "off"}, {"do": "power", "action": "unlock"},
                    {"do": "pc_link", "url": "file:///x"}, {"do": "wait", "seconds": 0}, {"do": "lights"}, {}, "x", None,
                    {"do": ["lights"]}, {"do": "media", "action": "stop"}, {"do": "peak_heat"}):
            self.assertEqual(self.save(bad)[0], 400, bad)
        self.assertEqual(self.save()[0], 400)
        self.assertEqual(self.save(*[{"do": "desk"}] * 17)[0], 400)
        self.assertEqual(self.save({"do": "desk"}, name="")[0], 400)
        self.assertEqual(self.save({"do": "desk"}, name="a\nb")[0], 400)
        # Extra fields are dropped, not stored.
        self.save({"do": "desk", "extra": "x"}, icon="<script>", color="url(x)")
        scene = self.get("/api/scenes")[1]["scenes"][0]
        self.assertEqual((scene["steps"], scene["icon"], scene["color"]), ([{"do": "desk"}], "star", "accent"))

    def test_no_step_heats_the_peak(self):
        self.assertFalse([k for k in couchd.STEP_CHECKS if re.search(r"heat|peak|start", k)])

    def test_one_failure_does_not_stop_the_rest(self):
        def step(cfg, s, say):
            self.did.append(s["do"])
            if s["do"] == "tv_volume":
                raise RuntimeError("the TV is off")
        couchd.do_step = step
        sid = self.save({"do": "tv_volume", "value": 1}, {"do": "lights", "on": True})[1]["id"]
        self.post("/api/scenes/run", {"scene": sid})
        self.assertTrue(wait_for(lambda: len(self.did) == 2 and not couchd.JOB.snapshot()["running"]))
        self.assertEqual(couchd.JOB.snapshot()["error"], "the TV is off")

    def test_stop(self):
        couchd.do_step = self.kept["do_step"]
        sid = self.save({"do": "wait", "seconds": 60}, {"do": "lights", "on": True})[1]["id"]
        self.post("/api/scenes/run", {"scene": sid})
        self.assertTrue(wait_for(lambda: couchd.JOB.snapshot().get("stoppable")))
        self.assertEqual(self.post("/api/scenes/run", {"scene": sid})[0], 400)  # one at a time
        self.post("/api/scenes/stop")
        self.assertTrue(wait_for(lambda: not couchd.JOB.snapshot()["running"]))
        self.assertEqual((couchd.JOB.snapshot()["error"], self.ran), ("stopped", []))

    def test_timers(self):
        sid = self.save({"do": "desk"})[1]["id"]
        for bad in (0, 721, "5", True, 1.5, None):
            self.assertEqual(self.post("/api/timers/add", {"scene": sid, "minutes": bad})[0], 400, bad)
        self.assertEqual(self.post("/api/timers/add", {"goodnight": {"living": False}, "minutes": 5})[0], 400)
        tid = self.post("/api/timers/add", {"scene": sid, "minutes": 30})[1]["id"]
        again = self.post("/api/timers/add", {"scene": sid, "minutes": 60})[1]["id"]  # moves it, no second one
        timers = self.get("/api/scenes")[1]["timers"]
        self.assertEqual([t["id"] for t in timers], [again])
        self.assertAlmostEqual(timers[0]["at"], time.time() + 3600, delta=5)
        self.assertEqual(self.post("/api/timers/cancel", {"id": tid})[0], 400)
        # A restart keeps it.
        other = couchd.Timers()
        other.load()
        self.assertEqual([t["id"] for t in other.view()], [again])
        other.drop(lambda t: True)
        # Due: it runs once and is gone.
        with couchd.TIMERS.lock:
            couchd.TIMERS.items[0]["at"] = time.time() - 1
        self.assertTrue(wait_for(lambda: self.did and not couchd.TIMERS.view()))
        time.sleep(0.1)
        self.assertEqual(len(self.did), 1)

    def test_a_timer_the_pc_slept_through_does_not_run_in_the_morning(self):
        sid = self.save({"do": "desk"})[1]["id"]
        couchd.TIMERS.add("Film", 1, {"scene": sid})
        with couchd.TIMERS.lock:
            couchd.TIMERS.items[0]["at"] = time.time() - 3600
        self.assertTrue(wait_for(lambda: not couchd.TIMERS.view()))
        self.assertEqual(self.did, [])


class Phones(HomeCase):
    def test_a_code_signs_in_one_phone_once(self):
        got = self.post("/api/pair")[1]
        self.assertEqual({len(r) for r in got["rows"]}, {len(got["rows"])})
        self.assertNotIn("pair=", got["url"])
        code = couchd.new_pair_code()
        with open(os.path.join(couchd.STATE_DIR, "config.json")) as f:
            self.assertNotIn(code, f.read())  # only its hash is kept
        status, _, cookie = self.request("POST", "/api/login", {"code": code})
        self.assertEqual(status, 200)
        self.assertTrue(self.request("GET", "/api/me", cookie=cookie.split(";")[0])[1]["authed"])
        self.assertEqual(self.request("POST", "/api/login", {"code": code})[0], 403)

    def test_codes_run_out_and_guessing_is_limited(self):
        code = couchd.new_pair_code()
        with couchd._cfg_lock:
            cfg = couchd.load_config()
            cfg["pair"] = {h: 1 for h in cfg["pair"]}
            couchd.save_config(cfg)
        self.assertEqual(self.request("POST", "/api/login", {"code": code})[0], 403)
        # A code beside the right PIN is still judged as a code.
        self.assertEqual(self.request("POST", "/api/login", {"code": "x", "pin": self.pin})[0], 403)
        for bad in (None, 5, ["x"], ""):
            self.request("POST", "/api/login", {"code": bad})
        self.assertEqual(self.request("POST", "/api/login", {"code": couchd.new_pair_code()})[0], 429)

    def test_list_and_sign_out_another(self):
        other = self.login()
        listed = self.get("/api/devices")[1]["devices"]
        self.assertTrue(listed[0]["me"])
        self.assertTrue(all(len(d["id"]) == 12 for d in listed))
        wanted = hashlib.sha256(other.split("=")[1].encode()).hexdigest()[:12]
        self.assertEqual(self.post("/api/devices/revoke", {"id": wanted})[0], 200)
        self.assertFalse(self.request("GET", "/api/me", cookie=other)[1]["authed"])
        self.assertTrue(self.request("GET", "/api/me", cookie=self.cookie)[1]["authed"])
        for bad in ("", wanted, None, 5):
            self.assertEqual(self.post("/api/devices/revoke", {"id": bad})[0], 400, bad)

    def test_qr_shape(self):
        for n in (1, 17, 32, 53, 78, 106):
            m = couchd.qr_matrix("x" * n)
            size = len(m)
            self.assertEqual((size - 17) % 4, 0)
            for x, y in ((0, 0), (size - 7, 0), (0, size - 7)):  # the three corner marks
                self.assertTrue(all(m[y][x + i] and m[y + 6][x + i] and m[y + i][x] for i in range(7)))
                self.assertFalse(m[y + 1][x + 1])
        with self.assertRaises(ValueError):
            couchd.qr_matrix("x" * 500)


class OtherTvs(HomeCase):
    def tearDown(self):
        self.settle(tv_driver="auto", tv_host="")
        super().tearDown()

    def settle(self, **changes):
        with couchd._cfg_lock:
            cfg = couchd.load_config()
            cfg.update(changes)
            couchd.save_config(cfg)
        couchd.forget_main_tv()

    def test_settings_are_checked(self):
        for bad in ({"tv_driver": "roku"}, {"tv_driver": "vcr"}, {"tv_driver": "roku", "tv_host": "8.8.8.8"},
                    {"tv_driver": "roku", "tv_host": "evil.example"}, {"living_name": ""}, {"living_name": "x" * 25},
                    {"living_name": "a\nb"}, {"living_name": 5}, {"pin": "1234"}, {}):
            self.assertEqual(self.post("/api/settings", bad)[0], 400, bad)
        status, got = self.post("/api/settings", {"tv_driver": "roku", "tv_host": "192.168.1.9", "living_name": "Den"})
        self.assertEqual((status, got["caps"]["setup"]["using"], got["caps"]["names"]["living"]), (200, "roku", "Den"))
        self.post("/api/settings", {"living_name": "Living room"})

    def test_a_roku_as_the_main_tv(self):
        fake = base.FakeRoku()
        fake.mode, fake.app = "enabled", "12"
        self.addCleanup(fake.close)
        couchd.ROKU_PORT = fake.port
        real = couchd.roku_call

        def call(host, method, path, timeout=2.5):
            if path == "/query/apps":
                return 200, ('<apps><app id="12" type="appl">Netflix &amp; co</app>'
                             '<app id="tvinput.hdmi1" type="tvin">PS5</app></apps>')
            return real(host, method, path, timeout)
        couchd.roku_call = call
        self.settle(tv_driver="roku", tv_host="127.0.0.1")
        tv = self.get("/api/state")[1]["tv"]
        self.assertEqual((tv["online"], tv["power"], tv["inputs"][0]["label"]), (True, "Active", "PS5"))
        self.assertEqual(self.get("/api/apps")[1]["apps"], [{"name": "Netflix & co", "pkg": "12"}])
        for path, body, want in (("/api/tv", {"action": "up"}, "/keypress/VolumeUp"),
                                 ("/api/tv/key", {"key": "ok"}, "/keypress/Select"),
                                 ("/api/tv/app", {"name": "Netflix & co"}, "/launch/12"),
                                 ("/api/tv/input", {"id": "tvinput.hdmi1", "manual": True}, "/launch/tvinput.hdmi1"),
                                 ("/api/tv/link", {"url": "https://youtu.be/dQw4w9WgXcQ"},
                                  "/launch/837?contentID=dQw4w9WgXcQ&mediaType=video"),
                                 ("/api/tv", {"action": "off"}, "/keypress/PowerOff")):
            self.assertEqual(self.post(path, body)[0], 200, path)
            self.assertEqual(fake.keys[-1], want)
        self.assertEqual(self.post("/api/tv/type", {"text": "a &"})[0], 200)
        self.assertEqual(fake.keys[-3:], ["/keypress/Lit_a", "/keypress/Lit_%20", "/keypress/Lit_%26"])
        count = len(fake.keys)
        self.assertEqual(self.post("/api/tv/app", {"name": "../x"})[0], 400)
        self.assertEqual(self.post("/api/tv/link", {"url": "https://example.com"})[0], 400)
        self.assertEqual(self.post("/api/tv/picture", {"mode": "game"})[0], 400)
        self.assertEqual(len(fake.keys), count)

    def test_an_android_tv_as_the_main_tv(self):
        sent = []
        status = ("mWakefulness=Awake\n==\nvolume is 7 in range [0..15]\n==\n"
                  "topResumedActivity=ActivityRecord{1 u0 com.netflix.ninja/.MainActivity t9}\n==\n"
                  "package=com.netflix.ninja\nstate=PlaybackState {state=PLAYING(3), position=1}\n"
                  "metadata: size=5, description=One, Two, Someone, null\n")

        def adb(host, name, *args, timeout=10):
            sent.append(args)
            return status if args[0] == couchd.ANDROID_STATUS else ""
        couchd.adb_shell = adb
        self.settle(tv_driver="android", tv_host="192.168.1.8")
        tv = self.get("/api/state")[1]["tv"]
        self.assertEqual((tv["power"], tv["volume"], tv["volumeMax"], tv["streamer"]["app"]),
                         ("Active", 7, 15, "com.netflix.ninja"))
        self.assertEqual((tv["streamer"]["nowPlaying"]["title"], tv["streamer"]["nowPlaying"]["artist"],
                          tv["streamer"]["nowPlaying"]["state"]), ("One, Two", "Someone", "playing"))
        self.assertEqual(self.post("/api/tv/key", {"key": "left"})[0], 200)
        self.assertEqual(sent[-1][-1], "KEYCODE_DPAD_LEFT")
        self.assertEqual(couchd.parse_android_status("")["power"], "Off")  # never throws on a strange answer

    def test_no_tv(self):
        self.settle(tv_driver="none")
        caps = self.get("/api/caps")[1]
        self.assertEqual((caps["tv"], caps["features"], caps["night"]["living"]), (False, [], False))
        self.assertEqual(self.get("/api/state")[0], 200)


class Looks(HomeCase):
    def test_words_can_be_read_in_every_look(self):
        for look in ("pc", *couchd.LOOKS):
            css = couchd.theme_css(look)
            c = dict(re.findall(r"--([a-z0-9-]+): (#[0-9A-Fa-f]{6});", css))
            mix = lambda k: "#" + "".join(f"{round(b + (f - b) * k):02x}" for b, f in  # noqa: E731
                                          zip(couchd._rgb(c["darker-background"]), couchd._rgb(c["foreground"])))
            for ink in ("foreground", "ink-2", "accent-ink", "red-ink"):
                for ground in (c["darker-background"], mix(0.06), mix(0.11)):
                    self.assertGreaterEqual(couchd.contrast(c[ink], ground), 4.5, (look, ink, ground))
            self.assertGreaterEqual(couchd.contrast(c["on-accent"], c["accent"]), 4.5, look)
        self.assertEqual(self.request("GET", "/theme.css?look=../../x")[0], 200)

    def test_the_page_only_asks_for_files_that_exist(self):
        with open(os.path.join(WEB, "index.html")) as f:
            page = f.read()
        with open(os.path.join(WEB, "icons.svg")) as f:
            icons = set(re.findall(r'<symbol id="([\w-]+)"', f.read()))
        for path in re.findall(r'(?:src|href)="(/[\w./-]+)', page):
            if path not in ("/theme.css",):
                self.assertEqual(self.request("GET", path)[0], 200, path)
        scripts = ""
        for p in glob.glob(os.path.join(WEB, "*.js")):
            with open(p) as f:
                scripts += f.read()
        named = set(re.findall(r"icons\.svg#([\w-]+)", page)) | set(re.findall(r'\bicon\("([\w-]+)"\)', scripts)) \
            | set(re.findall(r'\bic: "([\w-]+)"', scripts))
        self.assertEqual(named - icons, set())
        self.assertNotRegex(page, r"<script>|\sstyle=|\son\w+=")  # the page's own security rules forbid these
        ids = set(re.findall(r'\bid="([\w-]+)"', page))
        used = set(re.findall(r'\$\("#([\w-]+)"\)', scripts))
        made = set(re.findall(r'\bid(?:: | = )"([\w-]+)"', scripts))
        self.assertEqual(used - ids - made, set())


if __name__ == "__main__":
    unittest.main(verbosity=1)
