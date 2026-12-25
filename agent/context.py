# agent/context.py
"""Context management: keep a long-running chat inside the model's window.

Hermes-style compaction in three escalating steps:

  1. trim_tool_outputs()  — old, bulky tool results are shortened in place
                            (cheap, lossless for the current turn);
  2. compress()           — the *middle* of the conversation is replaced by an
                            LLM-written summary, keeping the system prompt,
                            the opening request and the most recent turns;
  3. a local fallback summary when the summariser itself cannot be reached,
     so a dead key never wedges a session.

Invariants that make this safe for every provider:
  * an assistant message carrying `tool_calls` is never separated from its
    `tool` replies (a cut never lands between them);
  * the summary is an ordinary `user` message (system messages mid-chat are
    rejected by several providers);
  * the dropped messages are handed back to the caller so the UI can keep
    showing the full transcript even though the model no longer sees it.
"""
from __future__ import annotations

import json

from . import llm, logs

SUMMARY_MARK = "[Conversation summary — earlier turns were compacted to save context]"
DEFAULT_LIMIT_CHARS = 180_000


def limit_chars(cfg) -> int:
    try:
        v = int(getattr(cfg, "context_chars", 0) or 0)
    except (TypeError, ValueError):
        v = 0
    return v if v > 2_000 else DEFAULT_LIMIT_CHARS


def msg_chars(m) -> int:
    n = len(str(m.get("content") or "")) + 4000 * len(m.get("images") or ())
    if m.get("tool_calls"):
        n += len(json.dumps(m["tool_calls"], ensure_ascii=False))
    return n


def total_chars(history) -> int:
    return sum(msg_chars(m) for m in history)


def is_summary(m) -> bool:
    return bool(m.get("_summary")) or str(m.get("content") or "").startswith(SUMMARY_MARK)


# ------------------------------------------------------------------ step 1
def trim_tool_outputs(history, protect_from=None, keep=300) -> int:
    """Shorten old tool results / huge tool-call arguments. Returns chars saved."""
    end = len(history) if protect_from is None else max(1, protect_from)
    saved = 0
    for m in history[1:end]:
        if m.get("role") == "tool" and len(m.get("content") or "") > keep + 100:
            before = len(m["content"])
            m["content"] = m["content"][:keep] + "\n...[old output trimmed]"
            saved += before - len(m["content"])
        elif m.get("role") == "assistant" and m.get("tool_calls"):
            trimmed = []
            for c in m["tool_calls"]:
                fn = c.get("function") or {}
                args = fn.get("arguments", "")
                if isinstance(args, str) and len(args) > 500:
                    saved += len(args) - 500
                    fn = dict(fn, arguments=args[:500] + "…[trimmed]")
                    c = dict(c, function=fn)
                trimmed.append(c)
            m["tool_calls"] = trimmed
    return saved


# ------------------------------------------------------------------ step 2
def _safe_start(history, i):
    """Smallest index >= i that does not begin on an orphaned `tool` reply."""
    n = len(history)
    while i < n and history[i].get("role") == "tool":
        i += 1
    return i


def _tail_start(history, head_end, keep_chars):
    acc, i = 0, len(history)
    while i > head_end:
        acc += msg_chars(history[i - 1])
        if acc > keep_chars:
            break
        i -= 1
    # Prefer to begin the kept tail on a user message so the model sees the
    # request that the tail answers. Look back a little, then forward.
    j = i
    for k in range(i, max(head_end, i - 24), -1):
        if k < len(history) and history[k].get("role") == "user":
            j = k
            break
    else:
        j = _safe_start(history, i)
    return _safe_start(history, j)


