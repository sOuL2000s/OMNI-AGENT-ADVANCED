# agent/tools/registry.py
"""Tool registry with thread-local cancel support and external (MCP) registration."""
import json
import re
import threading
import traceback

TOOLS = {}

_tl = threading.local()


def set_cancel(ev):
    """Attach a threading.Event to the current thread; tools poll it."""
    _tl.cancel = ev


def get_cancel():
    return getattr(_tl, "cancel", None)


# ------------------------------------------------------------------ run context
# Everything below is thread-local state that a *worker thread* must inherit
# from the thread that launched it (parallel tools, parallel_tasks, subagents).
# Without this a tool running in a pool thread has no approver (so any
# approval prompt is auto-denied), no cancel event (Stop does not reach it)
# and no stream emitter.
def get_run():
    """Per-run settings dict: session_id, denied tools, subagent depth, ..."""
    r = getattr(_tl, "run", None)
    if r is None:
        r = _tl.run = {}
    return r


def set_run(**kw):
    get_run().update(kw)


def capture_context():
    from .. import safety
    try:
        from . import shell as _shell
        emit = getattr(_shell._tl, "emit", None)
    except Exception:
        emit = None
    return {"cancel": get_cancel(),
            "approver": getattr(safety._tl, "approver", None),
            "auto": getattr(safety._tl, "auto", None),
            "asker": getattr(safety._tl, "asker", None),
            "emit": emit,
            "images": getattr(_tl, "images", None),
            "run": dict(get_run())}


def apply_context(ctx):
    if not ctx:
        return
    from .. import safety
    _tl.cancel = ctx.get("cancel")
    safety._tl.approver = ctx.get("approver")
    safety._tl.auto = ctx.get("auto")
    safety._tl.asker = ctx.get("asker")
    _tl.images = ctx.get("images")
    try:
        from . import shell as _shell
        _shell._tl.emit = ctx.get("emit")
    except Exception:
        pass
    _tl.run = dict(ctx.get("run") or {})


# ------------------------------------------------------------------ images from tools
def begin_images():
    """Start collecting pictures produced by the next tool call on this thread."""
    _tl.images = []
    return _tl.images


def attach_image(path, name=""):
    """Tools call this to show the model a picture (screenshot, page, photo)."""
    box = getattr(_tl, "images", None)
    if box is None:
        return False
    box.append({"path": str(path), "name": name or str(path).replace("\\", "/").rsplit("/", 1)[-1]})
    return True


# ------------------------------------------------------------------ schema normalisation
# Gemini's function-calling validator is stricter than OpenAI's. It rejects:
#   * `"required": []`                     (empty array)
#   * a `properties` map with no `required` key (some gateway versions)
#   * `parameters` without type:"object"
#   * an `array` with no `items`
#   * anyOf / oneOf / allOf / $ref
#   * additionalProperties
#   * description > 1024 chars
# We normalise every schema at registration time so we never send an
# unsupported shape, regardless of which tool defines it.
_ALLOWED_TYPES = {"string", "number", "integer", "boolean", "array", "object"}


def _normalise_prop(spec: dict) -> dict:
    if not isinstance(spec, dict):
        return {"type": "string"}
    t = spec.get("type")
    if t not in _ALLOWED_TYPES:
        t = "object" if "properties" in spec else "string"
    out = {"type": t}
    desc = spec.get("description")
    if isinstance(desc, str) and desc:
        out["description"] = desc[:1000]
    if t == "object":
        props = spec.get("properties") or {}
        out["properties"] = {k: _normalise_prop(v) for k, v in props.items()}
        req = [k for k in (spec.get("required") or []) if k in out["properties"]]
        if req:
            out["required"] = req
    elif t == "array":
        items = spec.get("items") or {"type": "string"}
        if not isinstance(items, dict):
            items = {"type": "string"}
        if items.get("type") not in _ALLOWED_TYPES:
            items = {"type": "string"}
        out["items"] = _normalise_prop(items)
    if isinstance(spec.get("enum"), list) and spec["enum"]:
        out["enum"] = [str(x) for x in spec["enum"]]
    return out


