#!/usr/bin/env python3
"""Tests bob-mcp.py as a real MCP client would: starts the server over stdio, lists its tools
and calls each one with real Bob scripts. Python standard library only.

  python3 tools/mcp/test_mcp.py        # uses $BOB, else bob on PATH, else dist/bob-linux-x86_64
  python3 tools/mcp/test_mcp.py -v     # also prints every message sent and received
"""

import base64
import importlib.util
import json
import ntpath
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import zlib
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SERVER = os.path.join(HERE, "bob-mcp.py")
VERBOSE = "-v" in sys.argv
FAILS = []

NEAR_MISS = """units("mm")
cup = cyl(40, 90, segs=48) | shell(3)
handle = torus(25, 5, segs=24, rings=12, rot=(90, 0, 0), at=(70.5, 0, 0))
"""
JOINED = """units("mm")
cup = cyl(40, 90, segs=48) | shell(3)
  | add(torus(25, 5, segs=24, rings=12, rot=(90, 0, 0), at=(65, 0, 0)))
"""
SCENE = """plate = box(4, 2, 0.4) | bevel(vertical, 0.3, segs=4) | cut(cyl(0.5, 0.6, segs=48))
  | mat("steel")
light("area", at=(-3,-4,5), look=(0,0,0), power=900, size=3)
camera((4.2,-5.0,3.4), (0,0,0), fov=34)
"""


def find_bob():
    for b in (os.environ.get("BOB"), shutil.which("bob"),
              os.path.join(ROOT, "bazel-bin", "bob"), os.path.join(ROOT, "dist", "bob-linux-x86_64")):
        if b and os.path.isfile(b):
            return os.path.abspath(b)
    sys.exit("no bob found: set BOB")


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        FAILS.append(what)


class Client:
    def __init__(self, env=None, cwd=None, server_args=()):
        e = dict(os.environ)
        e.update(env or {})
        self.p = subprocess.Popen([sys.executable, SERVER, *server_args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=e, cwd=cwd)
        self.q = queue.Queue()
        self.next_id = 0
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self.p.stderr.read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            msg = json.loads(line)
            if VERBOSE:
                print("  <- " + clip(line.decode().strip()))
            self.q.put(msg)

    def send(self, msg):
        line = json.dumps(msg)
        if VERBOSE:
            print("  -> " + clip(line))
        self.p.stdin.write(line.encode() + b"\n")
        self.p.stdin.flush()

    def request(self, method, params=None, timeout=120, notes=None):
        self.next_id += 1
        rid = self.next_id
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        while True:
            m = self.q.get(timeout=timeout)
            if m.get("id") == rid:
                return m
            if notes is not None and "method" in m:
                notes.append(m)

    def call(self, name, args, **kw):
        return self.request("tools/call", {"name": name, "arguments": args}, **kw)

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)
        self.p.stdout.close()
        self.p.stderr.close()


def clip(s, n=400):
    return s if len(s) <= n else s[:n] + "... (%d chars)" % len(s)


def body(resp):
    r = resp.get("result") or {}
    return "\n".join(c.get("text", "") for c in r.get("content", []) if c["type"] == "text")


def images(resp):
    return [c for c in (resp.get("result") or {}).get("content", []) if c["type"] == "image"]


