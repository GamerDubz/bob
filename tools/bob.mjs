/** Node 20+ client for Bob's native JSON-lines session. */
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { TextDecoder } from "node:util";

const formats = ["glb", "obj", "stl"];
const maxRequest = 4 * 1024 * 1024;
const maxReply = 16 * 1024 * 1024;
const utf8 = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });

export class BobError extends Error {
  constructor(message, revision) {
    super(message);
    this.name = new.target.name;
    this.revision = revision;
  }
}

export class BobTransportError extends BobError {}
export class BobTimeoutError extends BobTransportError {}

function parseReply(bytes) {
  const reply = JSON.parse(utf8.decode(bytes));
  if (!reply || typeof reply.ok !== "boolean" || !Number.isSafeInteger(reply.revision) || reply.revision < 0) {
    throw new Error("Invalid reply status or revision");
  }
  if (!reply.ok) {
    if (typeof reply.error !== "string") throw new Error("Invalid reply error");
  } else if (!reply.parts || typeof reply.parts !== "object" || Array.isArray(reply.parts) ||
             typeof reply.unit !== "string" || !Number.isSafeInteger(reply.instances) || reply.instances < 0 ||
             !Array.isArray(reply.used) || !Array.isArray(reply.log) ||
             typeof reply.export_current !== "boolean" || typeof reply.preview_current !== "boolean") {
    throw new Error("Invalid reply report");
  }
  return reply;
}

export async function openSession({
  executable = process.env.BOB ?? "bob",
  unit = "m",
  timeout = 30000,
  signal,
} = {}) {
  if (!Number.isInteger(timeout) || timeout < 1 || timeout > 2147483647) throw new RangeError("Invalid timeout");
  if (signal?.aborted) throw new BobTransportError("Bob session aborted");
  const binary = /[\\/]/.test(executable) ? resolve(executable) : executable;
  const args = [
    "session", "--no-fs", "--unit", unit,
    ...formats.flatMap(format => ["--out", "output." + format]),
  ];
  const cwd = await mkdtemp(join(tmpdir(), "bob-"));
  let child;
  try {
    if (signal?.aborted) throw new BobTransportError("Bob session aborted");
    child = spawn(binary, args, { cwd, stdio: ["pipe", "pipe", "inherit"], windowsHide: true });
  } catch (error) {
    await rm(cwd, { recursive: true, force: true });
    throw error;
  }
  const exited = new Promise(resolve => child.once("close", resolve));
  let failure;
  let pending;
  let tail = Promise.resolve();
  let closing;
  let chunks = [];
  let length = 0;

  function close(error = new BobTransportError("Bob session is closed")) {
    if (!closing) {
      failure = error;
      pending?.reject(error);
      signal?.removeEventListener("abort", abort);
      child.stdin.destroy();
      child.kill("SIGKILL");
      // Wait for any in-flight file read before deleting its private directory.
      closing = Promise.all([exited, tail]).then(() => rm(cwd, { recursive: true, force: true }));
      // Unexpected child exits have no caller awaiting close().
      closing.catch(() => {});
    }
    return closing;
  }

  const abort = () => { close(new BobTransportError("Bob session aborted")); };
  const fail = error => { close(new BobTransportError(`Bob session stopped: ${error.message}`)); };
  child.on("error", fail);
  child.stdin.on("error", fail);
  child.stdout.on("error", fail);
  child.on("close", (code, term) => { close(new BobTransportError(`Bob session closed (${term ?? code})`)); });
  if (signal?.aborted) abort();
  else signal?.addEventListener("abort", abort, { once: true });
  child.stdout.on("data", chunk => {
    if (closing) return;
    try {
      if (!pending) throw new Error("Unsolicited session reply");
      const newline = chunk.indexOf(10);
      const end = newline === -1 ? chunk.length : newline;
      length += end;
      if (length > maxReply) throw new Error("Session reply exceeded 16 MiB");
      if (end) chunks.push(chunk.subarray(0, end));
      if (newline === -1) return;
      if (newline + 1 !== chunk.length) throw new Error("Unexpected extra session reply");
      const result = parseReply(chunks.length === 1 ? chunks[0] : Buffer.concat(chunks, length));
      chunks = [];
      length = 0;
      const waiter = pending;
      pending = undefined;
      if (result.ok) waiter.resolve(result);
      else waiter.reject(new BobError(result.error, result.revision));
    } catch (error) {
      fail(error);
    }
  });

  function run(fields, extension) {
    if (closing) return Promise.reject(failure);
    const operation = tail.then(async () => {
      if (failure) throw failure;
      const payload = JSON.stringify(fields);
      if (Buffer.byteLength(payload) > maxRequest) throw new RangeError("Request exceeds 4 MiB");
      const timer = setTimeout(() => { close(new BobTimeoutError("Bob request timed out")); }, timeout);
      let report;
      try {
        report = await new Promise((resolve, reject) => {
          pending = { resolve, reject };
          child.stdin.write(payload + "\n");
        });
      } finally {
        clearTimeout(timer);
        pending = undefined;
      }
      if (!extension) return report;
      try {
        const data = await readFile(join(cwd, "output." + extension));
        return { report, data };
      } catch (error) {
        fail(error);
        throw failure;
      }
    });
    // An ordinary rejected edit doesn't invalidate the child or queued requests.
    tail = operation.then(() => undefined, () => undefined);
    return operation;
  }

  const session = {
    eval: (script, options) => run({ ...options, op: "eval", script }),
    query: (script, options) => run({ ...options, op: "query", script }),
    inspect: () => run({ op: "inspect" }),
    lint: () => run({ op: "lint" }),
    checkpoint: name => run({ op: "checkpoint", name }),
    rollback: name => run({ op: "rollback", name }),
    undo: () => run({ op: "undo" }),
    redo: () => run({ op: "redo" }),
    reset: () => run({ op: "reset" }),
    async export(format, options = {}) {
      if (!formats.includes(format)) throw new RangeError("Unknown output format");
      const op = options.script === undefined ? "export" : "eval";
      return run({ ...options, op, out: "output." + format }, format);
    },
    close: () => close(),
  };
  try {
    await session.inspect();
    return session;
  } catch (error) {
    await session.close();
    throw error;
  }
}

export async function evaluate(script, format, options) {
  const session = await openSession(options);
  try {
    return format ? await session.export(format, { script }) : await session.eval(script);
  } finally {
    await session.close();
  }
}
