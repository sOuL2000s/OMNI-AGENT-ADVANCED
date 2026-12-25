# agent/__main__.py
import argparse
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from . import config, loop, llm, commands, usage


# ---------------------------------------------------------------- terminal
def _enable_windows_vt() -> bool:
    """Turn on ANSI/VT escape processing for the current console."""
    if os.name != "nt":
        return sys.stdout.isatty()
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        STD_OUTPUT_HANDLE = -11
        STD_ERROR_HANDLE = -12

        ok = True
        for std_handle in (STD_OUTPUT_HANDLE, STD_ERROR_HANDLE):
            handle = kernel32.GetStdHandle(std_handle)
            if handle in (0, -1):
                ok = False
                continue
            mode = wintypes.DWORD()
            if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                ok = False
                continue
            new_mode = mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING
            if not kernel32.SetConsoleMode(handle, new_mode):
                ok = False
        return ok
    except Exception:
        return False


_VT_OK = _enable_windows_vt()
if not _VT_OK:
    os.environ.setdefault("NO_COLOR", "1")
from . import term                                   # noqa: E402  (after VT detection on purpose)
_NO_COLOR = term.MODE == "none"
try:
    loop._NO_COLOR = _NO_COLOR
except Exception:
    pass


class C:
    """Colour tokens (names kept for older call sites; values follow the web palette)."""
    RESET = term.RESET
    BOLD = term.BOLD
    DIM = term.DIM
    ITALIC = term.ITALIC
    ORANGE = term.fg("accent")      # primary accent (teal)
    AMBER = term.fg("warn")
    GREEN = term.fg("ok")
    RED = term.fg("bad")
    BLUE = term.fg("info")
    PURPLE = term.fg("muted")
    CYAN = term.fg("accent")
    GRAY = term.fg("muted")
    FAINT = term.fg("faint")


def _w(text, color="", bold=False):
    if _NO_COLOR or not (color or bold):
        return str(text)
    return f"{C.BOLD if bold else ''}{color}{text}{C.RESET}"


def _ljust_visible(text, width):
    import re
    visible = re.sub(r"\033\[[0-9;]*m", "", text)
    pad = max(0, width - len(visible))
    return text + " " * pad


_COLOR_NAMES = {}


def _name_of(color):
    for n in ("accent", "warn", "ok", "bad", "info", "muted", "faint"):
        if color == term.fg(n):
            return n
    return "accent"


def _box(title, body, color=C.ORANGE):
    return term.panel(title, body, _name_of(color))


def _rule(label="", width=None, color=C.GRAY):
    return term.rule(label, width)


# ---------------------------------------------------------------- banner
_TIPS = [
    "Press Ctrl+C once to interrupt a running task; your conversation is kept.",
    "/learn shows the skills and lessons Omni has taught itself.",
    "Correct Omni when it is wrong - corrections become lessons it reuses next time.",
    "/bg <task> runs something in the background while you keep chatting.",
    "/undo drops the last exchange; /retry runs your last message again.",
    "omni ui opens the browser version with Insights, Schedules and the Gateway.",
    "omni gateway turns your keys into an OpenAI/Anthropic-compatible endpoint.",
    "Tab completes slash commands.",
]


