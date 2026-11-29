#!/usr/bin/env python3
"""couch-update tests. Run: python3 -I tests/test_update.py

Each test makes a throwaway "GitHub" (a bare repo), a clone standing in for the PC's
checkout, a fake `systemctl` that only logs, and a fake couchd that answers /api/me.
Nothing touches the real checkout, systemd or couchd.
"""

import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
UPDATER = os.path.join(HERE, "couch-update")
TMP = tempfile.mkdtemp(prefix="couch-update-test-")

SYSTEMCTL = """#!/bin/sh
echo "$*" >> "$FAKE_SYSTEMD/calls.log"
case "$2" in
  is-active)
    if [ "$3" = graphical-session.target ] || [ -e "$FAKE_SYSTEMD/active" ]; then echo active; exit 0; fi
    if [ -e "$FAKE_SYSTEMD/failed" ]; then echo failed
    elif [ -e "$FAKE_SYSTEMD/activating" ]; then echo activating
    else echo inactive; fi
    exit 3 ;;
  is-enabled) exit 1 ;;
esac
exit 0
"""
GOOD_TESTS = "import os\nopen(os.environ['TESTS_RAN'], 'a').write('x')\n"
BAD_TESTS = GOOD_TESTS + "raise SystemExit('a test failed')\n"


