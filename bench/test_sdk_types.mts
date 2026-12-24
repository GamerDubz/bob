import { BobError, BobTimeoutError, BobTransportError, evaluate, openSession } from "../tools/bob.mjs";

const controller = new AbortController();
const session = await openSession({ unit: "mm", signal: controller.signal });
const report = await session.eval("p=box(1)", { revision: 0 });
const revision: number = report.revision;
const { data } = await session.export("stl", { revision });
const bytes: Uint8Array = data;
const reportOnly = await evaluate("p=box(1)");
const volume: number | null = reportOnly.parts.p.volume;
const output: Uint8Array = (await evaluate("p=box(1)", "glb")).data;
// @ts-expect-error Optional CAD output is not supported by the core SDK.
session.export("step");
// @ts-expect-error Revisions are numeric and cannot be strings.
session.eval("p=box(1)", { revision: "0" });
// @ts-expect-error The core protocol does not support parameter overrides.
session.eval("p=box(width)", { params: { width: 1 } });
// @ts-expect-error The no-format overload returns a report, not an asset.
reportOnly.data;
try {
  await session.query("q=box(2)");
} catch (error) {
  if (error instanceof BobError) {
    const current: number | undefined = error.revision;
    void current;
  }
  if (error instanceof BobTimeoutError) {
    const transport: BobTransportError = error;
    void transport;
  }
}
await session.close();
void [bytes, volume, output];