def _print_banner(pm, pools):
    import random
    ready = 0
    try:
        ready = sum(p["counts"]["ready"] for p in pm.summary())
    except Exception:
        pass
    total = len(pm.items)
    primary = pools[0] if pools else "none"
    width = min(80, term.term_width())
    skills = learned = 0
    try:
        from .tools import skills as _sk
        rows = _sk._list_files(_current_cfg)
        skills, learned = len(rows), sum(1 for r in rows if r["source"] == "auto")
    except Exception:
        pass
    keystate = term.paint(f"{ready}/{total} keys ready", "ok" if ready else "bad", bold=True)
    side = [
        "",
        term.paint("agent harness", "ink", bold=True) + " " + term.paint(_version(), "faint"),
        term.paint("think · act · learn", "muted"),
        keystate + term.paint(f"  ·  {pm.strategy}  ·  {primary}", "faint"),
        term.paint(f"{skills} skills", "muted") + term.paint(f" ({learned} self-taught)", "faint"),
        "",
    ]
    print()
    if width >= term.logo_width() + 38:
        for art, info in zip(term.logo_lines(), side + [""] * 8):
            print("  " + art + "   " + info)
    elif width >= term.logo_width() + 6:
        for art in term.logo_lines():
            print("  " + art)
        print("  " + side[1] + "  " + side[3])
    else:
        mark = term.paint("◉" if term.unicode_ok() else "*", "accent", bold=True)
        print(f" {mark} {term.gradient('omni', bold=True)} {term.paint(_version(), 'faint')}  {keystate}")
    print()
    print(term.rule(width=width))
    print(term.kv([
        ("workspace", cfg_workspace_short(max(20, width - 14))),
        ("tips", term.paint("/help commands · /learn what Omni knows · Ctrl+C interrupts", "faint")),
    ], key_w=9))
    print(" " + term.paint(("✦ " if term.unicode_ok() else "* ") + random.choice(_TIPS), "faint", italic=True))
    print()


def cfg_workspace_short(max_len=52):
    ws = str(config.ROOT)
    try:
        from . import config as _cfg
        ws = str(_cfg.load_workspace_for_display() if hasattr(_cfg, "load_workspace_for_display") else _current_cfg.workspace)
    except Exception:
        pass
    if len(ws) <= max_len:
        return ws
    return "…" + ws[-(max_len - 1):]


_current_cfg = None


# ---------------------------------------------------------------- readline
def _setup_readline():
    try:
        import readline  # noqa: F401
    except ImportError:
        try:
            import pyreadline3 as readline  # noqa: F401
        except ImportError:
            return
    try:
        histfile = Path.home() / ".omni_history"
        if histfile.exists():
            readline.read_history_file(str(histfile))
        readline.set_history_length(1000)
        import atexit
        def _save():
            try:
                readline.write_history_file(str(histfile))
            except Exception:
                pass
        atexit.register(_save)
    except Exception:
        pass


def _setup_completion():
    """Tab-completion for slash commands (readline)."""
    try:
        import readline
    except ImportError:
        try:
            import pyreadline3 as readline  # noqa: F401
        except ImportError:
            return
    commands_list = [
        "/help", "/providers", "/keys", "/add", "/addkeys", "/key", "/model",
        "/models", "/fallback", "/strategy", "/modelmode", "/preference",
        "/automodel", "/use", "/order", "/remove", "/removepool", "/test",
        "/revive", "/refresh", "/keymodel", "/autodetect", "/workspace",
        "/bgauto", "/bg", "/jobs", "/kill", "/killall", "/auto", "/config",
        "/memory", "/files", "/skills", "/mcp", "/reset", "/undo", "/retry", "/usage",
        "/learn", "/reflect", "/exit",
    ]
    def completer(text, state):
        opts = [c for c in commands_list if c.startswith(text)]
        return opts[state] if state < len(opts) else None
    try:
        readline.set_completer(completer)
        readline.parse_and_bind("tab: complete")
    except Exception:
        pass


def _version() -> str:
    try:
        from . import __version__
        return __version__
    except Exception:
        return "unknown"


# ---------------------------------------------------------------- REPL
def _ask_interactive(question, options, default=None):
    """Ask a simple multiple-choice question in the terminal. Returns the
    chosen option string, or None if the terminal is non-interactive."""
    if not sys.stdin.isatty():
        return None
    labels = []
    for i, opt in enumerate(options, 1):
        mark = " (current)" if default and opt == default else ""
        labels.append(f"  {i}) {opt}{mark}")
    prompt = (f"\n  {question}\n" + "\n".join(labels)
              + f"\n  Enter a number"
              + (f" or press Enter to keep '{default}'" if default else "")
              + ": ")
    try:
        raw = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return None
    if not raw:
        return default if default else options[0] if options else None
    if raw.isdigit():
        i = int(raw) - 1
        if 0 <= i < len(options):
            return options[i]
    for opt in options:
        if opt.lower() == raw:
            return opt
    return None



