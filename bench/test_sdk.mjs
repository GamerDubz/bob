import { strict as assert } from "node:assert";
import { createHash } from "node:crypto";
import { chmod, copyFile, mkdtemp, readFile, rm, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { after, test } from "node:test";
import { BobTimeoutError, evaluate, openSession } from "../tools/bob.mjs";

const peer = fileURLToPath(new URL("./fixtures/session_peer.py", import.meta.url));
const controlled = !process.env.BOB && process.platform !== "win32";
let executable = process.env.BOB;
if (controlled) {
  const work = await mkdtemp(join(tmpdir(), "bob-sdk-peer-"));
  after(() => rm(work, { recursive: true, force: true }));
  executable = join(work, "session_peer.py");
  await copyFile(peer, executable);
  await chmod(executable, 0o700);
}
const available = !!executable;

async function scenario() {
  const session = await openSession({ executable, unit: "mm" });
  try {
    const zero = await session.inspect();
    await session.eval("p=box(2)");
    await session.checkpoint("first");
    let revisionOnError;
    await assert.rejects(session.eval("p=missing()"), error => {
      revisionOnError = error.revision;
      return /unknown function/.test(error.message);
    });
    const [a, b] = await Promise.all([
      session.export("stl", { revision: 1 }),
      session.export("stl", { script: "p=box(4)" }),
    ]);
    assert.equal(a.data.readUInt32LE(80), 12);
    assert.equal(b.data.readUInt32LE(80), 12);
    const [stale, next] = await Promise.allSettled([
      session.export("stl", { revision: 1 }),
      session.inspect(),
    ]);
    assert.equal(stale.status, "rejected");
    assert.equal(stale.reason.revision, 2);
    assert.match(stale.reason.message, /stale revision/);
    assert.equal(next.status, "fulfilled");
    assert.equal(next.value.revision, 2);
    const undo = await session.undo();
    const redo = await session.redo();
    const rollback = await session.rollback();
    const query = await session.query("q=box(3)");
    const inspected = await session.inspect();
    assert.equal(inspected.parts.q, undefined);
    const reset = await session.reset();
    assert.deepEqual(reset.parts, {});
    return {
      revisions: [zero.revision, revisionOnError, a.report.revision, b.report.revision, undo.revision, redo.revision,
                  rollback.revision, query.revision, inspected.revision, reset.revision],
      volumes: [a.report.parts.p.volume, b.report.parts.p.volume, undo.parts.p.volume,
                redo.parts.p.volume, rollback.parts.p.volume,
                query.parts.q.volume, inspected.parts.p.volume],
      bytes: [a.data, b.data].map(data => createHash("sha256").update(data).digest("hex")),
    };
  } finally {
    await session.close();
  }
}

if (process.argv.includes("--scenario")) {
  console.log(JSON.stringify(await scenario()));
} else {
  test("concurrent edits own their ordered output and preserve server revisions", { skip: !available }, async () => {
    const result = await scenario();
    assert.deepEqual(result.revisions, [0, 1, 1, 2, 3, 4, 5, 5, 5, 6]);
    assert.deepEqual(result.volumes, [8, 64, 8, 64, 8, 27, 8]);
    assert.notEqual(...result.bytes);
  });

  test("one-shot output and missing executable", { skip: !available }, async () => {
    const { report, data } = await evaluate("p=box(1)", "stl", { executable });
    assert.equal(report.parts.p.tris, 12);
    assert.equal(data.length, 684);
    await assert.rejects(openSession({ executable: "bob-sdk-no-such-executable" }), /ENOENT/);
  });

  test("accepts a fragmented CRLF reply", { skip: !controlled }, async () => {
    const session = await openSession({ executable });
    try {
      assert.equal((await session.query("fragmented")).revision, 0);
    } finally {
      await session.close();
    }
  });

  for (const [script, error] of [["malformed", /reply/], ["oversized", /16 MiB/], ["wait", /timed out/]]) {
    test(`invalid transport (${script}) terminates session`, { skip: !controlled }, async () => {
      const session = await openSession({ executable, timeout: 1000 });
      try {
        await assert.rejects(session.query(script), error);
        await assert.rejects(session.inspect());
      } finally {
        await session.close();
      }
    });
  }

  test("timeout includes writing to child", { skip: !controlled }, async () => {
    process.env.BOB_PEER_MODE = "no-read";
    let session;
    try {
      session = await openSession({ executable, timeout: 500 });
      const started = performance.now();
      await assert.rejects(session.eval("x".repeat(1024 * 1024)), BobTimeoutError);
      assert.ok(performance.now() - started < 2000);
    } finally {
      delete process.env.BOB_PEER_MODE;
      await session?.close();
    }
  });

  test("aborting reaps the child and removes its workspace", { skip: !controlled }, async () => {
    const directory = await mkdtemp(join(tmpdir(), "bob-sdk-test-"));
    const marker = join(directory, "cwd");
    process.env.BOB_PEER_PATHFILE = marker;
    const controller = new AbortController();
    let session;
    try {
      session = await openSession({ executable, signal: controller.signal });
      const work = await readFile(marker, "utf8");
      const request = assert.rejects(session.eval("wait"), /aborted/);
      controller.abort();
      await request;
      await session.close();
      await assert.rejects(stat(work), /ENOENT/);
    } finally {
      delete process.env.BOB_PEER_PATHFILE;
      await session?.close();
      await rm(directory, { recursive: true, force: true });
    }
  });

  test("close cancels both running and queued requests", { skip: !controlled }, async () => {
    const session = await openSession({ executable, timeout: 10000 });
    const active = session.eval("wait");
    const queued = session.inspect();
    const results = Promise.allSettled([active, queued]);
    await new Promise(resolve => setTimeout(resolve, 50));
    const started = performance.now();
    await session.close();
    assert.ok(performance.now() - started < 2000);
    assert.deepEqual((await results).map(item => item.status), ["rejected", "rejected"]);
    await assert.rejects(session.inspect(), /closed/);
  });
}
