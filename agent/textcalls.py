# agent/textcalls.py
"""Tool use for models that have no (or shaky) native function calling.

Two jobs:
  rescue(text, names)   find tool calls a model wrote as plain text;
  encode(messages, tools)  describe tools in the prompt and turn past tool
                        calls/results into text, for models whose API rejects
                        the `tools` parameter altogether.
"""
from __future__ import annotations

import json
import re

_OPEN = re.compile(r"<\|?(?:tool_call|function_call|tool_calls?_begin|tool▁call▁begin)\|?>|\[TOOL_CALLS\]", re.I)


def _loads(s):
    from .tools.registry import _repair_json
    try:
        return _repair_json(s)
    except (ValueError, RecursionError):
        return None


def _objects(text):
    """Yield (start, end, substring) of balanced {...} blocks, string-aware."""
    i, n = 0, len(text)
    while i < n:
        if text[i] != "{":
            i += 1
            continue
        depth, j, instr, esc = 0, i, False, False
        while j < n:
            c = text[j]
            if instr:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    instr = False
            elif c == '"':
                instr = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if depth:
            i += 1
            continue
        yield i, j + 1, text[i:j + 1]
        i = j + 1


def _as_call(o, resolve):
    if not isinstance(o, dict):
        return None
    if isinstance(o.get("function"), dict):
        o = o["function"]
    name = o.get("name") or o.get("tool") or o.get("tool_name") or o.get("function")
    if not isinstance(name, str):
        return None
    has_args = any(k in o for k in ("arguments", "parameters", "args", "input", "tool_input"))
    args = next((o[k] for k in ("arguments", "parameters", "args", "input", "tool_input") if k in o), {})
    real = resolve(name)
    if not real or (not has_args and len(o) > 1):
        return None
    if isinstance(args, str):
        args = _loads(args) if args.strip() else {}
    return (real, args if isinstance(args, dict) else {})


def rescue(text, names):
    """Return (clean_text, [tool_call dicts]). Conservative: a call must name a real tool."""
    if not text or not names or len(text) > 200_000:
        return text, []
    from .tools.registry import resolve_name
    names = set(names)

    def resolve(n):
        r = n if n in names else resolve_name(n)
        return r if r in names else None

    found, cuts = [], []
    # <function=name>{...}</function>  and  <function=name><parameter=x>v</parameter></function>
    for m in re.finditer(r"<function[= ]\"?([\w.\-]+)\"?>(.*?)(?:</function>|\Z)", text, re.S):
        real = resolve(m.group(1))
        if not real:
            continue
        body = m.group(2).strip()
        args = {k: v.strip("\n") for k, v in re.findall(r"<parameter[= ]\"?([\w\-]+)\"?>(.*?)</parameter>", body, re.S)}
        if not args and body:
            args = _loads(body)
        if isinstance(args, dict):
            found.append((real, args))
            cuts.append(m.span())
    # <invoke name="x"><parameter name="y">v</parameter></invoke>
    for m in re.finditer(r"<(?:\w+:)?invoke name=\"([\w.\-]+)\">(.*?)</(?:\w+:)?invoke>", text, re.S):
        real = resolve(m.group(1))
        if real:
            found.append((real, dict(re.findall(r"<(?:\w+:)?parameter name=\"([\w\-]+)\"[^>]*>(.*?)</(?:\w+:)?parameter>", m.group(2), re.S))))
            cuts.append(m.span())
    if not found:
        marked = bool(_OPEN.search(text))
        whole = text.strip()
        for a, b, raw in _objects(text):
            call = _as_call(_loads(raw), resolve)
            if not call:
                continue
            fenced = bool(re.search(r"```[\w\-]*\s*\[?\s*$", text[:a]))
            alone = whole.startswith(raw) or whole.startswith("[" + raw) or whole.endswith(raw)
            # A JSON example inside prose is not a call: it needs a marker, its own
            # fence, or to be the reply's opening or closing block.
            if marked or fenced or alone:
                found.append(call)
                cuts.append((a, b))
    if not found:
        return text, []
    clean = text
    for a, b in sorted(cuts, reverse=True):
        clean = clean[:a] + clean[b:]
    clean = re.sub(r"</?\|?(?:tool_calls?|function_calls?|tool_code)\|?>|\[/?TOOL_CALLS\]|</?(?:\w+:)?function_calls>", "", clean, flags=re.I)
    clean = re.sub(r"```[\w\-]*\s*[\[\],\s]*```", "", clean)
    clean = re.sub(r"^[\s\[\],]+$", "", clean, flags=re.M).strip()
    calls = [{"id": f"call_t{i}", "type": "function",
              "function": {"name": n, "arguments": json.dumps(a, ensure_ascii=False)}} for i, (n, a) in enumerate(found[:12])]
    return clean, calls


def _doc(t):
    f = t["function"]
    props = (f.get("parameters") or {}).get("properties") or {}
    req = set((f.get("parameters") or {}).get("required") or [])
    args = ", ".join(f"{k}{'' if k in req else '?'}: {v.get('type', 'string')}" for k, v in props.items())
    return f"- {f['name']}({args}): {(f.get('description') or '').split('. ')[0][:220]}"


def encode(messages, tools):
    guide = ("\n\n# Tools\nTo use a tool, end your reply with one block per call, exactly in this form:\n"
             '<tool_call>{"name": "read_file", "arguments": {"path": "notes.md"}}</tool_call>\n'
             "Then stop and wait: the result comes back in a <tool_result> block. Never write a <tool_result> yourself. "
             "Arguments marked ? are optional. When the work is finished, reply normally without a tool_call.\n"
             + "\n".join(_doc(t) for t in tools))
    out, names = [], {}
    for m in messages:
        r = m.get("role")
        if r == "assistant" and m.get("tool_calls"):
            txt = m.get("content") or ""
            for c in m["tool_calls"]:
                fn = c.get("function") or {}
                names[c.get("id")] = fn.get("name")
                txt += "\n<tool_call>" + json.dumps({"name": fn.get("name"), "arguments": _loads(fn.get("arguments") or "{}") or {}},
                                                    ensure_ascii=False) + "</tool_call>"
            m = {"role": "assistant", "content": txt.strip()}
        elif r == "tool":
            m = {"role": "user", "content": f"<tool_result name=\"{names.get(m.get('tool_call_id'), 'tool')}\">\n{m.get('content')}\n</tool_result>"}
        else:
            m = dict(m)
        if out and out[-1]["role"] == m["role"] == "user" and isinstance(out[-1].get("content"), str) and isinstance(m.get("content"), str):
            out[-1]["content"] += "\n\n" + m["content"]
            if m.get("images"):
                out[-1]["images"] = (out[-1].get("images") or []) + m["images"]
        else:
            out.append(m)
    if out and out[0].get("role") == "system":
        out[0]["content"] = str(out[0].get("content") or "") + guide
    else:
        out.insert(0, {"role": "system", "content": guide.strip()})
    return out