def _farewell():
    try:
        t = usage.snapshot(0)["totals"]
        stats = f"{t['req']} model calls" + (f", {t['prompt_tokens'] + t['completion_tokens']:,} tokens" if t["req"] else "")
    except Exception:
        stats = ""
    print("\n " + term.gradient("omni", bold=True) + term.paint("  see you soon" + (f" · {stats}" if stats else ""), "faint"))


def _print_help():
    print("\n " + term.gradient("omni", bold=True) + " " + term.paint(_version() + "  ·  commands", "faint"))
    groups = [
        ("Chat", [("/undo", "drop the last exchange"), ("/retry", "run your last message again"),
                  ("/reset", "clear the conversation"), ("/bg <task>", "run a task in the background"),
                  ("/jobs  /kill <id>", "manage background tasks"), ("/exit", "quit")]),
        ("Keys and models", [("/providers", "one line per provider pool"), ("/keys [pool]", "every key with its health"),
                             ("/add <name> <key> [model] [url]", "add a key (presets: gemini, openrouter, groq, openai, ...)"),
                             ("/addkeys <pool> <k> <k>...", "add many keys at once"), ("/models [pool] [filter]", "models a provider offers"),
                             ("/model [pool] <model>", "choose the model"), ("/fallback <pool> a,b", "models to try when one is exhausted"),
                             ("/strategy  /modelmode", "rotation strategy, manual or auto model choice"),
                             ("/test [key|pool|all]", "make a real test call"), ("/revive", "clear every cooldown")]),
        ("Learning", [("/learn", "what Omni has learned: skills, memory, lessons"), ("/skills [...]", "list or manage saved skills"),
                      ("/memory [...]", "facts and notes"), ("/reflect on|off", "toggle learning after hard tasks")]),
        ("Safety and setup", [("/auto [on|off]", "approve tools automatically for this session"), ("/bgauto [on|off]", "run shell commands in the background"),
                              ("/workspace [path]", "show or change the working folder"), ("/config [key=value]", "runtime settings, saved to .env"),
                              ("/mcp [...]", "connect external tool servers"), ("/usage", "model calls, failures, tokens")]),
    ]
    w = max(len(c) for _, rows in groups for c, _ in rows) + 2
    for title, rows in groups:
        print("\n " + term.paint(title, "accent", bold=True))
        for c, d in rows:
            print("   " + term.paint(c.ljust(w), "ink") + term.paint(d, "muted"))
    print("\n " + term.paint("Anything else is sent to Omni as a task. Tab completes commands; Ctrl+C interrupts a running task.", "faint"))


def _print_usage():
    snap = usage.snapshot(0)
    t = snap["totals"]
    print(term.kv([("calls", f"{t['req']}  ({t['ok']} ok, {t['fail']} failed)"),
                   ("tokens", f"{t['prompt_tokens']:,} in / {t['completion_tokens']:,} out")], key_w=8))
    rows = snap["rows"][:8]
    if rows:
        print()
        for r in rows:
            bar = term.paint("●", "ok" if not r.get("fail") else "warn")
            print(f"  {bar} {r['pool']}/{r['model']}  {term.paint(str(r['req']) + ' req · ' + str(r.get('fail', 0)) + ' failed · ' + str(r.get('avg_ms', 0)) + ' ms', 'faint')}")


def _print_learn(cfg):
    from . import learnlog
    from .tools import skills as _sk, memory as _mem
    try:
        sk = _sk._list_files(cfg)
    except Exception:
        sk = []
    facts = notes = 0
    try:
        with _mem._get_db(cfg) as conn:
            facts = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            notes = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    except Exception:
        pass
    print(term.kv([("skills", f"{len(sk)}  ({sum(1 for r in sk if r['source'] == 'auto')} learned by Omni)"),
                   ("memory", f"{facts} facts, {notes} notes"),
                   ("learning", "on" if getattr(cfg, "reflect", True) else "off (/reflect on)")], key_w=9))
    ev = learnlog.recent(cfg, 8)
    if ev:
        print("\n " + term.paint("Recently learned", "accent", bold=True))
        for e in ev:
            ago = int(time.time() - e["t"])
            when = f"{ago // 3600}h" if ago >= 3600 else f"{ago // 60}m" if ago >= 60 else f"{ago}s"
            print(f"   {term.paint(when.rjust(4), 'faint')}  {term.paint(e['kind'].replace('_', ' '), 'muted')}  {e['text']}")
    top = sorted(sk, key=lambda r: -r["uses"])[:5]
    if top:
        print("\n " + term.paint("Skills", "accent", bold=True))
        for r in top:
            print(f"   {term.paint(r['name'].ljust(24), 'ink')}{term.paint('×' + str(r['uses']), 'faint')}  {r['description'][:60]}")


