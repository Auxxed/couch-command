#!/usr/bin/python3 -I
"""Presses for the TV must arrive in order, and a held key must stop when it's let go.

Runs web/lane.js in node. Run: python3 -I tests/test_lane.py
"""
import os
import shutil
import subprocess
import unittest

LANE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "lane.js")
SCRIPT = r"""
const vm = require("vm"), fs = require("fs"), assert = require("assert");
const ctx = { Date };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  // The first request is slow; the second must still land after it.
  let got = [];
  let press = ctx.makeLane(async (key, ms) => { await sleep(ms); got.push(key); });
  press(["down", 60]);
  press(["ok", 0]);
  await sleep(120);
  assert.deepStrictEqual(got, ["down", "ok"]);

  // Holding on a slow network: repeats wait their turn, so at most one lands after letting go.
  got = [];
  press = ctx.makeLane(async (key) => { await sleep(50); got.push(key); });
  press(["right"]);
  for (let i = 0; i < 20; i++) { await sleep(8); press(["right"], true); }
  const atRelease = got.length;
  await sleep(150);
  assert.ok(got.length >= 3, "a held key repeats");
  assert.ok(got.length - atRelease <= 1, `kept going after release: ${got.length - atRelease}`);

  // Taps are never dropped just because another is on its way.
  got = [];
  for (const k of ["a", "b", "c"]) assert.strictEqual(press([k]), true);
  await sleep(220);
  assert.deepStrictEqual(got, ["a", "b", "c"]);

  // When one fails, those behind it are dropped rather than replayed later, and the next press works.
  got = [];
  let broken = true;
  press = ctx.makeLane(async (key) => { await sleep(10); if (broken) throw new Error("asleep"); got.push(key); });
  press(["x"]); press(["y"]);
  await sleep(50);
  broken = false;
  press(["z"]);
  await sleep(50);
  assert.deepStrictEqual(got, ["z"]);

  // A press that waited too long is dropped too.
  got = [];
  let clock = 0;
  press = ctx.makeLane(async (key) => { await sleep(5); clock += 3000; got.push(key); }, { now: () => clock });
  press(["first"]); press(["late"]);
  await sleep(40);
  assert.deepStrictEqual(got, ["first"]);
})().catch((e) => { console.error(e.message); process.exit(1); });
"""


class Lane(unittest.TestCase):
    def test_order_holding_and_giving_up(self):
        node = shutil.which("node")
        if not node:
            self.fail("node is required to run web/lane.js")
        r = subprocess.run([node, "-e", SCRIPT, LANE], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