def _render_for_summary(msgs, per_msg=700, total=70_000) -> str:
    lines = []
    for m in msgs:
        role = m.get("role")
        text = str(m.get("content") or "").strip()
        if is_summary(m):
            lines.append("PREVIOUS SUMMARY: " + text[len(SUMMARY_MARK):].strip()[:6000])
            continue
        if role == "assistant" and m.get("tool_calls"):
            calls = []
            for c in m["tool_calls"]:
                fn = c.get("function") or {}
                calls.append(f"{fn.get('name')}({str(fn.get('arguments'))[:240]})")
            lines.append("ASSISTANT" + (f": {text[:per_msg]}" if text else "")
                         + "\n  TOOL CALLS: " + "; ".join(calls))
        elif role == "tool":
            lines.append("  TOOL RESULT: " + text[:per_msg // 2].replace("\n", " "))
        else:
            lines.append(f"{(role or '?').upper()}: {text[:per_msg * 2 if role == 'user' else per_msg]}")
    out = "\n".join(lines)
    if len(out) > total:
        half = total // 2
        out = out[:half] + "\n...[middle omitted]...\n" + out[-half:]
    return out


_SUMMARY_SYSTEM = (
    "You compress an agent's working conversation so the agent can continue "
    "seamlessly. Write a dense, factual summary in markdown with these "
    "sections (omit empty ones): GOAL (what the user wants overall), "
    "DONE (what has been completed, with exact file paths, commands, URLs, "
    "ids and key results), DECISIONS & PREFERENCES (including things the "
    "user corrected), STATE (files changed, running jobs, current "
    "directory), OPEN ITEMS / NEXT STEPS. Keep every concrete identifier "
    "verbatim. Do not invent anything. Do not address the user. Max ~600 words."
)


def _local_summary(msgs) -> str:
    users = [str(m.get("content") or "")[:200].replace("\n", " ")
             for m in msgs if m.get("role") == "user" and not is_summary(m)]
    tools = {}
    for m in msgs:
        for c in (m.get("tool_calls") or []):
            n = (c.get("function") or {}).get("name") or "?"
            tools[n] = tools.get(n, 0) + 1
    out = ["(automatic summary — the summariser model was unreachable)"]
    if users:
        out.append("User requests so far:\n" + "\n".join(f"- {u}" for u in users[-8:]))
    if tools:
        out.append("Tools used: " + ", ".join(f"{k}×{v}" for k, v in sorted(tools.items())))
    return "\n".join(out)


def compress(cfg, history, *, force=False, protect_from=None, cancel=None,
             notify=None, keep_ratio=0.35, extra_state=""):
    """Compact `history` in place when it is over budget.

    Returns None if nothing was done, else a dict:
        {"dropped": [...messages removed...], "summary": str, "saved": int}
    """
    limit = limit_chars(cfg)
    before = total_chars(history)
    if before <= limit and not force:
        return None

    saved = trim_tool_outputs(history, protect_from=protect_from)
    after = total_chars(history)
    if not force and after <= limit * 0.9:
        return {"dropped": [], "summary": "", "saved": saved, "trimmed_only": True}

    # Head = system prompt (+ the opening user request when it is not itself
    # a summary). Tail = the newest ~keep_ratio of the budget.
    head_end = 1
    if len(history) > 1 and history[1].get("role") == "user" and not is_summary(history[1]):
        head_end = 2
    keep = int(limit * (0.2 if force else keep_ratio))
    t = _tail_start(history, head_end, keep)
    if protect_from is not None:
        # never summarise away the user's current request
        t = min(t, _safe_start(history, max(head_end, protect_from)))
    middle = history[head_end:t]
    if len(middle) < 3:
        return {"dropped": [], "summary": "", "saved": saved, "trimmed_only": True} if saved else None

    if notify:
        try:
            notify(f"compacting context ({before // 1000}k chars → summary)…")
        except Exception:
            pass

    summary = ""
    try:
        prompt = ("Summarise this segment of the conversation.\n\n"
                  + _render_for_summary(middle)
                  + (f"\n\nCURRENT TODO LIST:\n{extra_state}" if extra_state else ""))
        msg, _ = llm.chat_ex(cfg, [{"role": "system", "content": _SUMMARY_SYSTEM},
                                   {"role": "user", "content": prompt}],
                             tools=None, cancel=cancel, task="summarize", patience=60,
                             notify=lambda *_: None)
        summary = (msg.get("content") or "").strip()
    except Exception as e:
        if cancel is not None and cancel.is_set():
            return None
        logs.warn(f"context: summariser failed ({e}); using local summary")
    if not summary:
        summary = _local_summary(middle)

    marker = {"role": "user", "content": SUMMARY_MARK + "\n" + summary, "_summary": True}
    history[:] = history[:head_end] + [marker] + history[t:]
    return {"dropped": middle, "summary": summary, "saved": saved + before - total_chars(history)}