def chat_repl(cfg):
    global _current_cfg
    _current_cfg = cfg
    _setup_readline()
    _setup_completion()
    pm = cfg.providers
    pools = pm.pool_names()

    _print_banner(pm, pools)
    if pm.load_error:
        print(_box("Warning", pm.load_error, color=C.AMBER) + "\n")
    if _NO_COLOR:
        if os.name == "nt":
            print(_w("  (colors disabled — this console cannot handle ANSI escapes; "
                     "use Windows Terminal or PowerShell for the full look)", C.GRAY))

    hist = loop.new_history(cfg)
    jobs = {}

    def launch_bg(text):
        job_id = str(len(jobs) + 1)
        while job_id in jobs:
            job_id = str(int(job_id) + 1)
        stop = threading.Event()
        done = threading.Event()
        out = []

        def run():
            try:
                result = loop.run(cfg, loop.new_history(cfg), text,
                                  on_event=lambda k, t="", **e: out.append(t) if t else None,
                                  cancel=stop)
                out.append(result)
            except Exception as e:
                out.append(f"[error] {e}")
            finally:
                out.append("[done]")
                done.set()

        t = threading.Thread(target=run, daemon=True, name=f"omni-bg-{job_id}")
        jobs[job_id] = {"stop": stop, "out": out, "thread": t, "label": text[:60], "done": done}
        t.start()
        return job_id

    def _bg_monitor(job_id, rec):
        rec["done"].wait()
        time.sleep(0.05)
        tail = [x for x in rec["out"] if x and x != "[done]"]
        first = (tail[-1] if tail else "")[:100].replace("\n", " ")
        try:
            sys.stderr.write("\n" + _w(f"[bg {job_id} done] {first}", C.GREEN) + "\n")
            sys.stderr.flush()
        except Exception:
            pass

    marks: list[int] = []          # history length before each turn (for /undo, /retry)
    last_q = {"t": ""}
    spinner_frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    if _NO_COLOR:
        spinner_frames = ["|", "/", "-", "\\"]
    spin = {"i": 0, "line": ""}

    def _clear_status():
        if spin["line"]:
            try:
                sys.stderr.write("\r" + " " * len(spin["line"]) + "\r")
                sys.stderr.flush()
            except Exception:
                pass
            spin["line"] = ""

    def _draw_status(text):
        _clear_status()
        line = f"  {_w(spinner_frames[spin['i'] % len(spinner_frames)], C.ORANGE)} {_w(text, C.GRAY)}"
        spin["i"] += 1
        spin["line"] = line
        try:
            sys.stderr.write("\r" + line)
            sys.stderr.flush()
        except Exception:
            pass

    st = {"streamed": False, "any": False, "raw": "", "last_streamed": False}
    calls = {}                       # tool call id -> (name, args summary, start time)

    def _args_summary(raw, limit=64):
        try:
            d = json.loads(raw or "{}")
            if isinstance(d, dict):
                raw = "  ".join(f"{k}={str(v).replace(chr(10), ' ')}" for k, v in d.items())
        except Exception:
            pass
        raw = (raw or "").replace("\n", " ")
        return raw if len(raw) <= limit else raw[:limit - 1] + "…"

    def _close_line():
        if st["streamed"]:
            sys.stdout.write("\n")
            sys.stdout.flush()
            st["streamed"] = False

    def _cli_event(kind, text="", **extra):
        try:
            if kind == "assistant_delta":
                if not st["streamed"]:
                    _clear_status()
                    if not st["any"]:
                        print()
                    sys.stdout.write("  ")
                st["streamed"] = st["any"] = True
                st["raw"] += text or ""
                sys.stdout.write((text or "").replace("\n", "\n  "))
                sys.stdout.flush()
                return
            if kind == "assistant_reset":
                _close_line()
                if st["any"]:
                    print(term.paint("  ↻ switched provider mid-reply, restarting the answer", "warn"))
                st["any"], st["raw"] = False, ""
                return
            if kind in ("assistant", "final") and st["any"]:
                _close_line()
                _rerender_streamed()
                st["any"] = False
                return
            _close_line()
            if kind == "tool" and st["any"]:          # text streamed before this tool call: format it now
                _rerender_streamed()
                st["any"] = False
            if kind == "tool":
                _clear_status()
                name = extra.get("name") or "tool"
                calls[extra.get("id") or name] = (name, _args_summary(text), time.time())
                _draw_status(f"{name}  {_args_summary(text, 50)}")
            elif kind == "tool_stream":
                _clear_status()
                sys.stdout.write(term.paint(text, "faint"))
                sys.stdout.flush()
            elif kind == "tool_result":
                _clear_status()
                name, argsum, t0 = calls.pop(extra.get("id") or extra.get("name"), (extra.get("name") or "tool", "", time.time()))
                ok = extra.get("ok", True)
                dt = time.time() - t0
                node = term.paint("●", "ok" if ok else "bad")
                line = f"  {node} {term.paint(name, 'ink', bold=True)}  {term.paint(argsum, 'faint')}"
                line += "  " + term.paint(f"{dt:.1f}s", "faint")
                print(line)
                if not ok and text:
                    first = text.strip().splitlines()[0][:term.term_width() - 8]
                    print(f"    {term.paint(first, 'bad')}")
            elif kind == "notice":
                _clear_status()
                print(f"  {term.paint('✦' if str(text).startswith('✦') else '↪', 'warn')} {term.paint(str(text).lstrip('✦ '), 'warn')}")
            elif kind == "progress":
                title = extra.get("title") or text or "working"
                detail = extra.get("detail") or ""
                _draw_status(f"{title}  {term.paint(detail, 'faint')}".strip())
            elif kind == "route":
                _clear_status()
                tag = " (fallback)" if extra.get("fallback") else ""
                print(term.paint(f"  ◆ {extra.get('provider', '')} · {extra.get('model', '')}{tag}", "faint"))
                if st["any"]:
                    st["after"] = st.get("after", 0) + 1
            elif kind == "assistant" and text.strip():
                _clear_status()
                print()
                print(term.render_markdown(text.strip()))
            elif kind == "verify":
                _clear_status()
                print()
                print(_box("⚠ Unverified claims", text, color=C.AMBER))
            elif kind == "error":
                _clear_status()
                print()
                print(_box("✗ Error", text, color=C.RED), file=sys.stderr)
        except Exception:
            try:
                print(text)
            except Exception:
                pass

    def _rerender_streamed():
        """Replace the raw streamed text with a formatted version (when it fits on screen)."""
        raw = st["raw"].strip("\n")
        st["raw"] = ""
        extra_rows = st.get("after", 0)
        st["after"] = extra_rows
        if term.MODE == "none" or not sys.stdout.isatty() or not raw:
            return
        if not re.search(r"(^#{1,4} |```|^\s*[-*] |^\s*\d+\. |\*\*|`|^\|.*\||^>)", raw, re.M):
            return                                                  # plain prose: nothing to improve
        try:
            cols, rows = shutil.get_terminal_size((100, 30))
        except Exception:
            return
        n = term.visual_rows(raw, cols) + 1 + st.pop("after", 0)    # + newline + lines printed after the text
        if n >= rows - 3:
            return
        sys.stdout.write(f"\033[{n}A\033[J")
        sys.stdout.write(term.render_markdown(raw) + "\n")
        sys.stdout.flush()

    while True:
        try:
            q = input(_w("\n❯ ", C.ORANGE, bold=True)).strip()
        except (EOFError, KeyboardInterrupt):
            _clear_status()
            _farewell()
            return
        if not q:
            continue

        if q in ("/exit", "/quit"):
            running_agents = any(j["thread"].is_alive() for j in jobs.values())
            from .tools import shell as _shell_mod
            running_shells = [d for d in _shell_mod.list_detached() if d["alive"]]
            if running_agents or running_shells:
                print(_w("(some background jobs are still running - use /kill N first if you want them gone)", C.GRAY))
            _farewell()
            return

        if q == "/reset":
            hist = loop.new_history(cfg)
            marks.clear()
            print(_w("history cleared", C.GREEN))
            continue

        if q == "/jobs":
            from .tools import shell as _shell_mod
            detached = _shell_mod.list_detached()
            if not jobs and not detached:
                print(_w("no background jobs", C.GRAY))
                continue
            lines = []
            for jid, j in jobs.items():
                status = "running" if j["thread"].is_alive() else "done"
                tail = "".join(j["out"])[-200:].replace("\n", " ")
                lines.append(f"agent {jid}: {status}  {j['label']}  {tail}")
            for d in detached:
                status = "running" if d["alive"] else "exited"
                started = time.strftime("%H:%M:%S", time.localtime(d["started"]))
                lines.append(f"shell {d['id']}: {status}  started {started}  {d['cmd'][:70]}  log={d['log']}")
            print(_box("Background jobs", "\n".join(lines), color=C.CYAN))
            continue

        if q.startswith("/kill "):
            jid = q[6:].strip()
            if jid in jobs:
                jobs[jid]["stop"].set()
                print(_w(f"kill signal sent to agent job {jid}", C.GREEN))
                continue
            from .tools import shell as _shell_mod
            print(_w(_shell_mod.kill_detached(jid), C.GREEN))
            continue

        if q.startswith("/bg "):
            text = q[4:].strip()
            if not text:
                print(_w("usage: /bg <task>", C.AMBER))
                continue
            jid = launch_bg(text)
            threading.Thread(target=_bg_monitor, args=(jid, jobs[jid]),
                             daemon=True, name=f"omni-bg-monitor-{jid}").start()
            print(_w(f"started job {jid} in background; /jobs to check, /kill {jid} to stop", C.GREEN))
            continue

        if q == "/help":
            _print_help()
            continue
        if q == "/usage":
            _print_usage()
            continue
        if q == "/learn":
            _print_learn(cfg)
            continue
        if q.startswith("/reflect"):
            arg = q.split()[1:] and q.split()[1].lower()
            if arg in ("on", "off"):
                cfg.reflect = arg == "on"
            print(f"  learning after hard tasks: {'on' if getattr(cfg, 'reflect', True) else 'off'}")
            continue
        if q == "/undo":
            if not marks:
                print(_box("Undo", "Nothing to undo.", color=C.BLUE))
            else:
                n = marks.pop()
                dropped = max(0, len(hist) - n)
                del hist[n:]
                print(_box("Undo", f"Removed the last exchange ({dropped} messages). Files the agent changed are NOT reverted.", color=C.BLUE))
            continue
        if q == "/retry":
            if not marks or not last_q["t"]:
                print(_box("Retry", "Nothing to retry yet.", color=C.BLUE))
                continue
            del hist[marks.pop():]
            q = last_q["t"]
            print(_w(f"  ↻ retrying: {q[:90]}", C.GRAY))
        elif not q.startswith("/"):
            last_q["t"] = q
        if q.startswith("/"):
            out = commands.handle(cfg, q, interactive=_ask_interactive)
            if out:
                title = q.split()[0].lstrip("/").capitalize() or "Command"
                print(_box(title, out, color=C.BLUE))
            continue

        try:
            _clear_status()
            print()
            t0 = time.time()
            marks.append(len(hist))
            st["any"] = st["streamed"] = False
            final = loop.run(cfg, hist, q, on_event=_cli_event)
            _clear_status()
            elapsed = time.time() - t0
            streamed_final = st["any"]
            _close_line()
            if streamed_final:
                _rerender_streamed()
            st["any"] = st["streamed"] = False
            footer = f"{elapsed:.1f}s"
            try:
                tot = usage.snapshot(0)["totals"]
                footer += f" · {tot['req']} calls this session"
            except Exception:
                pass
            if streamed_final and not str(final).startswith("["):
                print(term.paint(f"\n  {footer}", "faint"))
            else:
                print()
                print(term.render_markdown(str(final)))
                print(term.paint(f"\n  {footer}", "faint"))
        except llm.LLMError as e:
            _clear_status()
            print()
            print(_box("✗ Gateway error", str(e), color=C.RED), file=sys.stderr)
        except KeyboardInterrupt:
            _clear_status()
            print(_w("\n(interrupted)", C.AMBER))


