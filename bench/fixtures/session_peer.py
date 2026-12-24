#!/usr/bin/env python3
"""Small controlled peer for SDK transport tests, not a Bob geometry implementation."""
import argparse
import json
import os
import re
import struct
import sys
import time
from pathlib import Path


def cube_stl(edge):
    v = [(0, 0, 0), (edge, 0, 0), (edge, edge, 0), (0, edge, 0),
         (0, 0, edge), (edge, 0, edge), (edge, edge, edge), (0, edge, edge)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return bytes(80) + struct.pack("<I", 12) + b"".join(
        struct.pack("<12fH", 0, 0, 0, *v[a], *v[b], *v[c], 0) for a, b, c in faces
    )


if sys.argv[1] == "spec":
    print("box")
    sys.exit(0)
if sys.argv[1] != "session" or os.getenv("BOB_PEER_MODE") == "bad-start":
    sys.exit(2)
parser = argparse.ArgumentParser()
parser.add_argument("--no-fs", action="store_true")
parser.add_argument("--unit", default="m")
parser.add_argument("--out", action="append", default=[])
options = parser.parse_args(sys.argv[2:])
paths = options.out
if marker := os.getenv("BOB_PEER_PATHFILE"):
    Path(marker).write_text(os.getcwd(), encoding="utf-8")
unit = options.unit
live, undo, redo, saves, rev, exported = {}, [], [], {}, 0, None
for line in sys.stdin:
    r = json.loads(line)
    op = r["op"]
    trial = live
    try:
        if r.get("revision", rev) != rev:
            raise ValueError("stale revision")
        if op in ("eval", "query"):
            script = r["script"]
            if script == "wait":
                time.sleep(60)
            if script == "malformed":
                print('{"ok": true}', flush=True)
                continue
            if script == "oversized":
                print("x" * (16 * 1024 * 1024 + 1), flush=True)
                continue
            if script == "fragmented":
                sys.stdout.write('{"ok":')
                sys.stdout.flush()
                time.sleep(0.02)
                sys.stdout.write('true,"revision":0,"parts":{},"log":[],"unit":"m",'
                                 '"export_current":false,"preview_current":false,'
                                 '"instances":0,"used":[]}\r\n')
                sys.stdout.flush()
                continue
            m = re.fullmatch(r"(\w+)=box\((\d+)\)", script)
            if not m:
                raise ValueError("unknown function")
            trial = {**live, m[1]: int(m[2])}
        if "out" in r:
            if r["out"] not in paths or not r["out"].endswith(".stl") or not trial:
                raise ValueError("output not available")
            Path(r["out"]).write_bytes(cube_stl(next(iter(trial.values()))))
        if op == "eval":
            undo.append(live)
            redo.clear()
            live = trial
            rev += 1
        elif op == "checkpoint":
            saves[r["name"]] = live
        elif op == "rollback":
            live = saves[r.get("name") or next(reversed(saves))]
            undo, redo = [], []
            rev += 1
        elif op == "undo":
            redo.append(live)
            live = undo.pop()
            rev += 1
        elif op == "redo":
            undo.append(live)
            live = redo.pop()
            rev += 1
        elif op == "reset":
            live, undo, redo, saves = {}, [], [], {}
            rev += 1
        if "out" in r:
            exported = rev
        result = dict(ok=True, revision=rev, export_current=(exported == rev and op != "query"),
                      preview_current=False, instances=0, used=[], log=[], unit=unit,
                      parts={name: dict(volume=edge**3, tris=12) for name, edge in
                             (trial if op == "query" else live).items()})
    except (ValueError, KeyError, IndexError) as exc:
        result = dict(ok=False, revision=rev, error=str(exc))
    print(json.dumps(result), flush=True)
    if os.getenv("BOB_PEER_MODE") == "no-read":
        time.sleep(60)
