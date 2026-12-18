#!/usr/bin/python3 -I
"""_cfg_lock must be an OS file lock, not only a thread lock.

`couchd.py pin` and `couchd.py devices` are separate processes from the server.
A threading.Lock does not cover them, so a read-modify-write in one can save
over the other's update. Run: python3 -I tests/test_config_lock.py
"""
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

FAIL = (
    "another process entered _cfg_lock while this process still held it. "
    "_cfg_lock must include an OS file lock (fcntl.flock on CONFIG_LOCK) so "
    "`couchd.py pin` and `couchd.py devices` can't clobber the running server"
)


def couchd():
    """Import after the suite's test_couchd.py has pointed state at a temp dir, when it has."""
    if "couchd" in sys.modules:
        return sys.modules["couchd"]
    root = tempfile.mkdtemp(prefix="couch-lock-home-")
    os.environ["HOME"] = root
    os.environ["XDG_STATE_HOME"] = os.path.join(root, "state")
    os.environ["QUICKPUFF_SOCKET"] = os.path.join(root, "quickpuff.sock")
    import couchd as mod
    return mod


CHILD = textwrap.dedent("""\
    import os, sys
    sys.path.insert(0, sys.argv[1])
    started, entered = sys.argv[2], sys.argv[3]
    import couchd
    open(started, "w").close()
    with couchd._cfg_lock:
        open(entered, "w").close()
        cfg = couchd.load_config()
        extra = [p for p in (cfg.get("extra_pins") or []) if isinstance(p, str)]
        extra.append("2222")
        cfg["extra_pins"] = extra
        couchd.save_config(cfg)
""")


class ConfigFileLock(unittest.TestCase):
    def setUp(self):
        self.cd = couchd()
        self.tmp = tempfile.mkdtemp(prefix="couch-lock-")
        self.state = os.path.join(self.tmp, "state", "couch-command")
        os.makedirs(self.state)
        self.had_lock_path = hasattr(self.cd, "CONFIG_LOCK")
        self.saved = (self.cd.STATE_DIR, self.cd.CONFIG,
                      getattr(self.cd, "CONFIG_LOCK", None), dict(self.cd._cfg_cache))
        self.cd.STATE_DIR = self.state
        self.cd.CONFIG = os.path.join(self.state, "config.json")
        self.cd.CONFIG_LOCK = os.path.join(self.state, "config.lock")
        self.cd._cfg_cache.update(key=None, cfg=None)
        self.proc = None

    def tearDown(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.cd.STATE_DIR, self.cd.CONFIG = self.saved[0], self.saved[1]
        if self.had_lock_path:
            self.cd.CONFIG_LOCK = self.saved[2]
        else:
            del self.cd.CONFIG_LOCK
        self.cd._cfg_cache.clear()
        self.cd._cfg_cache.update(self.saved[3])
        # Leave the temp dir. The next case uses its own, and deleting it while a
        # killed child still has it open is unnecessary for the assertion.

    def test_other_process_blocks_until_the_lock_is_released(self):
        started = os.path.join(self.tmp, "started")
        entered = os.path.join(self.tmp, "entered")
        env = dict(os.environ)
        env["HOME"] = self.tmp
        env["XDG_STATE_HOME"] = os.path.join(self.tmp, "state")
        env["QUICKPUFF_SOCKET"] = os.path.join(self.tmp, "quickpuff.sock")
        with self.cd._cfg_lock:
            cfg = self.cd.load_config()
            cfg["extra_pins"] = []
            self.cd.save_config(cfg)
            self.proc = subprocess.Popen(
                [sys.executable, "-I", "-c", CHILD, HERE, started, entered],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            deadline = time.monotonic() + 5
            while not os.path.exists(started):
                if self.proc.poll() is not None:
                    err = self.proc.stderr.read()
                    self.fail(f"child exited before taking the lock: {err}")
                if time.monotonic() > deadline:
                    self.fail("child never started")
                time.sleep(0.02)
            # The child has imported couchd and is at `with _cfg_lock`. A thread
            # lock in this process does not stop it; a file lock does.
            end = time.monotonic() + 0.4
            while time.monotonic() < end and not os.path.exists(entered):
                time.sleep(0.02)
            self.assertFalse(os.path.exists(entered), FAIL)
            cfg = self.cd.load_config()
            cfg["extra_pins"] = ["1111"]
            self.cd.save_config(cfg)
        try:
            out, err = self.proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            out, err = self.proc.communicate()
            self.fail(f"child still blocked after the lock was released: {err or out}")
        self.assertEqual(self.proc.returncode, 0, err or out)
        with self.cd._cfg_lock:
            pins = self.cd.load_config().get("extra_pins")
        self.assertEqual(pins, ["1111", "2222"])


if __name__ == "__main__":
    unittest.main()