def main():
    term.setup_stdio()
    ap = argparse.ArgumentParser(prog="omni-agent")
    ap.add_argument("--version", action="version",
                    version=f"omni-agent {_version()}",
                    help="print the version and exit")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("chat", help="interactive terminal session (default when no GUI)")
    u = sub.add_parser("ui", help="open the web UI (chat + keys + models)")
    u.add_argument("--host", default="127.0.0.1", help="keep 127.0.0.1 unless you know why not")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--no-browser", action="store_true")
    g = sub.add_parser("gateway", help="run only the OpenAI/Anthropic-compatible gateway (OmniRoute-style proxy)")
    g.add_argument("--host", default=os.environ.get("AGENT_GATEWAY_HOST", "127.0.0.1"),
                   help="127.0.0.1 (default) or 0.0.0.0 to share on your network (then set AGENT_GATEWAY_KEY)")
    g.add_argument("--port", type=int, default=0, help="default 20128")
    sub.add_parser("telegram", help="chat with Omni from Telegram (needs TELEGRAM_BOT_TOKEN + TELEGRAM_ALLOWED_USERS)")
    r = sub.add_parser("run", help="one-shot task, then exit")
    r.add_argument("prompt", nargs="?")
    r.add_argument("-f", "--file", help="read the task from a file (e.g. workflows/daily.md)")
    s = sub.add_parser("schedule", help="repeat a task on an interval")
    s.add_argument("-f", "--file", required=True)
    s.add_argument("--every", type=int, required=True, help="seconds between runs")
    c = sub.add_parser("check", help="test the primary pool (--all = every key)")
    c.add_argument("--all", action="store_true")
    d = sub.add_parser("doctor", help="check that this install is complete")
    d.add_argument("--json", action="store_true")
    m = sub.add_parser("models", help="list models a pool offers: omni models [pool] [filter]")
    m.add_argument("rest", nargs="*")
    pv = sub.add_parser("provider", help="manage keys: list | add | addkeys | model | models | fallback | strategy | use | order | remove | test | revive")
    pv.add_argument("rest", nargs="*")
    ap.add_argument("--terminal", action="store_true",
                    help="skip the launcher and go straight to the terminal chat")
    ap.add_argument("--no-gui", action="store_true",
                    help="same as --terminal (alias, for scripts)")
    a = ap.parse_args()
    if a.cmd == "doctor":
        from . import doctor
        sys.exit(doctor.run(a.json))
    cfg = config.load()

    if cfg.providers.load_error:
        print(_w("WARNING: " + cfg.providers.load_error, C.AMBER), file=sys.stderr)

    if a.cmd is None:
        if a.terminal or a.no_gui or not _tk_available():
            return chat_repl(cfg)
        try:
            from .launcher import run_launcher
            return run_launcher(cfg)
        except Exception as e:
            print(_w(f"[launcher unavailable: {e}] falling back to terminal chat", C.AMBER) + "\n", file=sys.stderr)
            return chat_repl(cfg)

    if a.cmd == "chat":
        return chat_repl(cfg)
    if a.cmd == "ui":
        from .web.server import serve
        return serve(cfg, a.host, a.port, open_browser=not a.no_browser)
    if a.cmd == "telegram":
        from . import telegram as _tg
        try:
            bot = _tg.from_env(cfg)
        except ValueError as e:
            print(_w(f"[telegram] {e}", C.RED), file=sys.stderr)
            sys.exit(2)
        print(_box("Omni on Telegram", "Starting… message your bot to begin. Ctrl+C to stop.", color=C.GREEN))
        try:
            bot.run_forever()
        except KeyboardInterrupt:
            bot.stop.set()
            print("\nbye")
        except RuntimeError as e:
            print(_w(f"[telegram] {e}", C.RED), file=sys.stderr)
            sys.exit(1)
        return
    if a.cmd == "gateway":
        from . import gateway as _gateway
        gw = _gateway.get(cfg, a.host, a.port or None)
        gw.start()
        print(_box("Omni Gateway", f"OpenAI-compatible:    {gw.url}\n"
                   f"Anthropic-compatible: {gw.url.rsplit('/v1', 1)[0]}   (set base URL; endpoint /v1/messages)\n"
                   f"Models:               {gw.url}/models\n"
                   f"Keys in pools:        {sum(len(p['keys']) for p in cfg.providers.summary())}\n"
                   f"Auth:                 {'API key required' if (gw.store.data.get('keys') or gw.master_key) else 'open (loopback only)'}\n"
                   "Ctrl+C to stop.", color=C.GREEN))
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            gw.stop()
            from . import usage as _usage
            _usage.flush()
            print("\nbye")
        return
    if a.cmd == "check":
        out = commands.test(cfg, "all" if a.all else None)
        print(_box("Key check", out, color=C.BLUE))
        for e in cfg.providers.summary()[:1] if not a.all else cfg.providers.summary():
            ok = llm.model_listed(cfg, e["pool"], e["model"])
            if ok is False:
                print(_w(f"WARNING: model '{e['model']}' is not in {e['pool']}'s model list. Run: omni models {e['pool']}", C.AMBER))
        if "FAILED" in out and not a.all:
            sys.exit(1)
        return
    if a.cmd == "models":
        out = commands.handle(cfg, "/models " + " ".join(a.rest), interactive=None)
        print(_box("Models", out, color=C.BLUE))
        return
    if a.cmd == "provider":
        import shlex
        r = a.rest or ["list"]
        out = commands.handle(cfg, "/" + " ".join(shlex.quote(x) for x in r), interactive=None)
        print(_box("Providers", out, color=C.BLUE))
        return
    if a.cmd == "run":
        task = open(a.file, encoding="utf-8").read() if a.file else a.prompt
        if not task:
            ap.error("give a prompt or -f file")
        try:
            print(term.render_markdown(str(loop.run(cfg, loop.new_history(cfg), task, on_event=_cli_event_run))))
        except llm.LLMError as e:
            print(_w(f"[gateway error] {e}", C.RED), file=sys.stderr)
            sys.exit(1)
        return
    if a.cmd == "schedule":
        task = open(a.file, encoding="utf-8").read()
        while True:
            print("\n" + _rule(time.strftime("%F %T") + "  running " + a.file))
            try:
                print(term.render_markdown(str(loop.run(cfg, loop.new_history(cfg), task, on_event=_cli_event_run))))
            except Exception as e:
                print(_w("run failed: " + str(e), C.RED))
            time.sleep(a.every)


