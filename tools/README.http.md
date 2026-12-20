# Local Bob HTTP API

From a source checkout with Python 3.10+ and a Bob binary supporting `bob session`:

```sh
BOB=/path/to/bob python3 tools/bob_http.py
curl --json '{"script":"part=box(2,2,2)","format":"stl"}' http://127.0.0.1:8181/eval
```

- `GET /health`: listener liveness; does not start a modeling worker.
- `GET /spec`: installed Bob binary's language reference.
- `POST /eval`: script and optional `unit`, `format` (`glb`, `obj`, or `stl`), and `part`
  when exporting. Returns a measurement report and, for exports, a base64 `data` field.

Each evaluation starts an isolated scene and discards it when the request finishes. Modeling
does not load filesystem inputs, and callers cannot supply paths or uploaded assets. The API
accepts at most 4 MiB of JSON per request and defaults to two simultaneous requests. Invalid
input is 400, a rejected model is 422, a busy or unavailable worker is 503, and a Bob timeout is
504. A disconnected client does not cancel an operation already in progress.

This is for trusted command-line clients on the same machine. It binds to IPv4 loopback and
rejects browser Origin requests. Do not proxy it to other machines or use it as a hosted service.
No file-based MCP settings are changed.

```sh
python3 tools/test_bob_http.py
BOB_SESSION_TEST=/path/to/bob python3 tools/test_bob_http.py   # additionally checks native evaluation
```
