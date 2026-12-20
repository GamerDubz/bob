"""Synchronous JSON-lines client for a Bob executable with session support."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from typing import BinaryIO

FORMATS = ("glb", "obj", "stl")
_MAX_REQUEST = 4 * 1024 * 1024
_MAX_REPLY = 16 * 1024 * 1024


class BobError(RuntimeError):
    """A session error. A rejected edit or export includes the unchanged revision."""

    def __init__(self, message: str, revision: int | None = None):
        super().__init__(message)
        self.revision = revision


class BobTransportError(BobError):
    """Bob could not start, or the session ended without a valid reply."""


class BobTimeoutError(BobTransportError):
    """The child was terminated rather than leaving a timed-out operation running."""


def executable() -> str:
    path = shutil.which(os.environ.get("BOB", "bob"))
    if not path:
        raise BobTransportError("Install bob on PATH or set BOB to the executable path")
    return str(Path(path).resolve())


def spec(topic: str = "") -> str:
    try:
        result = subprocess.run([executable(), "spec", *([topic] if topic else [])],
                                capture_output=True, timeout=10, encoding="utf-8")
    except subprocess.TimeoutExpired as exc:
        raise BobTimeoutError("Bob spec timed out") from exc
    except (OSError, UnicodeError) as exc:
        raise BobTransportError(f"Bob spec failed: {exc}") from exc
    if result.returncode:
        raise BobError(result.stderr.strip() or f"Bob spec exited with code {result.returncode}")
    return result.stdout


def _exchange_worker(stdin: BinaryIO, stdout: BinaryIO, requests: Queue, replies: Queue) -> None:
    # Putting both the pipe write and read here makes the same deadline cover a
    # child that has stopped reading stdin and a child that never replies.
    try:
        while (request := requests.get()) is not None:
            stdin.write(request)
            stdin.flush()
            line = stdout.readline(_MAX_REPLY + 2)
            if len(line) > _MAX_REPLY + 1:
                raise BobTransportError("Session reply exceeded 16 MiB")
            if not line.endswith(b"\n"):
                raise BobTransportError("Bob closed the session without a complete reply")
            replies.put(line)
    except (OSError, BobTransportError) as exc:
        replies.put(exc)


def _invalid_number(value: str) -> None:
    raise ValueError(f"Invalid JSON number {value}")


def _parse_reply(line: bytes) -> dict:
    result = json.loads(line.decode("utf-8"), parse_constant=_invalid_number)
    if (not isinstance(result, dict) or not isinstance(result.get("ok"), bool)
            or type(result.get("revision")) is not int or not 0 <= result["revision"] <= (1 << 53) - 1):
        raise ValueError("Invalid reply status or revision")
    if not result["ok"]:
        if not isinstance(result.get("error"), str):
            raise ValueError("Invalid reply error")
    elif (not isinstance(result.get("parts"), dict) or not isinstance(result.get("unit"), str)
          or type(result.get("instances")) is not int or not 0 <= result["instances"] <= (1 << 53) - 1
          or any(not isinstance(result.get(key), list) for key in ("used", "log"))
          or any(not isinstance(result.get(key), bool) for key in ("export_current", "preview_current"))):
        raise ValueError("Invalid reply report")
    return result


class Session:
    """Requests serialize on one child. Closing cancels active and queued requests."""

    def __init__(self, *, unit: str = "m", timeout: float = 30):
        binary = executable()
        if not math.isfinite(timeout) or not 0 < timeout <= 2147483.647:
            raise ValueError("Expected a positive timeout of at most 2147483.647 seconds")
        self._timeout = timeout
        self._lock = Lock()
        self._shutdown = Lock()
        self._files = Lock()
        self._requests: Queue[bytes | None] = Queue()
        self._replies: Queue[bytes | Exception] = Queue()
        self._work = TemporaryDirectory(prefix="bob-")
        self._closed = False
        try:
            self._directory = Path(self._work.name)
            args = [binary, "session", "--no-fs", "--unit", unit]
            for extension in FORMATS:
                args.extend(["--out", "output." + extension])
            self._proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          cwd=self._directory)
        except OSError as exc:
            self._work.cleanup()
            raise BobTransportError(f"Could not start Bob: {exc}") from exc
        except BaseException:
            self._work.cleanup()
            raise
        self._worker = Thread(target=_exchange_worker,
                              args=(self._proc.stdin, self._proc.stdout, self._requests, self._replies),
                              daemon=True)
        self._worker.start()
        try:
            self.request("inspect")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        with self._shutdown:
            if self._closed:
                return
            self._closed = True
            self._replies.put(BobTransportError("Session is closed"))
            self._requests.put(None)
            if self._proc.poll() is None:
                self._proc.kill()
            self._proc.wait()
            self._worker.join()
            self._proc.stdout.close()
            self._proc.stdin.close()
            with self._files:
                self._work.cleanup()

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _exchange(self, request: dict) -> dict:
        if self._closed:
            raise BobTransportError("Session is closed")
        data = json.dumps(request, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(data) > _MAX_REQUEST:
            raise ValueError("Request exceeds 4 MiB")
        self._requests.put(data + b"\n")
        try:
            line = self._replies.get(timeout=self._timeout)
            if isinstance(line, Exception):
                raise line
            if self._closed:
                raise BobTransportError("Session is closed")
            result = _parse_reply(line)
        except Empty as exc:
            self.close()
            raise BobTimeoutError("Session timed out and was terminated") from exc
        except (OSError, BobTransportError, ValueError, RecursionError) as exc:
            self.close()
            if isinstance(exc, BobTransportError):
                raise
            raise BobTransportError(f"Invalid or incomplete session reply: {exc}") from exc
        if not result["ok"]:
            raise BobError(result["error"], result["revision"])
        return result

    def request(self, op: str, **fields: object) -> dict:
        with self._lock:
            return self._exchange(dict(op=op, **fields))

    def export(self, extension: str, *, script: str | None = None, **fields: object) -> tuple[dict, bytes]:
        if extension not in FORMATS:
            raise ValueError(f"Expected one of {FORMATS}")
        name = "output." + extension
        request = dict(op="export", out=name, **fields)
        if script is not None:
            request.update(op="eval", script=script)
        with self._lock:
            report = self._exchange(request)
            try:
                with self._files:
                    if self._closed:
                        raise BobTransportError("Session is closed")
                    return report, (self._directory / name).read_bytes()
            except OSError as exc:
                self.close()
                raise BobTransportError(f"Could not read Bob's export: {exc}") from exc


def evaluate(script: str, extension: str | None = None, **options: object) -> tuple[dict, bytes]:
    with Session(**options) as session:
        if extension is None:
            return session.request("eval", script=script), b""
        return session.export(extension, script=script)