def _cli_event_run(kind, text="", **extra):
    if kind == "tool":
        name = extra.get("name") or "tool"
        args = (text or "").replace("\n", " ")[:90]
        print(f"  {term.paint('●', 'muted')} {term.paint(name, 'ink', bold=True)}  {term.paint(args, 'faint')}")
    elif kind == "tool_stream":
        sys.stdout.write(term.paint(text, "faint"))
        sys.stdout.flush()
    elif kind == "tool_result":
        if not extra.get("ok", True):
            first = (text or "").strip().splitlines()[:1]
            print(f"    {term.paint(first[0][:100] if first else 'failed', 'bad')}")
    elif kind == "notice":
        print(f"  {term.paint('↪ ' + str(text), 'warn')}")
    elif kind == "route":
        print(term.paint(f"  ◆ {extra.get('provider', '')} · {extra.get('model', '')}", "faint"))
    elif kind == "assistant" and text.strip():
        print()
        print(term.render_markdown(text.strip()))
    elif kind == "verify":
        print(_box("⚠ Unverified claims", text, color=C.AMBER))
    elif kind == "error":
        print(_box("✗ Error", text, color=C.RED), file=sys.stderr)


def _tk_available() -> bool:
    try:
        import tkinter  # noqa: F401
        return True
    except Exception:
        return False


if __name__ == "__main__":
    main()