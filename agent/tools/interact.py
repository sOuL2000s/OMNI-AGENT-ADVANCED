# agent/tools/interact.py
"""ask_user (a real question with options) and tool_search (find deferred tools)."""
import sys

from .registry import tool, TOOLS, get_run
from .. import safety


@tool("ask_user",
      "Ask the user ONE question and wait for the answer. Use it only when you are blocked on a decision that is "
      "theirs and a wrong guess would be costly. Give 2-5 short options when the likely answers can be listed; the "
      "user can always type something else. Never use it for things you can find out with a tool.",
      {"question": {"type": "string"},
       "options": {"type": "array", "items": {"type": "string"}},
       "multiple": {"type": "boolean", "description": "allow picking several options"}},
      ["question"])
def ask_user(cfg, question, options=None, multiple=False):
    options = [str(o)[:200] for o in (options or []) if str(o).strip()][:6]
    ask = safety.get_asker()
    if ask is not None:
        ans = ask(question, options, bool(multiple))
    elif sys.stdin is not None and sys.stdin.isatty():
        print(f"\n[question] {question}")
        for i, o in enumerate(options, 1):
            print(f"  {i}. {o}")
        ans = input("  > ").strip()
        if ans.isdigit() and 1 <= int(ans) <= len(options):
            ans = options[int(ans) - 1]
    else:
        ans = None
    if not ans:
        return "The user did not answer. Continue with the most sensible assumption and say what you assumed."
    return f"The user answered: {ans}"


@tool("tool_search",
      "Many extra tools are connected but not listed to save space. Search them by keyword (e.g. 'github issue', "
      "'calendar'); matches become callable from your next step on.",
      {"query": {"type": "string"}}, ["query"])
def tool_search(cfg, query):
    terms = [t for t in query.lower().replace("_", " ").split() if len(t) > 1]
    scored = []
    for name, t in TOOLS.items():
        if not t.get("external"):
            continue
        desc = t["schema"]["function"].get("description") or ""
        hay = (name.replace("_", " ") + " " + desc).lower()
        score = sum((3 if w in name.lower() else 1) for w in terms if w in hay)
        if score:
            scored.append((score, name, desc))
    scored.sort(reverse=True)
    if not scored:
        servers = sorted({n.split("__")[1] for n in TOOLS if n.startswith("mcp__") and n.count("__") >= 2})
        return "No matching tool. Connected servers: " + (", ".join(servers) or "none")
    hits = scored[:10]
    # The set object is shared with the main loop's run context, so it sticks.
    loaded = get_run().setdefault("loaded_tools", set())
    loaded.update(n for _, n, _ in hits)
    return "These tools are now available:\n" + "\n".join(f"- {n}: {d[:160]}" for _, n, d in hits)
