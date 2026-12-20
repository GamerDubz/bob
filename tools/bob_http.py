"""Optional loopback-only JSON API for trusted local modeling clients."""
import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from threading import BoundedSemaphore

from bob_client import BobError, BobTimeoutError, BobTransportError, FORMATS, Session, spec

BODY_LIMIT = 4 * 1024 * 1024
LINE_LIMIT = 16 * 1024


def execute(body):
    if not isinstance(body, dict) or body.keys() - {"script", "format", "unit", "part"}:
        raise ValueError("Expected script, optional format, unit and part")
    script = body.get("script")
    if not isinstance(script, str) or not script.strip():
        raise ValueError("Missing script")
    unit = body.get("unit", "m")
    if unit not in ("m", "mm", "cm", "um", "ft", "in"):
        raise ValueError("Invalid unit")
    extension = body.get("format")
    if extension is not None and extension not in FORMATS:
        raise ValueError("Invalid output format")
    if "part" in body and (extension is None or not isinstance(body["part"], str)):
        raise ValueError("Expected a part name and export format")
    with Session(unit=unit) as session:
        if extension is None:
            return session.request("eval", script=script)
        fields = {"part": body["part"]} if "part" in body else {}
        report, output = session.export(extension, script=script, **fields)
        report["format"] = extension
        report["data"] = base64.b64encode(output).decode("ascii")
        return report


def reject_nonfinite(value):
    raise ValueError(f"Invalid JSON number {value}")


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_request(self, code="-", size="-"):
        self.log_message("status %s", code)

    def reply(self, status, result):
        payload = json.dumps(result, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Connection", "close")
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def reject(self, status, message, revision=None):
        result = {"ok": False, "error": message}
        if revision is not None:
            result["revision"] = revision
        self.reply(status, result)

    def parse_request(self):
        if len(self.raw_requestline) > LINE_LIMIT:
            self.requestline = ""
            self.request_version = "HTTP/1.0"
            self.command = None
            self.reject(414, "Request line too long")
            return False
        if not super().parse_request():
            return False
        if any(len(k) + len(v) > LINE_LIMIT for k, v in self.headers.items()):
            self.reject(431, "Header too long")
            return False
        port = self.server.server_port
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}") or "Origin" in self.headers:
            self.reject(403, "Only local clients are accepted")
            return False
        return True

    def do_GET(self):
        if self.path == "/health":
            self.reply(200, {"ok": True})
        elif self.path == "/spec":
            try:
                self.reply(200, {"ok": True, "spec": spec()})
            except BobTimeoutError:
                self.reject(504, "Bob timed out")
            except (BobError, OSError):
                self.reject(503, "Bob is unavailable")
        else:
            self.reject(404, "Unknown endpoint")

    def do_POST(self):
        if self.path != "/eval":
            return self.reject(404, "Unknown endpoint")
        if ("Transfer-Encoding" in self.headers or self.headers.get_content_type() != "application/json"
                or self.headers.get("Content-Encoding", "identity").lower() != "identity"):
            return self.reject(415, "Expected uncompressed JSON with Content-Length")
        sizes = self.headers.get_all("Content-Length", [])
        if len(sizes) != 1 or not re.fullmatch("[0-9]{1,10}", sizes[0]):
            return self.reject(400, "Invalid Content-Length")
        length = int(sizes[0])
        if length > BODY_LIMIT:
            return self.reject(413, "Request exceeds 4 MiB")
        try:
            data = self.rfile.read(length)
            if len(data) != length:
                return self.reject(400, "Truncated body")
            report = execute(json.loads(data, parse_constant=reject_nonfinite))
        except (ValueError, RecursionError):
            return self.reject(400, "Invalid JSON or request parameters")
        except BobTimeoutError:
            return self.reject(504, "Bob timed out")
        except BobTransportError:
            return self.reject(503, "Bob is unavailable")
        except BobError as exc:
            return self.reject(422, str(exc), exc.revision)
        except TimeoutError:
            return self.reject(408, "Request timed out")
        except OSError:
            return self.reject(503, "Local worker unavailable")
        self.reply(200, report)


class Server(ThreadingHTTPServer):
    request_queue_size = 8

    def __init__(self, port=0, workers=2):
        self._slots = BoundedSemaphore(workers)
        super().__init__(("127.0.0.1", port), Handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            body = b'{"ok":false,"error":"All workers are busy"}'
            response = (
                b"HTTP/1.0 503 Service Unavailable\r\nConnection: close\r\n"
                b"Content-Type: application/json\r\nCache-Control: no-store\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
            )
            try:
                request.settimeout(0.25)
                request.sendall(response)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8181)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=2)
    options = parser.parse_args()
    with Server(options.port, options.workers) as server:
        print(f"Bob listening on 127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
