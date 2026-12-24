# Local Python and Node.js SDKs

These source-only clients start a local Bob executable that supports
[`bob session`](SESSION.md). They use the standard library and do not need an
HTTP server. Set `BOB` to the absolute path of that executable, or put it on
`PATH`. The Node client also accepts an explicit `executable` option.

Python 3.11 or newer, from the repository root:

```sh
PYTHONPATH=tools python3 - <<'PY'
from pathlib import Path
from bob_client import Session

with Session(unit="mm") as bob:
    report = bob.request("eval", script="plate = box(25, 10, 2)")
    bob.request("checkpoint", name="first")
    _, mesh = bob.export("stl", part="plate", revision=report["revision"])
    Path("plate.stl").write_bytes(mesh)
PY
```

Node.js 20 or newer, in an ES module at the repository root:

```js
import { writeFile } from "node:fs/promises";
import { openSession } from "./tools/bob.mjs";

const bob = await openSession({ unit: "mm" });
try {
  const report = await bob.eval("plate = box(25, 10, 2)");
  await bob.checkpoint("first");
  const mesh = await bob.export("stl", { part: "plate", revision: report.revision });
  await writeFile("plate.stl", mesh.data);
} finally {
  await bob.close();
}
```

Each client serializes requests on a single child and reads each export
before the next edit can overwrite it. An evaluator error includes the
server revision and does not discard the session. A transport failure or
timeout terminates the session; reopen it before submitting more work.
Timeouts are in seconds in Python and milliseconds in Node. Exports are
GLB, OBJ or STL, in model coordinates; the unit label is not a conversion.
This interface does not load assets or create rendered previews.

To run the client tests against real Bob:

```sh
BOB=/path/to/bob python3 bench/test_sdk.py
BOB=/path/to/bob node --test bench/test_sdk.mjs
```

Without `BOB`, these suites instead run against a controlled stdio peer
to exercise malformed replies, deadlines and cleanup. The ES module also
has a TypeScript declaration next to it (`tools/bob.d.mts`).