def png_size(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def load_server():
    spec = importlib.util.spec_from_file_location("bob_mcp", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_protocol(c):
    r = c.request("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                 "clientInfo": {"name": "test", "version": "1"}})
    check(r["result"]["protocolVersion"] == "2025-11-25", "initialize echoes 2025-11-25")
    c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    r = c.request("initialize", {"protocolVersion": "2099-01-01", "capabilities": {}})
    check(r["result"]["protocolVersion"] == "2025-11-25", "initialize with an unknown version gets 2025-11-25")
    check(c.request("ping")["result"].get("resultType") == "complete", "ping")
    r = c.request("tools/list")
    names = [t["name"] for t in r["result"]["tools"]]
    check(names == ["spec", "eval", "render", "inspect"], "tools/list: %s" % names)
    check(len(json.dumps(r["result"]["tools"])) < 2600, "tool schemas stay small (%d chars)" % len(json.dumps(r["result"]["tools"])))
    modern = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                        "io.modelcontextprotocol/clientCapabilities": {}}}
    r = c.request("server/discover", modern)
    check("2026-07-28" in r["result"]["supportedVersions"] and r["result"]["ttlMs"] > 0, "server/discover (2026-07-28)")
    r = c.request("tools/list", modern)
    check(len(r["result"]["tools"]) == 4 and r["result"]["cacheScope"] == "public", "stateless tools/list")
    r = c.request("tools/list", {"_meta": {"io.modelcontextprotocol/protocolVersion": "1999-01-01"}})
    check(r.get("error", {}).get("code") == -32022, "unsupported version gives -32022")
    check(c.request("nope/nope").get("error", {}).get("code") == -32601, "unknown method gives -32601")
    check(c.call("nope", {}).get("error", {}).get("code") == -32602, "unknown tool gives -32602")
    c.p.stdin.write(b"{not json\n")
    c.p.stdin.flush()
    check(c.q.get(timeout=10).get("error", {}).get("code") == -32700, "bad JSON gives -32700")


def test_tools(c, d):
    r = c.call("spec", {})
    check("Bob-Pipe" in body(r) and not r["result"]["isError"], "spec returns the language reference")
    r = c.call("spec", {"topic": "materials"})
    check("subsurface" in body(r) and "Bob-Pipe" not in body(r), "spec: one topic")
    r = c.call("spec", {"topic": "nope"})
    check(r["result"]["isError"], "spec: unknown topic is a tool error")

    r = c.call("eval", {"script": "box(10,10", "cwd": d})
    check(r["result"]["isError"] and "line" in body(r), "eval: syntax error comes back as a tool error: " + body(r))

    r = c.call("eval", {"script": NEAR_MISS, "cwd": d})
    check(not r["result"]["isError"] and 'almost touch' in body(r), "eval: near-miss warning reaches the agent")
    r = c.call("eval", {"script": JOINED, "cwd": d})
    rep = json.loads(body(r).splitlines()[-1])
    check("almost touch" not in body(r) and rep["parts"]["cup"]["genus"] == 1, "eval: joined handle, no warning, genus 1")

    r = c.call("eval", {"script": NEAR_MISS, "cwd": d, "out": ["out/mug.glb", "out/mug.stl"], "scene": True})
    check(os.path.isfile(os.path.join(d, "out", "mug.glb")) and os.path.isfile(os.path.join(d, "out", "mug.stl")),
          "eval: exports into a new folder")
    check("wrote: " + os.path.join(d, "out", "mug.glb") in body(r), "eval: reports where it wrote")
    r = c.call("eval", {"script": NEAR_MISS, "out": ["x.png"], "cwd": d})
    check(r["result"]["isError"], "eval: refuses an export it cannot write")

    r = c.call("inspect", {"path": "out/mug.stl", "cwd": d})
    check("WT=ok" in body(r) and not r["result"]["isError"], "inspect: " + body(r).splitlines()[0])
    r = c.call("inspect", {"path": "missing.stl", "cwd": d})
    check(r["result"]["isError"], "inspect: missing file is a tool error")

    r = c.call("render", {"script": SCENE, "out": "shots/plate.png", "size": "160x90", "spp": 4, "cwd": d})
    img = images(r)
    path = os.path.join(d, "shots", "plate.png")
    check(os.path.isfile(path) and len(img) == 1 and img[0]["mimeType"] == "image/png", "render: PNG written and returned")
    check(img and png_size(base64.b64decode(img[0]["data"])) == (160, 90), "render: small image sent as is")
    check("wrote: " + path in body(r), "render: reports the path")

    if os.name == "nt":  # The Docker shim on other platforms may not mount the parent of cwd.
        work = os.path.join(d, "work")
        os.mkdir(work)
        r = c.call("render", {"script": SCENE, "out": "../outside.png", "size": "32x32", "spp": 1, "cwd": work})
        path = os.path.join(d, "outside.png")
        check(os.path.isfile(path) and "wrote: " + path in body(r) and len(images(r)) == 1,
              "render: PNG outside cwd reported and shown")

    r = c.call("render", {"script": SCENE, "out": "wide.png", "size": "1800x120", "spp": 1, "cwd": d})
    img = images(r)
    w, h = png_size(base64.b64decode(img[0]["data"])) if img else (0, 0)
    check(img and w <= 1024 and h > 0 and "shown at" in body(r), "render: big image shrunk to %dx%d" % (w, h))
    if img:  # the shrunk PNG must decode
        raw = base64.b64decode(img[0]["data"])
        idat = raw[33 + 8 : -12]
        check(len(zlib.decompress(idat)) == (w * 3 + 1) * h, "render: shrunk PNG is valid")

    r = c.call("render", {"script": SCENE + "render(transparent=true)\n", "out": "clear.png", "size": "1024x576", "spp": 1, "cwd": d})
    img = images(r)
    raw = base64.b64decode(img[0]["data"]) if img else b""
    w, h = png_size(raw) if img else (0, 0)
    check(img and w == 512 and raw[25] == 6 and len(zlib.decompress(raw[41:-12])) == (w * 4 + 1) * h,
          "render: transparent PNG shrunk as RGBA")

    r = c.call("render", {"script": SCENE + "render(size=(1280,720))\n", "out": "pv.png", "preview": True, "cwd": d})
    img = images(r)
    check(img and png_size(base64.b64decode(img[0]["data"])) == (400, 225), "render: preview is 400 px wide")
    r = c.call("render", {"script": SCENE, "out": "big.png", "size": "1024x576", "spp": 1, "cwd": d})
    img = images(r)
    check(img and png_size(base64.b64decode(img[0]["data"]))[0] == 512, "render: shown 512 px wide by default")
    r = c.call("render", {"script": SCENE, "out": "none.png", "size": "64x36", "spp": 1, "show": 0, "cwd": d})
    check(not images(r) and not r["result"]["isError"], "render: show=0 sends no picture")

    r = c.call("render", {"script": SCENE + "b = box(1,1,1) | rot(0,0,90*t) | move(0,0,1)\n",
                          "out": "spin.png", "size": "32x32", "spp": 1, "frames": 3, "cwd": d})
    frames = [os.path.join(d, "spin_%04d.png" % i) for i in range(3)]
    check(all(os.path.isfile(f) for f in frames) and len(images(r)) == 1, "render: PNG frames written, first shown")

    r = c.call("render", {"script": SCENE, "out": "clip.gif", "size": "32x32", "spp": 1, "frames": 2, "cwd": d})
    check(os.path.isfile(os.path.join(d, "clip.gif")) and not images(r), "render: GIF written, path only")

    r = c.call("render", {"script": SCENE, "out": "a.png", "size": "huge", "cwd": d})
    check(r["result"]["isError"] and "640x360" in body(r), "render: bad size is a tool error")
    r = c.call("render", {"script": SCENE, "out": "a.png", "spp": 0, "cwd": d})
    check(r["result"]["isError"], "render: spp 0 is a tool error")
    r = c.call("render", {"script": "x = box(1,1,1)\nrender(size=(100000,100000))\n", "out": "a.png", "cwd": d})
    check(r["result"]["isError"] and "at most" in body(r), "render: bob's own error reaches the agent")


def test_batch(c, d):
    sized = "w = 2\nh = 1\nplate = box(w, h, 0.2) | mat(\"steel\")\n"
    r = c.call("eval", {"script": sized, "sets": [{"w": 1}, {"w": 3, "h": 2}, "w=0"], "out_dir": "var", "cwd": d})
    lines = body(r).splitlines()
    reps = [json.loads(x) for x in lines[1:]]
    check(lines[0].startswith("2/3 ok") and r["result"]["isError"], "batch: one failing variant does not stop the others")
    check([x["name"] for x in reps] == ["model_0", "model_1", "model_2"] and not reps[2]["ok"], "batch: one line per variant, in order")
    check([x["parts"]["plate"]["bbox_max"][:2] for x in reps[:2]] == [[0.5, 0.5], [1.5, 1]], "batch: sets replace the variables")
    one = c.call("eval", {"script": sized.replace("w = 2\nh = 1", "w = 3\nh = 2"), "out": ["one.glb"], "cwd": d})
    same = open(os.path.join(d, "var", "model_1.glb"), "rb").read() == open(os.path.join(d, "one.glb"), "rb").read()
    check(not one["result"]["isError"] and same, "batch: a variant's GLB is byte-identical to the single run")
    r = c.call("eval", {"scripts": {"cup": JOINED, "plate": SCENE}, "out_dir": "many", "ext": ["glb", "stl"], "cwd": d})
    check(not r["result"]["isError"] and body(r).startswith("2/2 ok")
          and all(os.path.isfile(os.path.join(d, "many", f)) for f in ("cup.glb", "cup.stl", "plate.glb", "plate.stl")),
          "batch: several scripts, several formats")
    check(not [f for f in os.listdir(d) if f.startswith(".bob-batch-")], "batch: leaves no temporary scripts")
    r = c.call("eval", {"script": sized, "sets": [{"depth": 1}], "cwd": d})
    check(r["result"]["isError"] and "no top-level" in body(r), "batch: an unknown variable is an error")
    r = c.call("eval", {"scripts": {"../x": sized}, "cwd": d})
    check(r["result"]["isError"], "batch: a name with a path is refused")


def test_timeout_and_cancel(d):
    if os.name == "nt":
        fake = os.path.join(d, "slowbob.cmd")
        with open(fake, "w", encoding="ascii") as f:
            f.write('@"%s" -c "import time; time.sleep(30)"\r\n' % sys.executable)
    else:
        fake = os.path.join(d, "slowbob")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\nexec sleep 30\n")
        os.chmod(fake, 0o755)
    c = Client({"BOB": fake, "BOB_MCP_TIMEOUT": "6"})
    notes = []
    r = c.request("tools/call", {"name": "eval", "_meta": {"progressToken": 7},
                                 "arguments": {"script": "x = box(1,1,1)", "cwd": d}}, timeout=30, notes=notes)
    check(r["result"]["isError"] and "did not finish" in body(r), "timeout stops bob and says so")
    check([n["params"]["progressToken"] for n in notes] == [7], "progress notification while bob runs")
    c.next_id += 1
    c.send({"jsonrpc": "2.0", "id": c.next_id, "method": "tools/call",
            "params": {"name": "eval", "arguments": {"script": "x = 1", "cwd": d}}})
    c.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": c.next_id}})
    r = c.request("ping", timeout=20)
    check("result" in r and c.q.empty(), "cancelled call sends no result; server still answers")
    c.close()

    c = Client({"BOB": os.path.join(d, "no-such-bob")})
    r = c.call("eval", {"script": "x = box(1,1,1)", "cwd": d})
    check(r["result"]["isError"] and "install" in body(r).lower(), "missing bob: tool error with install hint")
    c.close()


def test_cancel_before_worker_starts():
    server = load_server()
    dispatched, evaluations, replies = [], [], []

    class DelayedThread:
        def __init__(self, *, target, args, daemon):
            self.run = lambda: target(*args)

        def start(self):
            dispatched.append(self.run)

    def evaluate(args, job):
        evaluations.append(args)
        return [], False

    server.HANDLERS["eval"] = evaluate
    with patch.object(server.threading, "Thread", DelayedThread), patch.object(server, "send", replies.append):
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "eval", "arguments": {"script": "box(1,1,1)"}}})
        server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
        dispatched.pop()()
    check(not evaluations and not replies, "cancel before dispatch neither calls Bob nor sends a result")
    check(not server._jobs, "cancel before dispatch leaves no active job")


