"""Session-mode stdio contract checks; use BOB_SESSION_TEST for an actual session build."""
import base64
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import struct
import unittest

from test_mcp import Client, ROOT, body, load_server
from threading import Event
from unittest.mock import patch

PEER = Path(ROOT) / "bench" / "fixtures" / "session_peer.py"
NATIVE = os.getenv("BOB_SESSION_TEST")
TOOLS = ["bob_eval", "bob_inspect", "bob_history", "bob_export"]


class SessionMcpTest(unittest.TestCase):
    def client(self):
        if os.name == "nt" and not NATIVE:
            self.skipTest("controlled peer needs a POSIX launcher")
        binary = NATIVE
        if not binary:
            work = TemporaryDirectory()
            self.addCleanup(work.cleanup)
            peer = Path(work.name) / PEER.name
            shutil.copyfile(PEER, peer)
            peer.chmod(0o700)
            binary = str(peer)
        client = Client({"BOB": binary}, server_args=["--session"])
        self.addCleanup(client.close)
        return client

    def script(self, name, length):
        dims = f"{length},{length},{length}" if NATIVE else str(length)
        return f"{name}=box({dims})"

    def report(self, response):
        self.assertIn("result", response, response)
        return json.loads(body(response).splitlines()[0])

    def test_cancel_queued_edit_keeps_running_scene(self):
        server = load_server()
        active, release = Event(), Event()
        calls, messages = [], []

        class Adapter:
            TOOLS = {"bob_eval": {"name": "bob_eval"}}

            @staticmethod
            def validate(name, fields):
                assert name == "bob_eval"

            @staticmethod
            def call(session, name, fields):
                calls.append(fields["script"])
                if len(calls) == 1:
                    active.set()
                    assert release.wait(4)
                return [], False

        def edit(req_id, script):
            server.handle({"jsonrpc": "2.0", "id": req_id, "method": "tools/call",
                           "params": {"name": "bob_eval", "arguments": {"script": script}}}, service)

        service = server.SessionDispatch(None, Adapter())
        done = Event()

        def send(message):
            messages.append(message)
            if message["id"] == 3:
                done.set()

        with patch.object(server, "send", send):
            edit(1, self.script("a", 1))
            self.assertTrue(active.wait(4))
            try:
                edit(2, self.script("b", 1))
                server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled",
                               "params": {"requestId": 2}}, service)
                edit(3, self.script("c", 1))
            finally:
                release.set()
            self.assertTrue(done.wait(4))
        self.assertEqual(calls, [self.script("a", 1), self.script("c", 1)])
        self.assertEqual([r["id"] for r in messages], [1, 3])

    def test_source_mode_lists_only_implemented_tools_and_formats(self):
        c = self.client()
        tools = c.request("tools/list", timeout=4)["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], TOOLS)
        self.assertEqual(tools[-1]["inputSchema"]["properties"]["format"]["enum"], ["glb", "obj", "stl"])
        bad = c.call("bob_export", {"format": "3mf"}, timeout=4)
        self.assertEqual(bad["error"]["code"], -32602)
        bad = c.call("bob_eval", {"script": self.script("a", 2), "revision": True}, timeout=4)
        self.assertEqual(bad["error"]["code"], -32602)
        self.assertEqual(self.report(c.call("bob_inspect", {}, timeout=4))["revision"], 0)

    def test_ordered_edits_export_history_and_isolation(self):
        one, two = self.client(), self.client()
        for seq, name in enumerate(("a", "b")):
            one.send({"jsonrpc": "2.0", "method": "tools/call", "id": 100 + seq,
                      "params": {"name": "bob_eval",
                                 "arguments": {"script": self.script(name, 2), "revision": seq}}})
        for seq in range(2):
            message = one.q.get(timeout=4)
            self.assertEqual(message["id"], 100 + seq)
            self.assertEqual(self.report(message)["revision"], seq + 1)
        self.assertEqual(self.report(two.call("bob_inspect", {}, timeout=4))["parts"], {})
        query = self.report(one.call("bob_eval", {"script": self.script("c", 1), "query": True}, timeout=4))
        self.assertEqual(query["revision"], 2)
        self.assertIn("c", query["parts"])
        stale = one.call("bob_eval", {"script": self.script("c", 1), "revision": 0}, timeout=4)
        self.assertTrue(stale["result"]["isError"], stale)
        self.assertEqual(self.report(stale)["revision"], 2)
        inspected = self.report(one.call("bob_inspect", {}, timeout=4))
        self.assertEqual(set(inspected["parts"]), {"a", "b"})
        self.assertAlmostEqual(inspected["parts"]["a"]["volume"], 8)
        exported = one.call("bob_export", {"format": "stl", "part": "a"}, timeout=4)
        resource = exported["result"]["content"][1]["resource"]
        self.assertEqual(resource["uri"], "bob:///output.stl")
        data = base64.b64decode(resource["blob"], validate=True)
        facets, = struct.unpack_from("<I", data, 80)
        self.assertEqual(facets, 12)
        self.assertEqual(len(data), 84 + facets * 50)
        self.assertEqual(self.report(one.call("bob_history", {"action": "undo", "revision": 2},
                                              timeout=4))["revision"], 3)
        redone = self.report(one.call("bob_history", {"action": "redo", "revision": 3}, timeout=4))
        self.assertEqual(redone["revision"], 4)
        self.assertEqual(set(redone["parts"]), {"a", "b"})


if __name__ == "__main__":
    unittest.main()