def _normalise_parameters(props: dict, required: list) -> dict:
    props = props or {}
    norm_props = {k: _normalise_prop(v) for k, v in props.items()}
    # Keep only required keys that actually exist, in stable order.
    req = [k for k in (required or []) if k in norm_props]
    # Gemini REQUIRES the `required` key whenever `properties` is non-empty.
    # Even an empty list is fine. When `properties` is empty we still emit
    # `required: []` for symmetry (harmless, and avoids a second code path).
    return {"type": "object", "properties": norm_props, "required": req}


def tool(name, desc, props, required=()):
    def deco(fn):
        params = _normalise_parameters(props, list(required))
        TOOLS[name] = {
            "fn": fn,
            "schema": {"type": "function", "function": {
                "name": name,
                "description": (desc or "")[:1000],
                "parameters": params}},
            "required": list(params.get("required") or []),
        }
        return fn
    return deco


def register_external(name, description, parameters, fn, required=None):
    """Register a tool from outside this package (used by the MCP bridge).

    `parameters` may be:
      * a bare properties dict,
      * or a full JSON-Schema object (it has `type` / `properties` keys).
    Either way it's passed through `_normalise_parameters`, so an MCP
    server that ships a sloppy schema can't break the whole request.
    """
    if isinstance(parameters, dict) and ("properties" in parameters or "type" in parameters):
        raw = parameters
    else:
        raw = {"type": "object", "properties": parameters or {}}
    req = list(required or raw.get("required") or [])
    params = _normalise_parameters(raw.get("properties") or {}, req)
    TOOLS[name] = {
        "fn": fn,
        "schema": {"type": "function", "function": {
            "name": name,
            "description": (description or "")[:1000],
            "parameters": params}},
        "required": list(params.get("required") or []),
        "external": True,
    }


DEFER_AT = 24


def schemas(denied=None):
    """Return every tool schema, Gemini-safe.

    Two extra guards on top of `_normalise_parameters`:
      * tools with no parameters still get a full `{"type":"object","properties":{}}`
        (some Gemini gateways reject a missing `parameters` key),
      * descriptions are capped at 1024 chars so the total request stays
        under provider limits.
    """
    out = []
    denied = set(denied or ()) | set(get_run().get("denied") or ())
    # With many MCP tools connected, sending every schema drowns small models.
    # Beyond DEFER_AT they are found with tool_search instead.
    deferring = sum(1 for t in TOOLS.values() if t.get("external")) > DEFER_AT
    loaded = set(get_run().get("loaded_tools") or ())
    if not deferring:
        denied.add("tool_search")
    for name, t in TOOLS.items():
        if name in denied or (t.get("external") and deferring and name not in loaded):
            continue
        s = t["schema"]
        params = s["function"].get("parameters")
        if not isinstance(params, dict) or params.get("type") != "object":
            s["function"]["parameters"] = {"type": "object", "properties": {}}
        elif not params.get("properties"):
            params["properties"] = {}
        out.append(s)
    return out


MAX_OUT = 20000


def _repair_json(text):
    """Best-effort repair of malformed JSON arguments.

    Handles the shapes models actually emit:
      * trailing commas
      * single quotes instead of double
      * unquoted keys
      * a leading "arguments: " or "```json" fence
      * bare strings that were meant to be objects
    Returns a parsed object (dict/list) or raises ValueError.
    """
    if isinstance(text, (dict, list)):
        return text
    s = (text or "").strip()
    if not s:
        return {}
    # Strip code fences and leading label.
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    s = re.sub(r"^arguments?\s*[:=]\s*", "", s, flags=re.I)
    # Fast path.
    try:
        return json.loads(s)
    except ValueError:
        pass
    # Extract first balanced {…} or […] block.
    for opener, closer in (("{", "}"), ("[", "]")):
        start = s.find(opener)
        if start < 0:
            continue
        depth = 0
        for i in range(start, len(s)):
            if s[i] == opener:
                depth += 1
            elif s[i] == closer:
                depth -= 1
                if depth == 0:
                    candidate = s[start:i + 1]
                    # Trailing commas.
                    candidate = re.sub(r",\s*([}\]])", r"\1", candidate)
                    # Single quotes -> double, if no double quotes present.
                    if "'" in candidate and '"' not in candidate:
                        candidate = candidate.replace("'", '"')
                    try:
                        return json.loads(candidate)
                    except ValueError:
                        break
    raise ValueError("not valid JSON")


