"""Tool definitions for the optional MCP session adapter."""
import base64
import json

from bob_client import BobError, FORMATS, spec

TEXT = {"type": "string"}
REVISION = {"type": "integer", "minimum": 0, "maximum": (1 << 32) - 1}
TOOLS = {}


def register(name, description, properties, required=()):
    TOOLS[name] = {
        "name": name, "description": description,
        "inputSchema": {"type": "object", "properties": properties,
                        "required": list(required), "additionalProperties": False},
    }


register("bob_eval", "Edit the current scene. Use query=true to discard the edits.",
         {"script": TEXT, "revision": REVISION, "query": {"type": "boolean"}}, ("script",))
register("bob_inspect", "Read scene measurements, run lint, or get language help.",
         {"mode": {"type": "string", "enum": ["inspect", "lint", "spec"]}})
register("bob_history", "Save a checkpoint, roll back, undo, redo, or reset the current scene.",
         {"action": {"type": "string", "enum": ["checkpoint", "rollback", "undo", "redo", "reset"]},
          "name": TEXT, "revision": REVISION}, ("action",))
register("bob_export", "Return a mesh. An optional script edits and exports in one operation.",
         {"format": {"type": "string", "enum": list(FORMATS)}, "script": TEXT,
          "part": TEXT, "revision": REVISION}, ("format",))


def validate(name, fields):
    if not isinstance(name, str) or name not in TOOLS or not isinstance(fields, dict):
        raise ValueError("Unknown tool or invalid arguments")
    schema = TOOLS[name]["inputSchema"]
    for key in schema["required"]:
        if key not in fields:
            raise ValueError(f"Missing {key}")
    types = {"string": str, "integer": int, "boolean": bool}
    for key, value in fields.items():
        rule = schema["properties"].get(key)
        if rule is None or type(value) is not types[rule["type"]]:
            raise ValueError(f"Invalid argument {key}")
        if "enum" in rule and value not in rule["enum"]:
            raise ValueError(f"Unsupported {key}")
        if ("minimum" in rule and value < rule["minimum"]
                or "maximum" in rule and value > rule["maximum"]):
            raise ValueError(f"Invalid {key}")
    if name == "bob_history" and fields["action"] == "checkpoint" and not fields.get("name"):
        raise ValueError("Missing checkpoint name")
    if name == "bob_history" and "name" in fields and fields["action"] not in ("checkpoint", "rollback"):
        raise ValueError("Only checkpoint and rollback take a name")


def call(session, name, fields):
    """Run one validated operation. Transport errors carry no scene revision."""
    fields = fields.copy()
    content = []
    try:
        if name == "bob_eval":
            report = session.request("query" if fields.pop("query", False) else "eval", **fields)
        elif name == "bob_history":
            report = session.request(fields.pop("action"), **fields)
        elif name == "bob_inspect":
            mode = fields.get("mode", "inspect")
            if mode == "spec":
                return [{"type": "text", "text": spec()}], False
            report = session.request(mode)
        else:
            extension = fields.pop("format")
            report, data = session.export(extension, **fields)
            content.append({"type": "resource", "resource": {
                "uri": "bob:///output." + extension, "blob": base64.b64encode(data).decode("ascii"),
            }})
    except BobError as exc:
        report = {"ok": False, "error": str(exc)}
        if exc.revision is not None:
            report["revision"] = exc.revision
        return [{"type": "text", "text": json.dumps(report)}], True
    content.insert(0, {"type": "text", "text": json.dumps(report)})
    return content, False
