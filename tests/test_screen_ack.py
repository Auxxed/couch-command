#!/usr/bin/python3 -I
"""Live-screen frames must be acked when they arrive, not after JPEG decode.

The server only keeps a couple of frames in flight. Acking after decode means
a slow phone stops the stream instead of skipping to the newest frame.
Run: python3 -I tests/test_screen_ack.py
"""
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(HERE, "web", "app.js")
PAGE = os.path.join(HERE, "web", "index.html")
PROTO = os.path.join(HERE, "web", "screen_proto.js")

FAIL = (
    "handleBinaryFrame queues a frame (scrQueuedBuf) before acking it. "
    "Call planBinaryFrame() and send the ack before queueing or decoding, "
    "so a slow JPEG decode cannot stall the live screen"
)


def extract_function(src, name):
    marker = f"function {name}("
    start = src.find(marker)
    if start < 0:
        raise AssertionError(f"{name}() is missing from web/app.js. {FAIL}")
    i = src.find("{", start)
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[start:j + 1]
    raise AssertionError(f"could not read {name}()")


class ScreenAck(unittest.TestCase):
    def test_frame_is_acked_before_it_is_queued(self):
        with open(APP) as f:
            fn = extract_function(f.read(), "handleBinaryFrame")
        plan_at = fn.find("planBinaryFrame")
        ack_at = fn.find('type: "ack"')
        queue_at = fn.find("scrQueuedBuf")
        self.assertGreater(plan_at, -1, FAIL)
        self.assertGreater(ack_at, -1, FAIL)
        self.assertGreater(queue_at, -1, FAIL)
        self.assertLess(plan_at, queue_at, FAIL)
        self.assertLess(ack_at, queue_at, FAIL)

    def test_page_loads_the_planner_first(self):
        with open(PAGE) as f:
            html = f.read()
        proto = html.find('src="/screen_proto.js"')
        app = html.find('src="/app.js"')
        self.assertGreater(proto, -1, "index.html must load /screen_proto.js before /app.js")
        self.assertLess(proto, app, "index.html must load /screen_proto.js before /app.js")

    def test_plan_acks_on_arrival_and_keeps_the_latest(self):
        node = shutil.which("node")
        if not node:
            self.fail("node is required to run planBinaryFrame()")
        script = r"""
const fs = require("fs");
const vm = require("vm");
const ctx = {};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
if (typeof ctx.planBinaryFrame !== "function") {
  console.error("screen_proto.js must set globalThis.planBinaryFrame");
  process.exit(1);
}
function frame(gen, seq, extra) {
  const buf = new ArrayBuffer(8 + extra);
  new DataView(buf).setUint32(0, gen);
  new DataView(buf).setUint32(4, seq);
  return buf;
}
const plan = ctx.planBinaryFrame;
const watching = { active: true, decoding: false, watchGen: 7 };
const checks = [
  ["too short to be a frame", plan(watching, new ArrayBuffer(8)),
    { ack: false, use: false, queue: false }],
  ["arrived while idle", plan(watching, frame(7, 3, 4)),
    { ack: true, use: true, queue: false, gen: 7, seq: 3 }],
  ["arrived while decoding", plan({ ...watching, decoding: true }, frame(7, 4, 4)),
    { ack: true, use: true, queue: true, gen: 7, seq: 4 }],
  ["stale generation still acked", plan(watching, frame(6, 9, 4)),
    { ack: true, use: false, queue: false, gen: 6, seq: 9 }],
  ["paused screen still acked", plan({ ...watching, active: false }, frame(7, 1, 4)),
    { ack: true, use: false, queue: false }],
];
for (const [label, got, want] of checks) {
  for (const [key, value] of Object.entries(want)) {
    if (got[key] !== value) {
      console.error(label + ": " + key + " is " + got[key] + ", want " + value);
      console.error("planBinaryFrame() must ack a real frame before decode and queue only the latest");
      process.exit(1);
    }
  }
}
console.log("ok");
"""
        r = subprocess.run([node, "-e", script, PROTO], capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr).strip())


if __name__ == "__main__":
    unittest.main()
