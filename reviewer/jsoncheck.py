"""Schema checks for model JSON written without constrained decoding (the review schema is too large for strict
structured output, so it is given in the prompt). A small validator for the subset of JSON Schema used in
schemas.py, and a deterministic conform step so that a missing key can never crash rendering."""
from __future__ import annotations

# when a required enum value is missing, prefer the cautious choice over the first one listed
SAFE_ENUM = ("Cannot be assessed", "Major revision", "Low", "minor", "not_run", "other")


def schema_issues(data, schema: dict, path: str = "$", out: list | None = None) -> list:
    out = [] if out is None else out
    t = schema.get("type")
    if "enum" in schema:
        if data not in schema["enum"]:
            out.append(f"{path}: {str(data)[:40]!r} is not one of {schema['enum']}")
    elif t == "object":
        if not isinstance(data, dict):
            out.append(f"{path}: expected an object")
            return out
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in data:
                out.append(f"{path}.{k}: missing")
        if schema.get("additionalProperties") is False:
            for k in data:
                if k not in props:
                    out.append(f"{path}.{k}: key not allowed here")
        for k, v in data.items():
            if k in props:
                schema_issues(v, props[k], f"{path}.{k}", out)
    elif t == "array":
        if not isinstance(data, list):
            out.append(f"{path}: expected an array")
            return out
        for i, v in enumerate(data):
            schema_issues(v, schema.get("items", {}), f"{path}[{i}]", out)
    elif t == "string" and not isinstance(data, str):
        out.append(f"{path}: expected a string")
    elif t == "integer" and not (isinstance(data, int) and not isinstance(data, bool)):
        out.append(f"{path}: expected an integer")
    return out


def severe(issues: list) -> bool:
    """Structural damage near the top (a missing section, the schema echoed back, a missing recommendation field)
    is worth one corrected copy from the model; a malformed item deep in a list is fixed by conform()."""
    return any(i.split(":")[0].count(".") + i.split(":")[0].count("[") <= 2 for i in issues)


def _default(schema: dict):
    if "enum" in schema:
        return next((v for v in SAFE_ENUM if v in schema["enum"]), schema["enum"][0])
    t = schema.get("type")
    if t == "object":
        return conform({}, schema)
    return {"array": [], "string": "", "integer": 0, "number": 0, "boolean": False}.get(t)


def _enum_match(data, values: list):
    """The enum value `data` means when it differs only in case, spacing or '-'/'_' ('medium' -> 'Medium',
    'not run' -> 'not_run'); None if there is none."""
    if not isinstance(data, str):
        return None
    norm = lambda x: " ".join(str(x).replace("_", " ").replace("-", " ").lower().split())  # noqa: E731
    return next((v for v in values if norm(v) == norm(data)), None)


def conform(data, schema: dict):
    """Coerce data to the schema: drop keys that are not allowed, fill missing required keys with safe defaults,
    replace values of the wrong type or outside an enum (after matching case/spacing variants). Values that already
    conform are left untouched."""
    t = schema.get("type")
    if "enum" in schema:
        if data in schema["enum"]:
            return data
        return _enum_match(data, schema["enum"]) or _default(schema)
    if t == "object":
        if not isinstance(data, dict):
            data = {}
        props = schema.get("properties", {})
        out = {}
        for k, v in data.items():
            if k in props:
                out[k] = conform(v, props[k])
            elif schema.get("additionalProperties") is not False:
                out[k] = v
        for k in schema.get("required", []):
            if k not in out:
                out[k] = _default(props.get(k, {}))
        return out
    if t == "array":
        return [conform(v, schema.get("items", {})) for v in data] if isinstance(data, list) else []
    if t == "string":
        return data if isinstance(data, str) else ("" if data is None else str(data))
    if t == "integer":
        try:
            return int(data)
        except (TypeError, ValueError):
            return 0
    return data