def test_thin_png_shrink(d):
    m = load_server()
    rgb_path = os.path.join(d, "thin_rgb.png")
    with open(rgb_path, "wb") as f:
        f.write(m.png_write(1024, 1, 3, 2, [bytes([100, 150, 200] * 1024)]))
    data, note = m.png_for_agent(rgb_path, 512)
    w, h, ch, _, rows = m.png_read(data)
    check((w, h, ch) == (512, 1, 3) and rows[0][:3] == bytes([100, 150, 200]) and "512x1" in (note or ""),
          "png: thin RGB banner shrinks to 512x1 instead of 512x0")

    rgba_path = os.path.join(d, "thin_rgba.png")
    with open(rgba_path, "wb") as f:
        f.write(m.png_write(1600, 2, 4, 6, [bytes([200, 40, 80, 128] * 1600)] * 2))
    data, note = m.png_for_agent(rgba_path, 512)
    w, h, ch, _, rows = m.png_read(data)
    check((w, h, ch) == (400, 1, 4) and rows[0][:4] == bytes([200, 40, 80, 128]) and "400x1" in (note or ""),
          "png: thin RGBA banner shrinks to 400x1 with alpha preserved")


def test_preview_edges():
    m = load_server()
    for ch in (3, 4):
        alpha = b"\xff" if ch == 4 else b""
        black = bytes(3) + alpha
        red = bytes([255, 0, 0]) + alpha
        green = bytes([0, 255, 0]) + alpha
        rows = [black * 4 + red] * 4 + [green * 5]
        w, h, preview = m.png_shrink(5, 5, ch, rows, 2)
        check((w, h) == (2, 2) and preview == [
            black + bytes([85, 0, 0]) + alpha,
            bytes([0, 85, 0]) + alpha + bytes([57, 85, 0]) + alpha,
        ], "png: include bottom and right edges for %d channels" % ch)
    rows = [bytes(12)] * 2 + [bytes(8) + bytes([255, 0, 0, 255])]
    check(m.png_shrink(3, 3, 4, rows, 2)[2] == [bytes([255, 0, 0, 28])],
          "png: weight the last pixel by alpha over the full source area")