# Names models commonly invent, mapped to ours. Exact names always win.
_TOOL_ALIAS = {
    "bash": "run_shell", "shell": "run_shell", "terminal": "run_shell", "execute_command": "run_shell",
    "run_command": "run_shell", "exec": "run_shell", "cmd": "run_shell", "powershell": "run_shell",
    "read": "read_file", "cat": "read_file", "open_file": "read_file", "view_file": "read_file", "view": "read_file",
    "write": "write_file", "create_file": "write_file", "save_file": "write_file", "write_to_file": "write_file",
    "edit": "edit_file", "replace_in_file": "edit_file", "str_replace": "edit_file", "str_replace_editor": "edit_file",
    "apply_diff": "edit_file", "ls": "list_dir", "list_files": "list_dir", "list_directory": "list_dir",
    "grep": "search_files", "search": "search_files", "find_files": "glob_files", "glob": "glob_files",
    "python": "execute_python", "run_python": "execute_python", "code_interpreter": "execute_python",
    "fetch": "web_fetch", "fetch_url": "web_fetch", "google": "web_search", "search_web": "web_search",
    "todowrite": "todo", "todo_write": "todo", "task": "delegate_task", "see_image": "view_image",
    "open_image": "view_image", "read_image": "view_image", "screenshot": "computer",
}
_ARG_ALIAS = {
    "path": ("file_path", "filepath", "file", "filename", "file_name", "target_file", "absolute_path", "dir", "directory", "folder"),
    "command": ("cmd", "script", "shell_command", "code"),
    "content": ("contents", "text", "file_text", "data", "body"),
    "old": ("old_string", "old_str", "old_text", "search", "find", "original"),
    "new": ("new_string", "new_str", "new_text", "replace", "replacement", "updated"),
    "pattern": ("regex", "query", "search_term", "keyword"),
    "query": ("q", "search_query", "search_term", "text"),
    "url": ("link", "uri", "href", "website"),
    "code": ("python_code", "script", "source", "program"),
    "goal": ("task", "prompt", "description", "objective"),
    "start": ("start_line", "line_start", "offset"), "end": ("end_line", "line_end"),
    "cwd": ("workdir", "working_directory"), "background": ("run_in_background", "is_background"),
}


def resolve_name(name):
    """Map a near-miss tool name to a real one, or return it unchanged."""
    if name in TOOLS:
        return name
    n = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(name or "")).lower().replace("-", "_").strip()
    n = re.sub(r"^(functions?|tools?|default_api|omni)[.:/]+", "", n)
    if n in TOOLS:
        return n
    if n in _TOOL_ALIAS and _TOOL_ALIAS[n] in TOOLS:
        return _TOOL_ALIAS[n]
    import difflib
    close = difflib.get_close_matches(n, list(TOOLS), n=1, cutoff=0.86)
    return close[0] if close else name


