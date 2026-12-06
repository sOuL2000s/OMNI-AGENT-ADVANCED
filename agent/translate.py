# agent/translate.py
"""Wire-format translation for the gateway.

Everything inside Omni speaks the OpenAI chat-completions dialect. This
module lets *clients* speak Anthropic's Messages API (Claude Code, the
Anthropic SDKs, Cline, ...) against the gateway, and lets the gateway talk
to upstreams whose tool schemas are stricter than the OpenAI default
(Gemini).

  anthropic_to_openai(req)      Messages request  -> chat.completions body
  openai_to_anthropic(resp)     chat.completion   -> Messages response
  AnthropicStream               chat.completion.chunk stream -> Messages SSE
  gemini_safe_tools(tools)      JSON-Schema clean-up for Gemini function calling
"""
from __future__ import annotations

import json
import time
import uuid

_STOP = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use",
         "function_call": "tool_use", "content_filter": "end_turn"}


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    out.append(str(b.get("text") or ""))
                elif b.get("type") == "tool_reference":
                    out.append(str(b.get("tool_name") or ""))
            elif isinstance(b, str):
                out.append(b)
        return "\n".join(x for x in out if x)
    return "" if content is None else str(content)


def anthropic_to_openai(req: dict) -> dict:
    msgs = []
    system = req.get("system")
    if system:
        text = _text_of(system)
        if text.strip():
            msgs.append({"role": "system", "content": text})

    for m in req.get("messages") or []:
        role = m.get("role")
        content = m.get("content")
        if isinstance(content, str):
            msgs.append({"role": role, "content": content})
            continue
        blocks = [b for b in (content or []) if isinstance(b, dict)]
        if role == "assistant":
            texts, calls = [], []
            for b in blocks:
                t = b.get("type")
                if t == "text":
                    texts.append(str(b.get("text") or ""))
                elif t == "tool_use":
                    calls.append({"id": b.get("id") or f"toolu_{uuid.uuid4().hex[:16]}",
                                  "type": "function",
                                  "function": {"name": b.get("name"),
                                               "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}})
                # thinking / redacted_thinking blocks are dropped: other vendors cannot replay them
            msg = {"role": "assistant", "content": "\n".join(x for x in texts if x)}
            if calls:
                msg["tool_calls"] = calls
            if msg["content"] or calls:
                msgs.append(msg)
        else:
            parts, results = [], []
            for b in blocks:
                t = b.get("type")
                if t == "text":
                    parts.append({"type": "text", "text": str(b.get("text") or "")})
                elif t == "image":
                    src = b.get("source") or {}
                    if src.get("type") == "base64":
                        url = f"data:{src.get('media_type', 'image/png')};base64,{src.get('data', '')}"
                    else:
                        url = src.get("url", "")
                    if url:
                        parts.append({"type": "image_url", "image_url": {"url": url}})
                elif t == "tool_result":
                    results.append(b)
            # tool results must directly follow the assistant tool_calls
            for b in results:
                body = _text_of(b.get("content"))
                if b.get("is_error"):
                    body = "ERROR: " + body
                msgs.append({"role": "tool", "tool_call_id": b.get("tool_use_id"), "content": body or "(empty)"})
            if parts:
                if any(p["type"] == "image_url" for p in parts):
                    msgs.append({"role": "user", "content": parts})
                else:
                    msgs.append({"role": "user", "content": "\n".join(p["text"] for p in parts)})

    out = {"model": req.get("model") or "auto", "messages": msgs}
    if req.get("max_tokens"):
        out["max_tokens"] = req["max_tokens"]
    for k in ("temperature", "top_p"):
        if req.get(k) is not None:
            out[k] = req[k]
    if req.get("stop_sequences"):
        out["stop"] = req["stop_sequences"]
    if req.get("stream"):
        out["stream"] = True
    tools = []
    for t in req.get("tools") or []:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        tools.append({"type": "function", "function": {
            "name": t["name"], "description": (t.get("description") or "")[:1000],
            "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}})
    if tools:
        out["tools"] = tools
        tc = req.get("tool_choice") or {}
        kind = tc.get("type") if isinstance(tc, dict) else tc
        if kind == "any":
            out["tool_choice"] = "required"
        elif kind == "tool" and tc.get("name"):
            out["tool_choice"] = {"type": "function", "function": {"name": tc["name"]}}
        elif kind == "none":
            out["tool_choice"] = "none"
        else:
            out["tool_choice"] = "auto"
    return out


def openai_to_anthropic(resp: dict, model: str = "") -> dict:
    choice = (resp.get("choices") or [{}])[0] or {}
    msg = choice.get("message") or {}
    blocks = []
    text = msg.get("content")
    if isinstance(text, list):
        text = _text_of(text)
    if text:
        blocks.append({"type": "text", "text": text})
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        blocks.append({"type": "tool_use", "id": tc.get("id") or f"toolu_{uuid.uuid4().hex[:16]}",
                       "name": fn.get("name"), "input": args if isinstance(args, dict) else {}})
    if not blocks:
        blocks.append({"type": "text", "text": ""})
    u = resp.get("usage") or {}
    return {"id": "msg_" + uuid.uuid4().hex[:24], "type": "message", "role": "assistant",
            "model": model or resp.get("model") or "omni",
            "content": blocks,
            "stop_reason": _STOP.get(choice.get("finish_reason") or "stop", "end_turn"),
            "stop_sequence": None,
            "usage": {"input_tokens": int(u.get("prompt_tokens") or 0),
                      "output_tokens": int(u.get("completion_tokens") or 0)}}


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


class AnthropicStream:
    """Feed OpenAI chunks, get Anthropic SSE byte strings back."""

    def __init__(self, model: str, input_tokens: int = 0):
        self.model = model
        self.id = "msg_" + uuid.uuid4().hex[:24]
        self.started = False
        self.finished = False
        self.idx = -1
        self.kind = None            # "text" | "tool"
        self.tool_map = {}          # openai tool index -> anthropic block index
        self.cur_tool = None
        self.out_tokens = 0
        self.in_tokens = input_tokens
        self.stop = "end_turn"

    def _start(self):
        if self.started:
            return []
        self.started = True
        return [_sse("message_start", {"type": "message_start", "message": {
            "id": self.id, "type": "message", "role": "assistant", "model": self.model,
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": self.in_tokens, "output_tokens": 0}}})]

    def _close_block(self):
        if self.kind is None:
            return []
        out = [_sse("content_block_stop", {"type": "content_block_stop", "index": self.idx})]
        self.kind = None
        self.cur_tool = None
        return out

    def feed(self, chunk: dict):
        out = self._start()
        if chunk.get("usage"):
            self.in_tokens = int(chunk["usage"].get("prompt_tokens") or self.in_tokens)
            self.out_tokens = int(chunk["usage"].get("completion_tokens") or self.out_tokens)
        for ch in chunk.get("choices") or []:
            d = ch.get("delta") or {}
            txt = d.get("content")
            if isinstance(txt, str) and txt:
                if self.kind != "text":
                    out += self._close_block()
                    self.idx += 1
                    self.kind = "text"
                    out.append(_sse("content_block_start", {"type": "content_block_start", "index": self.idx,
                                                            "content_block": {"type": "text", "text": ""}}))
                out.append(_sse("content_block_delta", {"type": "content_block_delta", "index": self.idx,
                                                        "delta": {"type": "text_delta", "text": txt}}))
                self.out_tokens += max(1, len(txt) // 4) if not chunk.get("usage") else 0
            for tc in d.get("tool_calls") or []:
                oi = tc.get("index", 0)
                fn = tc.get("function") or {}
                if oi not in self.tool_map or (tc.get("id") and self.cur_tool != oi and oi not in self.tool_map):
                    out += self._close_block()
                    self.idx += 1
                    self.kind = "tool"
                    self.tool_map[oi] = self.idx
                    self.cur_tool = oi
                    out.append(_sse("content_block_start", {
                        "type": "content_block_start", "index": self.idx,
                        "content_block": {"type": "tool_use",
                                          "id": tc.get("id") or f"toolu_{uuid.uuid4().hex[:16]}",
                                          "name": fn.get("name") or "", "input": {}}}))
                args = fn.get("arguments")
                if isinstance(args, str) and args:
                    out.append(_sse("content_block_delta", {
                        "type": "content_block_delta", "index": self.tool_map[oi],
                        "delta": {"type": "input_json_delta", "partial_json": args}}))
            fr = ch.get("finish_reason")
            if fr:
                self.stop = _STOP.get(fr, "end_turn")
        return out

    def finish(self):
        if self.finished:
            return []
        self.finished = True
        out = self._start() + self._close_block()
        out.append(_sse("message_delta", {"type": "message_delta",
                                          "delta": {"stop_reason": self.stop, "stop_sequence": None},
                                          "usage": {"output_tokens": self.out_tokens}}))
        out.append(_sse("message_stop", {"type": "message_stop"}))
        return out

    def error(self, message: str):
        return [_sse("error", {"type": "error", "error": {"type": "api_error", "message": message}})]


# ---------------------------------------------------------------- Gemini
_GEMINI_DROP = {"additionalProperties", "$schema", "$ref", "$defs", "definitions", "default",
                "examples", "title", "minLength", "maxLength", "pattern", "format",
                "minItems", "maxItems", "exclusiveMinimum", "exclusiveMaximum", "const",
                "patternProperties", "propertyNames", "unevaluatedProperties"}


def _gem_schema(s):
    if not isinstance(s, dict):
        return {"type": "string"}
    s = dict(s)
    for key in ("anyOf", "oneOf", "allOf"):
        if key in s and isinstance(s[key], list):
            alts = [a for a in s[key] if isinstance(a, dict) and a.get("type") != "null"]
            merged = _gem_schema(alts[0]) if alts else {"type": "string"}
            s.pop(key)
            for k, v in merged.items():
                s.setdefault(k, v)
    t = s.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "string")
    if t not in ("string", "number", "integer", "boolean", "array", "object"):
        t = "object" if "properties" in s else "string"
    out = {"type": t}
    if isinstance(s.get("description"), str):
        out["description"] = s["description"][:1000]
    if isinstance(s.get("enum"), list) and s["enum"]:
        out["enum"] = [str(x) for x in s["enum"]]
    if t == "object":
        props = s.get("properties") or {}
        out["properties"] = {k: _gem_schema(v) for k, v in props.items()}
        req = [k for k in (s.get("required") or []) if k in out["properties"]]
        out["required"] = req
    if t == "array":
        out["items"] = _gem_schema(s.get("items") or {"type": "string"})
    return out


def gemini_safe_tools(tools):
    """Return a copy of an OpenAI `tools` array Gemini's validator accepts."""
    out = []
    for t in tools or []:
        fn = (t or {}).get("function") or {}
        if not fn.get("name"):
            continue
        params = _gem_schema(fn.get("parameters") or {"type": "object", "properties": {}})
        if params.get("type") != "object":
            params = {"type": "object", "properties": {}, "required": []}
        out.append({"type": "function", "function": {
            "name": fn["name"], "description": (fn.get("description") or "")[:1000],
            "parameters": params}})
    return out


def new_id(prefix="chatcmpl") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:24]}"


def now() -> int:
    return int(time.time())
