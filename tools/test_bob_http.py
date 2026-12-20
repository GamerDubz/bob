"""Loopback HTTP contract; BOB_SESSION_TEST can supply a native session build."""
import base64
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import platform
from threading import Event, Thread
import unittest
from unittest.mock import patch

from bob_client import BobError, BobTimeoutError
from bob_http import Server

ROOT = Path(__file__).resolve().parent.parent
OFFICIAL_BOB = ROOT / "dist" / "bob-linux-x86_64"
BOB_SESSION_TEST = os.getenv("BOB_SESSION_TEST")
PEER = ROOT / "bench" / "fixtures" / "session_peer.py"


class Worker:
    """Capture adapter calls; not a Bob renderer or filesystem isolation test."""
    def __init__(self, **options):
        self.options, self.calls = options, []
        self.closed = False
        self.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def request(self, op, *, script):
        self.calls.append((op, script))
        if script == "invalid":
            raise BobError("unknown function", 0)
        if script == "slow":
            raise BobTimeoutError("Session timed out")
        return {"ok": True, "revision": 1}

    def export(self, fmt, *, script, **fields):
        self.calls.append((fmt, script, fields))
        return {"ok": True, "revision": 1}, b"fixture output"


class HttpContract(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.shutdown()
        self.thread.join(5)
        self.server.server_close()

    def request(self, method, path, body=None, headers=None):
        if headers is None:
            headers = {"Content-Type": "application/json"} if body is not None else {}
        c = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            c.request(method, path, None if body is None else json.dumps(body), headers=headers)
            r = c.getresponse()
            self.assertEqual(r.getheader("Cache-Control"), "no-store")
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def copy_peer(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        peer = Path(work.name) / PEER.name
        shutil.copyfile(PEER, peer)
        peer.chmod(0o700)
        return str(peer)

    def test_health_spec_and_binding(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.request("GET", "/health"), (200, {"ok": True}))
        if BOB_SESSION_TEST or os.name != "nt":
            use_dist = platform.system() == "Linux" and platform.machine() == "x86_64"
            binary = BOB_SESSION_TEST or (str(OFFICIAL_BOB) if use_dist else self.copy_peer())
            with patch.dict(os.environ, {"BOB": binary}):
                status, report = self.request("GET", "/spec")
            self.assertEqual(status, 200, report)
            self.assertIn("Bob-Pipe" if BOB_SESSION_TEST or use_dist else "box", report["spec"])
        self.assertEqual(self.request("GET", "/unknown")[0], 404)
        headers = {"Origin": f"http://localhost:{self.server.server_port}"}
        self.assertEqual(self.request("GET", "/health", headers=headers)[0], 403)

    def test_invalid_requests_never_start_a_worker(self):
        with patch("bob_http.Session") as worker, patch("bob_http.BODY_LIMIT", 128):
            self.assertEqual(self.request("POST", "/eval", {"script": "x" * 128})[0], 413)
            self.assertEqual(self.request("POST", "/eval", {}, {"Content-Type": "text/plain"})[0], 415)
            self.assertEqual(self.request("POST", "/eval", {"script": "x", "unit": "cm", "cwd": "."})[0], 400)
            self.assertEqual(self.request("POST", "/eval", {"script": "x", "assets": {"nested/part.obj": "YQ=="}})[0], 400)
            self.assertEqual(self.request("POST", "/process", {"format": "stl"})[0], 404)
            worker.assert_not_called()

    def test_per_request_workers_and_statuses(self):
        Worker.instances = []
        with patch("bob_http.Session", Worker):
            status, report = self.request("POST", "/eval", {"script": "a=box(1,1,1)"})
            self.assertEqual((status, report["revision"]), (200, 1))
            status, report = self.request("POST", "/eval", {"script": "invalid"})
            self.assertEqual((status, report["revision"]), (422, 0))
            self.assertEqual(self.request("POST", "/eval", {"script": "slow"})[0], 504)
            status, report = self.request("POST", "/eval", {"script": "a=box(2,2,2)", "unit": "mm",
                                                           "format": "stl", "part": "a"})
            self.assertEqual(status, 200, report)
            self.assertEqual(base64.b64decode(report["data"]), b"fixture output")
        self.assertEqual(len(Worker.instances), 4)
        self.assertTrue(all(w.closed for w in Worker.instances))
        self.assertEqual(Worker.instances[0].options, {"unit": "m"})
        w = Worker.instances[-1]
        self.assertEqual(w.options, {"unit": "mm"})
        self.assertEqual(w.calls, [("stl", "a=box(2,2,2)", {"part": "a"})])

    def test_worker_limit_and_recovery(self):
        Worker.instances = []
        first, second, release = Event(), Event(), Event()
        statuses = []

        class BlockingWorker(Worker):
            def request(self, op, *, script):
                arrived = first if script == "first" else second
                arrived.set()
                if not release.wait(4):
                    raise AssertionError("test did not release worker")
                return super().request(op, script=script)

        def evaluate(script):
            status, _ = self.request("POST", "/eval", {"script": script})
            statuses.append(status)

        with patch("bob_http.Session", BlockingWorker):
            started = [Thread(target=evaluate, args=(script,)) for script in ("first", "second")]
            for worker in started:
                worker.start()
            try:
                self.assertTrue(first.wait(4) and second.wait(4))
                self.assertEqual(self.request("POST", "/eval", {"script": "third"})[0], 503)
                self.assertEqual(len(Worker.instances), 2)
            finally:
                release.set()
                for worker in started:
                    worker.join(5)
            self.assertEqual(statuses, [200, 200])

    @unittest.skipIf(os.name == "nt", "controlled peer needs a POSIX launcher")
    def test_loopback_to_sdk_and_child(self):
        with patch.dict(os.environ, {"BOB": self.copy_peer()}):
            first_status, first = self.request("POST", "/eval", {"script": "a=box(2)", "format": "stl"})
            second_status, second = self.request("POST", "/eval", {"script": "b=box(1)"})
        self.assertEqual((first_status, second_status), (200, 200))
        self.assertEqual((first["revision"], second["revision"]), (1, 1))
        self.assertEqual(first["parts"]["a"]["volume"], 8)
        self.assertEqual(len(base64.b64decode(first["data"])), 684)
        self.assertEqual(set(second["parts"]), {"b"})

    @unittest.skipUnless(BOB_SESSION_TEST, "Set BOB_SESSION_TEST to a native build to exercise real eval")
    def test_native_geometry(self):
        with patch.dict(os.environ, {"BOB": BOB_SESSION_TEST}):
            status, first = self.request("POST", "/eval", {"script": "a=box(2,2,2)", "format": "stl"})
        self.assertEqual(status, 200, first)
        self.assertAlmostEqual(first["parts"]["a"]["volume"], 8)
        self.assertEqual(len(base64.b64decode(first["data"])), 684)


if __name__ == "__main__":
    unittest.main()