def _coerce(name, parsed):
    """Fix argument names and types that weaker models get slightly wrong."""
    props = TOOLS[name]["schema"]["function"]["parameters"].get("properties") or {}
    if not isinstance(parsed, dict) or not props:
        return parsed
    if len(parsed) == 1 and not (set(parsed) & set(props)):
        inner = next(iter(parsed.values()))
        if next(iter(parsed)) in ("arguments", "args", "parameters", "input", "params") and isinstance(inner, dict):
            parsed = inner
    out = dict(parsed)
    for want in props:
        if want in out:
            continue
        for alt in _ARG_ALIAS.get(want, ()):
            if alt in out and alt not in props:
                out[want] = out.pop(alt)
                break
    # Unknown extras would raise TypeError and waste a turn. Only drop them when
    # nothing required is missing, so a wrong name is still reported clearly.
    if all(k in out for k in TOOLS[name].get("required") or []) and not TOOLS[name].get("external"):
        out = {k: v for k, v in out.items() if k in props}
    for k, v in list(out.items()):
        t = (props.get(k) or {}).get("type")
        try:
            if v is None and k not in (TOOLS[name].get("required") or []):
                out.pop(k)
            elif t == "integer" and isinstance(v, (str, float)) and not isinstance(v, bool):
                out[k] = int(float(v))
            elif t == "number" and isinstance(v, str):
                out[k] = float(v)
            elif t == "boolean" and isinstance(v, str):
                out[k] = v.strip().lower() in ("1", "true", "yes", "on")
            elif t in ("array", "object") and isinstance(v, str) and v.strip()[:1] in "[{":
                out[k] = _repair_json(v)
            elif t == "array" and not isinstance(v, list):
                out[k] = [v]
            elif t == "string" and isinstance(v, (dict, list)):
                out[k] = json.dumps(v, ensure_ascii=False, indent=2)
            elif t == "string" and isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = str(v)
        except (TypeError, ValueError):
            pass
    return out


def call(cfg, name, args):
    name = resolve_name(name)
    if name not in TOOLS:
        import difflib
        near = difflib.get_close_matches(str(name), list(TOOLS), n=4, cutoff=0.3)
        return f"ERROR: unknown tool {name}. " + (f"Did you mean: {', '.join(near)}?" if near else "")
    if name in (get_run().get("denied") or ()):
        return f"ERROR: tool `{name}` is not available in this context."
    try:
        # 1. Parse arguments (with repair).
        if isinstance(args, str):
            try:
                parsed = _repair_json(args)
            except ValueError:
                required = TOOLS[name].get("required") or []
                return (
                    f"ERROR: could not parse arguments for `{name}`: "
                    f"not valid JSON. You sent: {args[:200]!r}. "
                    f"Expected a JSON object"
                    + (f" with keys: {', '.join(required)}" if required else "")
                    + ". Please re-issue the call with valid JSON."
                )
        else:
            parsed = args or {}
        parsed = _coerce(name, parsed)

        # 2. Check required arguments up front so the model gets a clear
        #    error instead of a Python TypeError.
        required = TOOLS[name].get("required") or []
        missing = [k for k in required if k not in parsed]
        if missing:
            return (
                f"ERROR: `{name}` is missing required argument(s): "
                f"{', '.join(missing)}. You sent: {json.dumps(parsed)[:200]}. "
                f"Please re-issue the call with all required arguments."
            )

        # 3. Dispatch.
        out = TOOLS[name]["fn"](cfg, **parsed)
        out = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1)
    except TypeError as e:
        # Model called with unexpected kwargs (e.g. `password` instead of
        # `api_key`). Give it the exact signature so it can fix itself.
        required = TOOLS[name].get("required") or []
        props = (TOOLS[name]["schema"]["function"]["parameters"].get("properties") or {})
        allowed = ", ".join(props.keys()) or "(none)"
        out = (
            f"ERROR: `{name}` rejected the arguments: {e}. "
            f"Allowed arguments: {allowed}. "
            + (f"Required: {', '.join(required)}. " if required else "")
            + "Please re-issue the call with valid argument names."
        )
    except Exception as e:
        out = f"ERROR: {type(e).__name__}: {e}"
        if not isinstance(e, (ValueError, FileNotFoundError, PermissionError)) \
                and e.__class__.__name__ != "Denied":
            out += "\n" + traceback.format_exc(limit=2)
    if len(out) > MAX_OUT:
        out = out[:MAX_OUT] + f"\n...[truncated {len(out) - MAX_OUT} chars]"
    return out