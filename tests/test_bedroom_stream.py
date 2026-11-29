"""bedroom-stream keeps the mouse on the desk during a stream: hold_mouse / release_mouse,
run in bash against a stand-in hyprctl. Run: python3 -I tests/test_bedroom_stream.py"""
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "bedroom-stream")

FAKE_HYPRCTL = """#!/bin/bash
case "$1" in
  getoption) printf '{"option": "cursor:no_warps", "bool": %s, "set": true}\\n' "$(cat "$T/value")" ;;
  eval) echo "$2" >> "$T/evals"
        case "$2" in
          *"no_warps = true"*) echo true > "$T/value" ;;
          *"no_warps = false"*) echo false > "$T/value" ;;
        esac ;;
esac
"""


@unittest.skipUnless(shutil.which("jq"), "needs jq")
class MouseHold(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bedroom-stream-test-")
        os.makedirs(os.path.join(self.tmp, "bin"))
        os.makedirs(os.path.join(self.tmp, "state"))
        fake = os.path.join(self.tmp, "bin", "hyprctl")
        with open(fake, "w") as f:
            f.write(FAKE_HYPRCTL)
        os.chmod(fake, 0o755)
        self.set_value("false")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def set_value(self, value):
        with open(self.path("value"), "w") as f:
            f.write(value + "\n")

    def value(self):
        with open(self.path("value")) as f:
            return f.read().strip()

    def evals(self):
        try:
            with open(self.path("evals")) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def saved(self):
        try:
            with open(self.path("state", "warps")) as f:
                return f.read().strip()
        except FileNotFoundError:
            return None

    def run_fns(self, *calls):
        # Just the two functions, cut out of the script, so nothing else runs.
        code = ('STATE="$T/state"\n'
                f'eval "$(sed -n \'/^hold_mouse() {{/,/^desk_monitor() {{/p\' {SCRIPT!r} | sed \'$d\')"\n'
                + "\n".join(calls))
        env = {**os.environ, "T": self.tmp, "PATH": self.path("bin") + ":" + os.environ["PATH"]}
        r = subprocess.run(["bash", "-c", code], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)

    def start_session(self):
        open(self.path("state", "session"), "w").close()

    def test_no_session_leaves_the_mouse_alone(self):
        self.run_fns("hold_mouse")
        self.assertEqual(self.evals(), [])
        self.assertIsNone(self.saved())

    def test_stream_turns_warps_off_and_remembers(self):
        self.start_session()
        self.run_fns("hold_mouse")
        self.assertEqual(self.value(), "true")
        self.assertEqual(self.saved(), "false")
        self.run_fns("hold_mouse")             # watcher's next pass: nothing to do
        self.assertEqual(len(self.evals()), 1)

    def test_config_reload_mid_stream(self):
        self.start_session()
        self.run_fns("hold_mouse")
        self.set_value("false")                # a reload put the config's value back
        self.run_fns("hold_mouse")
        self.assertEqual(self.value(), "true")
        self.assertEqual(self.saved(), "false")  # still the value from before the stream

    def test_release_puts_warps_back_once(self):
        self.start_session()
        self.run_fns("hold_mouse", "release_mouse")
        self.assertEqual(self.value(), "false")
        self.assertIsNone(self.saved())
        n = len(self.evals())
        self.run_fns("release_mouse")
        self.assertEqual(len(self.evals()), n)

    def test_user_who_turned_warps_off_keeps_it(self):
        self.set_value("true")
        self.start_session()
        self.run_fns("hold_mouse", "release_mouse")
        self.assertEqual(self.value(), "true")
        self.assertFalse(any("no_warps = false" in e for e in self.evals()))

    def test_every_end_of_stream_lets_go(self):
        with open(SCRIPT) as f:
            text = f.read()
        for fn in ("unscreen() {", "stop() {", "watch() {"):
            body = text.split(fn, 1)[1].split("\n}\n", 1)[0]
            self.assertIn("release_mouse", body, fn)
        finish = text.split("finish() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("busy && return 0", finish)
        start = text.split("start() {", 1)[1].split("\n}\n", 1)[0]
        self.assertLess(start.index("hold_mouse"), start.index("hl.dsp.focus"))

    def test_move_new_windows_aborts_when_known_missing(self):
        fake = self.path("bin", "hyprctl")
        with open(fake, "w") as f:
            f.write("""#!/bin/bash
case "$1" in
  monitors) echo '[{"name":"BEDROOM","id":9}]' ;;
  clients) echo '[{"address":"0x1","mapped":true,"monitor":0,"class":"firefox","title":"Docs"}]' ;;
  dispatch) echo "$2" >> "$T/dispatches" ;;
esac
""")
        os.chmod(fake, 0o755)
        self.start_session()
        # No $STATE/known (stop removed it mid-pass): must not move desk windows onto BEDROOM.
        code = (
            'OUT=BEDROOM\nSTATE="$T/state"\n'
            f'eval "$(sed -n \'/^move_new_windows() {{/,/^}}/p\' {SCRIPT!r})"\n'
            'move_new_windows\n'
        )
        env = {**os.environ, "T": self.tmp, "PATH": self.path("bin") + ":" + os.environ["PATH"]}
        r = subprocess.run(["bash", "-c", code], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.path("dispatches")))

    def test_screen_positions_desktop_flush_and_game_apart(self):
        fake = self.path("bin", "hyprctl")
        with open(fake, "w") as f:
            f.write("""#!/bin/bash
case "$1" in
  monitors)
    if [ "$2" = "all" ]; then
      echo '[{"name":"DP-2","width":1920,"height":1080,"x":0,"scale":1.25,"transform":0},{"name":"DP-3","width":2560,"height":1440,"x":1536,"scale":1.25,"transform":0}]'
    else
      echo '[{"name":"DP-2","width":1920,"height":1080,"x":0,"scale":1.25,"transform":0},{"name":"DP-3","width":2560,"height":1440,"x":1536,"scale":1.25,"transform":0}]'
    fi ;;
  eval) echo "$2" >> "$T/evals" ;;
esac
""")
        os.chmod(fake, 0o755)
        code = (
            'OUT=BEDROOM\nSTATE="$T/state"\n'
            'take_idle() { :; }\nsleep() { :; }\n'
            f'eval "$(sed -n \'/^right_edge() {{/,/^hold_mouse() {{/p\' {SCRIPT!r} | sed \'$d\')"\n'
            'screen\n'
            'cp "$STATE/pos" "$T/pos_desktop"\n'
            'screen game\n'
            'cp "$STATE/pos" "$T/pos_game"\n'
        )
        env = {**os.environ, "T": self.tmp, "PATH": self.path("bin") + ":" + os.environ["PATH"]}
        r = subprocess.run(["bash", "-c", code], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.path("pos_desktop")) as f:
            self.assertEqual(f.read().strip(), "3584x0")
        with open(self.path("pos_game")) as f:
            self.assertEqual(f.read().strip(), "8000x0")
        self.assertIn("position = '3584x0'", self.evals()[0])
        self.assertIn("position = '8000x0'", self.evals()[1])


if __name__ == "__main__":
    unittest.main()
