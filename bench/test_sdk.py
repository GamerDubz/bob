"""SDK-only tests; set BOB to rerun the shared scenario against a session build."""
import hashlib
import json
import os
from pathlib import Path
import shutil
from struct import unpack_from
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
PEER = HERE / "fixtures/session_peer.py"
NATIVE = os.environ.get("BOB")
sys.path.insert(0, str(HERE.parent / "tools"))
from bob_client import FORMATS, BobError, BobTimeoutError, Session, evaluate, executable, spec


def scenario():
    with Session(unit="mm") as session:
        zero = session.request("inspect")
        session.request("eval", script="p=box(2)")
        session.request("checkpoint", name="first")
        try:
            session.request("eval", script="p=missing()")
        except BobError as error:
            assert "unknown function" in str(error)
            revision_on_error = error.revision
        else:
            raise AssertionError("invalid edit succeeded")
        a, a_data = session.export("stl", revision=1)
        b, b_data = session.export("stl", script="p=box(4)")
        assert unpack_from("<I", a_data, 80) == unpack_from("<I", b_data, 80) == (12,)
        try:
            session.export("stl", revision=1)
        except BobError as error:
            assert "stale revision" in str(error) and error.revision == 2
        else:
            raise AssertionError("stale export succeeded")
        undo = session.request("undo")
        redo = session.request("redo")
        rollback = session.request("rollback")
        query = session.request("query", script="q=box(3)")
        inspected = session.request("inspect")
        assert "q" not in inspected["parts"]
        reset = session.request("reset")
        assert reset["parts"] == {}
    return dict(revisions=[zero["revision"], revision_on_error, a["revision"], b["revision"],
                           undo["revision"], redo["revision"], rollback["revision"], query["revision"],
                           inspected["revision"], reset["revision"]],
                volumes=[a["parts"]["p"]["volume"], b["parts"]["p"]["volume"],
                         undo["parts"]["p"]["volume"], redo["parts"]["p"]["volume"], rollback["parts"]["p"]["volume"], query["parts"]["q"]["volume"],
                         inspected["parts"]["p"]["volume"]],
                bytes=[hashlib.sha256(data).hexdigest() for data in (a_data, b_data)])


@unittest.skipIf(os.name == "nt" and not NATIVE, "controlled peer needs a POSIX script launcher")
class SDK(unittest.TestCase):
    def setUp(self):
        binary = NATIVE
        if not binary:
            peer = Path(self.enterContext(TemporaryDirectory())) / PEER.name
            shutil.copyfile(PEER, peer)
            peer.chmod(0o700)
            binary = str(peer)
        self.enterContext(patch.dict(os.environ, {"BOB": binary}))

    def test_cross_client(self):
        python = scenario()
        self.assertEqual(python["revisions"], [0, 1, 1, 2, 3, 4, 5, 5, 5, 6])
        self.assertEqual(python["volumes"], [8, 64, 8, 64, 8, 27, 8])
        self.assertNotEqual(*python["bytes"])
        node = shutil.which("node")
        if node:
            result = subprocess.run([node, HERE / "test_sdk.mjs", "--scenario"], timeout=15,
                                    text=True, stdout=subprocess.PIPE, check=True)
            self.assertEqual(python, json.loads(result.stdout))

    def test_oneshot(self):
        self.assertIn("box", spec())
        report, data = evaluate("p=box(1)", "stl")
        self.assertEqual(report["parts"]["p"]["tris"], 12)
        self.assertEqual(len(data), 684)

    @unittest.skipUnless(NATIVE, "requires a native Bob with session support")
    def test_native_exports_match_cli(self):
        script = "plate = box(25, 10, 2)"
        with TemporaryDirectory() as directory, Session() as session:
            path = Path(directory) / "plate.pipe"
            path.write_text(script, encoding="utf-8")
            for extension in FORMATS:
                with self.subTest(extension=extension):
                    target = path.with_suffix("." + extension)
                    result = subprocess.run(
                        [executable(), "eval", "--full", "--json", "--out", str(target), str(path)],
                        capture_output=True, timeout=10, check=True,
                    )
                    report, data = session.export(extension, script=script, part="plate")
                    self.assertEqual(report["parts"], json.loads(result.stdout)["parts"])
                    self.assertEqual(data, target.read_bytes())

    @unittest.skipIf(NATIVE, "controlled peer only")
    def test_startup_and_cleanup(self):
        with patch.dict(os.environ, {"BOB_PEER_MODE": "bad-start"}):
            with self.assertRaises(BobError):
                Session(timeout=1)

    @unittest.skipIf(NATIVE, "controlled peer only")
    def test_invalid_transport(self):
        for script, error in (("malformed", "reply"), ("oversized", "16 MiB"), ("wait", "timed out")):
            with self.subTest(script=script), Session(timeout=0.5) as session:
                with self.assertRaisesRegex(BobError, error):
                    session.request("query", script=script)
                with self.assertRaisesRegex(BobError, "closed"):
                    session.request("inspect")

    @unittest.skipIf(NATIVE, "controlled peer only")
    def test_timeout_includes_writing_to_child(self):
        with patch.dict(os.environ, {"BOB_PEER_MODE": "no-read"}), Session(timeout=0.5) as session:
            started = time.monotonic()
            with self.assertRaises(BobTimeoutError):
                session.request("eval", script="x" * (1024 * 1024))
            self.assertLess(time.monotonic() - started, 2)

    @unittest.skipIf(NATIVE, "controlled peer only")
    def test_close_cancels_and_cleans_up(self):
        with TemporaryDirectory() as directory:
            marker = Path(directory) / "cwd"
            with patch.dict(os.environ, {"BOB_PEER_PATHFILE": str(marker)}), Session(timeout=10) as session:
                errors = []

                def wait():
                    try:
                        session.request("eval", script="wait")
                    except BobError as exc:
                        errors.append(exc)

                thread = Thread(target=wait)
                thread.start()
                time.sleep(0.05)
                work = Path(marker.read_text(encoding="utf-8"))
                session.close()
                thread.join(timeout=2)
                self.assertFalse(thread.is_alive())
                self.assertEqual(len(errors), 1)
                self.assertFalse(work.exists())


if __name__ == "__main__":
    unittest.main()