class FakeCouchd(http.server.BaseHTTPRequestHandler):
    """Answers like couchd, unless the checked-out couchd.py says BROKEN."""
    live = ""
    busy = False

    def do_GET(self):
        with open(os.path.join(FakeCouchd.live, "couchd.py")) as f:
            broken = "BROKEN" in f.read()
        body = json.dumps({"ok": True, "authed": False, "busy": FakeCouchd.busy}).encode()
        self.send_response(500 if broken else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Update(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeCouchd)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        d = lambda *p: os.path.join(self.dir, *p)
        os.makedirs(d("bin"))
        os.makedirs(d("systemd"))
        os.makedirs(d("home"))
        with open(d("bin", "systemctl"), "w") as f:
            f.write(SYSTEMCTL)
        os.chmod(d("bin", "systemctl"), 0o755)
        self.env = {
            "PATH": d("bin") + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": d("home"), "XDG_STATE_HOME": d("state"), "XDG_CONFIG_HOME": d("config"),
            "FAKE_SYSTEMD": d("systemd"), "TESTS_RAN": d("tests-ran"),
            "COUCH_PORT": str(self.httpd.server_address[1]), "COUCH_UPDATE_WAIT": "3",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
        }
        self.origin, self.dev, self.live = d("origin.git"), d("dev"), d("live")
        self.git(self.dir, "init", "--quiet", "--bare", "-b", "main", self.origin)
        self.git(self.dir, "clone", "--quiet", self.origin, self.dev)
        os.makedirs(os.path.join(self.dev, "tests"))
        shutil.copy(UPDATER, os.path.join(self.dev, "couch-update"))
        self.commit({"couchd.py": "print('v1')\n", "tests/test_couchd.py": GOOD_TESTS}, "v1")
        self.git(self.dir, "clone", "--quiet", self.origin, self.live)
        FakeCouchd.live, FakeCouchd.busy = self.live, False
        self.couchd_running(True)

    def git(self, where, *args):
        return subprocess.run(["git", "-C", where, *args], env=self.env, check=True,
                               capture_output=True, text=True).stdout.strip()

    def commit(self, files, message, repo=None, push=True):
        repo = repo or self.dev
        for name, text in files.items():
            with open(os.path.join(repo, name), "w") as f:
                f.write(text)
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "--quiet", "-m", message)
        if push:
            self.git(repo, "push", "--quiet", "origin", "HEAD:main")
        return self.git(repo, "rev-parse", "HEAD")

    def couchd_running(self, on):
        flag = os.path.join(self.dir, "systemd", "active")
        if on:
            open(flag, "w").close()
        elif os.path.exists(flag):
            os.remove(flag)

    def run_update(self, *args):
        r = subprocess.run([sys.executable, "-I", os.path.join(self.live, "couch-update"), *args],
                           env=self.env, capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr

    def head(self):
        return self.git(self.live, "rev-parse", "HEAD")

    def calls(self):
        try:
            with open(os.path.join(self.dir, "systemd", "calls.log")) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def restarts(self):
        return [c for c in self.calls() if c.split()[1:2] in (["restart"], ["start"])]

    def state(self):
        with open(os.path.join(self.dir, "state", "couch-command", "update.json")) as f:
            return json.load(f)

    def test_up_to_date_does_nothing(self):
        before = self.head()
        code, out = self.run_update("check")
        self.assertEqual(code, 0, out)
        self.assertIn("up to date", out)
        self.assertEqual(self.head(), before)
        self.assertEqual(self.restarts(), [])

    def test_new_commit_is_tested_pulled_and_restarted(self):
        new = self.commit({"couchd.py": "print('v2')\n"}, "v2: bigger buttons")
        code, out = self.run_update("check")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), new)
        self.assertEqual(self.restarts(), ["--user restart couch-command"])
        self.assertTrue(os.path.exists(self.env["TESTS_RAN"]))
        self.assertEqual(self.state()["last_update"]["to"], new)
        self.assertEqual(self.state()["last_update"]["subject"], "v2: bigger buttons")

    def test_failing_tests_hold_the_commit_back(self):
        before = self.head()
        bad = self.commit({"tests/test_couchd.py": BAD_TESTS}, "breaks a test")
        code, out = self.run_update("check")
        self.assertEqual(code, 1, out)
        self.assertIn("a test failed", out)
        self.assertEqual(self.head(), before)
        self.assertEqual(self.restarts(), [])
        self.assertEqual(self.state()["held"]["commit"], bad)
        # Not tested again every 2 minutes...
        with open(self.env["TESTS_RAN"]) as f:
            ran = f.read()
        code, out = self.run_update("check")
        self.assertEqual(code, 0, out)
        self.assertIn("held back", out)
        with open(self.env["TESTS_RAN"]) as f:
            self.assertEqual(f.read(), ran)
        # ...but the next push goes through.
        fixed = self.commit({"tests/test_couchd.py": GOOD_TESTS}, "fix the test")
        code, out = self.run_update("check")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), fixed)
        self.assertNotIn("held", self.state())

    def test_retry_tries_a_held_commit_again(self):
        bad = self.commit({"tests/test_couchd.py": BAD_TESTS}, "breaks a test")
        self.run_update("check")
        self.assertEqual(self.state()["held"]["commit"], bad)
        code, out = self.run_update("check", "--retry")
        self.assertEqual(code, 1, out)
        self.assertIn("a test failed", out)

    def test_couchd_not_coming_back_rolls_back(self):
        before = self.head()
        bad = self.commit({"couchd.py": "BROKEN\n"}, "crashes on start")
        code, out = self.run_update("check")
        self.assertEqual(code, 1, out)
        self.assertEqual(self.head(), before)
        self.assertEqual(self.restarts(), ["--user restart couch-command"] * 2)
        self.assertEqual(self.state()["held"]["commit"], bad)
        self.assertIn("went back to", self.state()["held"]["why"])
        self.assertEqual(self.git(self.live, "status", "--porcelain"), "")

    def test_waits_while_a_scene_runs(self):
        before = self.head()
        new = self.commit({"couchd.py": "print('v2')\n"}, "v2")
        FakeCouchd.busy = True
        code, out = self.run_update("check")
        self.assertEqual(code, 0, out)
        self.assertIn("scene is running", out)
        self.assertEqual(self.head(), before)
        self.assertEqual(self.restarts(), [])
        FakeCouchd.busy = False
        code, out = self.run_update("check")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), new)

    def test_stopped_couchd_stays_stopped(self):
        self.couchd_running(False)
        new = self.commit({"couchd.py": "print('v2')\n"}, "v2")
        code, out = self.run_update("check")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), new)
        self.assertEqual(self.restarts(), [])
        self.assertIn("isn't running", out)

    def test_failed_couchd_is_started_on_the_new_code(self):
        self.couchd_running(False)
        open(os.path.join(self.dir, "systemd", "failed"), "w").close()
        new = self.commit({"couchd.py": "print('fixed')\n"}, "fix the crash")
        code, out = self.run_update("check")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), new)
        self.assertIn("--user reset-failed couch-command", self.calls())
        self.assertEqual(self.restarts(), ["--user restart couch-command"])

    def test_crash_looping_couchd_is_restarted_on_the_new_code(self):
        self.couchd_running(False)
        open(os.path.join(self.dir, "systemd", "activating"), "w").close()
        new = self.commit({"couchd.py": "print('fixed')\n"}, "fix the crash")
        code, out = self.run_update("check")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), new)
        self.assertEqual(self.restarts(), ["--user restart couch-command"])

    def test_uncommitted_changes_are_left_alone(self):
        before = self.head()
        with open(os.path.join(self.live, "couchd.py"), "a") as f:
            f.write("# trying something at the desk\n")
        self.commit({"couchd.py": "print('v2')\n"}, "v2")
        code, out = self.run_update("check")
        self.assertEqual(code, 1, out)
        self.assertIn("uncommitted changes", out)
        self.assertEqual(self.head(), before)
        with open(os.path.join(self.live, "couchd.py")) as f:
            self.assertIn("trying something", f.read())

    def test_local_commits_are_never_overwritten(self):
        mine = self.commit({"couchd.py": "print('desk')\n"}, "desk change", repo=self.live, push=False)
        code, out = self.run_update("check")
        self.assertEqual(code, 0, out)
        self.assertIn("push them", out)
        self.commit({"couchd.py": "print('phone')\n"}, "phone change")
        code, out = self.run_update("check")
        self.assertEqual(code, 1, out)
        self.assertIn("both moved on", out)
        self.assertEqual(self.head(), mine)

    def test_install_writes_and_enables_the_timer(self):
        code, out = self.run_update("install")
        self.assertEqual(code, 0, out)
        units = os.path.join(self.dir, "config", "systemd", "user")
        with open(os.path.join(units, "couch-update.service")) as f:
            service = f.read()
        self.assertIn(f'"{os.path.realpath(os.path.join(self.live, "couch-update"))}" check', service)
        with open(os.path.join(units, "couch-update.timer")) as f:
            self.assertIn("OnUnitActiveSec=2min", f.read())
        self.assertIn("--user enable --now couch-update.timer", self.calls())
        code, out = self.run_update("remove")
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(os.path.join(units, "couch-update.timer")))

    def test_status_reads_back(self):
        self.commit({"couchd.py": "print('v2')\n"}, "v2: bigger buttons")
        self.run_update("check")
        code, out = self.run_update("status")
        self.assertEqual(code, 0, out)
        self.assertIn("Auto-update: off", out)
        self.assertIn("Last update:", out)
        self.assertIn("v2: bigger buttons", out)

    def test_bad_bash_syntax_is_held_back(self):
        before = self.head()
        bad = self.commit({"bedroom-stream": "#!/bin/bash\nif true; then\n"}, "broken shell script")
        code, out = self.run_update("check")
        self.assertEqual(code, 1, out)
        self.assertIn("bedroom-stream syntax failed", out)
        self.assertEqual(self.head(), before)
        self.assertEqual(self.state()["held"]["commit"], bad)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
