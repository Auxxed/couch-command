#!/usr/bin/python3 -I
import json
import os
import pathlib
import struct
import sys
import tempfile
import time

sys.dont_write_bytecode = True

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import couchd  # noqa: E402


def bench(name, fn, iters):
    for _ in range(min(10, iters)):
        fn()
    t0 = time.perf_counter()
    for _ in range(iters):
        fn()
    dt = (time.perf_counter() - t0) / iters
    print(f"{name:34s}: {dt*1e3:8.4f} ms/op ({dt*1e6:8.1f} us/op)")


def make_shortcuts_vdf(n=200):
    buf = bytearray(b"\x00shortcuts\x00")
    for i in range(n):
        buf += b"\x00" + str(i).encode() + b"\x00"
        buf += b"\x02appid\x00" + struct.pack("<I", 100000 + i)
        buf += b"\x01AppName\x00" + f"Custom Game {i}".encode() + b"\x00"
        buf += b"\x01Exe\x00" + f"/games/game_{i}/run.sh".encode() + b"\x00"
        buf += b"\x02LastPlayTime\x00" + struct.pack("<I", 1700000000 + i)
        buf += b"\x08"
    buf += b"\x08\x08"
    return bytes(buf)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        # 1. Config cache benchmark (25 paired tokens)
        cfg_path = os.path.join(tmp, "config.json")
        tokens = {f"{i:064x}": {"name": f"Phone {i}", "since": 1700000000 + i} for i in range(25)}
        with open(cfg_path, "w") as f:
            json.dump({"pin": "1234", "tokens": tokens, **couchd.DEFAULTS}, f)
        couchd.CONFIG = cfg_path
        couchd._cfg_cache.update(key=None, cfg=None)
        couchd.load_config()
        bench("load_config (cached, 25 tokens)", couchd.load_config, 2000)

        # 2. private(ip) benchmark (hot HTTP gate)
        ips = ["192.168.1.42", "::ffff:127.0.0.1", "100.88.12.5", "8.8.8.8", "fd7a:115c:a1e0::1"]
        bench("private(5 IPs)", lambda: [couchd.private(ip) for ip in ips], 5000)

        # 3. read_vdf_binary(200 shortcuts)
        vdf = make_shortcuts_vdf(200)
        bench("read_vdf_binary(200 shortcuts)", lambda: couchd.read_vdf_binary(vdf), 1000)

        # 4. steam_art with nested hash subdirs (10 subdirs x 15 junk files + cover)
        couchd.STEAM = tmp
        app_dir = pathlib.Path(tmp) / "appcache/librarycache/570"
        app_dir.mkdir(parents=True)
        (app_dir / "library_600x900.jpg").write_bytes(b"jpg")
        for d in range(10):
            sub = app_dir / f"hash{d:02d}"
            sub.mkdir()
            for f_i in range(15):
                (sub / f"asset_{f_i}.jpg").write_bytes(b"x")
        bench("steam_art(10 hash dirs)", lambda: couchd.steam_art("570"), 500)

        # 5. _saved_lights_view(100 lights)
        lights = [{"id": f"light_{i}", "name": f"Light {i}", "style": "fade", "colors": ["#ff0000", "#00ff00"]} for i in range(100)]
        bench("_saved_lights_view(100 lights)", lambda: couchd._saved_lights_view(lights), 2000)


if __name__ == "__main__":
    main()