def test_windows_paths(d):
    m = load_server()
    cwd = r"C:\Users\ann\proj"
    check(m.bob_path(r"C:\Users\ann\proj\out\a.png", cwd, "wsl", nt=True)[0] == "out/a.png", "win: inside cwd -> relative")
    check(m.bob_path(r"out\a.png", cwd, "wsl", nt=True) == ("out/a.png", r"C:\Users\ann\proj\out\a.png"), "win: relative stays")
    check(m.bob_path(r"D:\renders\a.png", cwd, "wsl", nt=True)[0] == "/mnt/d/renders/a.png", "win: other drive -> /mnt/d")
    written = ["/mnt/d/renders/a_0000.png", "/mnt/d/renders/a_0001.png"]
    check(m.render_paths(cwd, r"D:\renders\a.png", written, path=ntpath) ==
          [r"D:\renders\a_0000.png", r"D:\renders\a_0001.png"], "win: numbered frames on another drive")
    check(m.bob_path(r"C:\Temp\a b.png", cwd, "wsl", nt=True)[0] == "/mnt/c/Temp/a b.png", "win: outside cwd -> /mnt/c")
    check(m.wsl_path(r"\\wsl.localhost\Ubuntu\home\ann\a.png") == "/home/ann/a.png", "win: \\\\wsl.localhost path")
    check(m.wsl_path(r"\\wsl$\Ubuntu\tmp") == "/tmp", "win: \\\\wsl$ path")
    check(m.bob_path("../x.png", "/home/ann/p", "native", nt=False)[0] == "/home/ann/x.png", "posix: outside cwd -> absolute")
    try:
        m.bob_path(r"C:\100%\a.png", r"C:\x", "cmd", nt=True)
        check(False, "win: %% path through a generic bob.cmd is refused")
    except m.ToolError:
        check(True, "win: %% path through a generic bob.cmd is refused")
    # The bob.cmd that tools/install.ps1 writes (and the older form): run wsl.exe directly.
    with open(os.path.join(ROOT, "tools", "install.ps1"), encoding="utf-8") as f:
        ps1 = f.read()
    m_cmd = re.search(r"(@wsl\.exe [^\r\n']+)", ps1)
    check(m_cmd is not None, "win: install.ps1 defines a wsl.exe bob.cmd shim")
    shims = [
        ("legacy bob.cmd", '@wsl.exe -e sh -c "exec ~/.local/bin/bob \\"$@\\"" bob %*\r\n'),
    ]
    if m_cmd:
        shims.append(("install.ps1 bob.cmd", m_cmd.group(1) + "\r\n"))
    shim = os.path.join(d, "bob.cmd")
    old = os.environ.get("BOB")
    try:
        for label, content in shims:
            with open(shim, "w", encoding="ascii") as f:
                f.write(content)
            os.environ["BOB"] = shim
            cmd, mode = m.find_bob()
            check(mode == "wsl" and cmd == ["wsl.exe", "-e", "sh", "-c", 'exec ~/.local/bin/bob "$@"', "bob"],
                  "win: %s is run as wsl.exe directly" % label)
    finally:
        if old is None:
            os.environ.pop("BOB", None)
        else:
            os.environ["BOB"] = old


def main():
    bob = find_bob()
    os.environ["BOB"] = bob
    print("bob: " + bob)
    d = tempfile.mkdtemp(prefix="bob_mcp_test_")
    try:
        c = Client(cwd=d)
        test_protocol(c)
        test_tools(c, d)
        test_batch(c, d)
        c.close()
        test_timeout_and_cancel(d)
        test_cancel_before_worker_starts()
        test_thin_png_shrink(d)
        test_preview_edges()
        test_windows_paths(d)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print("%s: %d failed" % ("FAIL" if FAILS else "PASS", len(FAILS)))
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
