# agent/tools/memory.py
import json
import re
import sqlite3
import time
import os
from contextlib import contextmanager
from pathlib import Path
from .registry import tool, get_run
from .. import logs

# Optional semantic memory. It needs `lancedb` + `openai` AND an explicit
# AGENT_EMBEDDING_MODEL — most chat gateways have no /embeddings route, and
# silently calling one on every save/search (as earlier versions did) only
# adds latency and error noise. Without the env var, full-text search is
# used, which is what most people want.
try:
    import lancedb
    from openai import OpenAI
    _HAS_VECTOR_LIBS = True
except ImportError:
    _HAS_VECTOR_LIBS = False


def _vector_enabled() -> bool:
    return _HAS_VECTOR_LIBS and bool(os.environ.get("AGENT_EMBEDDING_MODEL", "").strip())


# Back-compat name used by older code paths.
HAS_VECTOR = _HAS_VECTOR_LIBS


def _open_db(cfg):
    db_path = cfg.data_dir / "memory.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _get_db(cfg):
    """Yield a connection and always close it."""
    conn = _open_db(cfg)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT DEFAULT (datetime('now', 'localtime')),
            content TEXT NOT NULL,
            category TEXT DEFAULT 'event'
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS facts (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    """)
    _ensure_fts(conn)
    legacy_file = cfg.data_dir / "memory.jsonl"
    if legacy_file.exists():
        try:
            with open(legacy_file, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                        conn.execute(
                            "INSERT INTO memories (timestamp, content) VALUES (?, ?)",
                            (data.get("t"), data.get("text"))
                        )
                    except (json.JSONDecodeError, sqlite3.Error):
                        continue
            conn.commit()
            legacy_file.rename(cfg.data_dir / "memory.jsonl.bak")
        except Exception as e:
            logs.warn(f"memory migration failed: {e}")
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------- full-text search
_FTS_OK = {}


def _ensure_fts(conn):
    """Create FTS5 mirrors of `memories` and the session index (idempotent)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS session_msgs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            idx INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            ts TEXT DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS session_msgs_sid ON session_msgs(session_id, idx)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS session_meta (
            session_id TEXT PRIMARY KEY,
            title TEXT DEFAULT '',
            n INTEGER DEFAULT 0,
            updated_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    """)
    try:
        conn.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
            content, content='memories', content_rowid='id', tokenize='porter unicode61')""")
        conn.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS session_fts USING fts5(
            content, content='session_msgs', content_rowid='id', tokenize='porter unicode61')""")
        for tbl, fts in (("memories", "memories_fts"), ("session_msgs", "session_fts")):
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {tbl}_ai AFTER INSERT ON {tbl} BEGIN
                INSERT INTO {fts}(rowid, content) VALUES (new.id, new.content); END""")
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {tbl}_ad AFTER DELETE ON {tbl} BEGIN
                INSERT INTO {fts}({fts}, rowid, content) VALUES('delete', old.id, old.content); END""")
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {tbl}_au AFTER UPDATE ON {tbl} BEGIN
                INSERT INTO {fts}({fts}, rowid, content) VALUES('delete', old.id, old.content);
                INSERT INTO {fts}(rowid, content) VALUES (new.id, new.content); END""")
        # Back-fill rows that pre-date the index (first run after an upgrade).
        for tbl, fts in (("memories", "memories_fts"), ("session_msgs", "session_fts")):
            n_src = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            if n_src:
                n_idx = conn.execute(f"SELECT COUNT(*) FROM {fts}_docsize").fetchone()[0]
                if n_idx != n_src:
                    conn.execute(f"INSERT INTO {fts}({fts}) VALUES('rebuild')")
        conn.commit()
        _FTS_OK["ok"] = True
    except sqlite3.OperationalError as e:
        _FTS_OK["ok"] = False
        logs.warn(f"memory: FTS5 unavailable ({e}); falling back to LIKE search")


def _fts_expr(query, mode="and"):
    toks = re.findall(r"\w+", (query or "").lower(), re.UNICODE)
    toks = [t for t in toks if t]
    if not toks:
        return ""
    parts = [f'"{t}"*' if len(t) >= 3 else f'"{t}"' for t in toks[:12]]
    return (" OR " if mode == "or" else " AND ").join(parts)


def _fts_search(conn, table, fts, query, limit=20, cols="", where="", params=()):
    """Ranked FTS5 search; tries AND, then OR. Returns sqlite rows or None."""
    if not _FTS_OK.get("ok"):
        return None
    for mode in ("and", "or"):
        expr = _fts_expr(query, mode)
        if not expr:
            return []
        try:
            rows = conn.execute(
                f"SELECT {cols} FROM {fts} JOIN {table} ON {table}.id = {fts}.rowid "
                f"WHERE {fts} MATCH ? {where} ORDER BY bm25({fts}) LIMIT ?",
                (expr, *params, limit)).fetchall()
        except sqlite3.OperationalError:
            return None
        if rows:
            return rows
    return []


def _get_vector_db(cfg):
    if not _vector_enabled():
        return None
    db_path = cfg.data_dir / "lancedb"
    db = lancedb.connect(db_path)
    if "memories" not in db.table_names():
        return db
    return db.open_table("memories")


def _get_embeddings(cfg, texts):
    """Get embeddings using OpenAI-compatible API."""
    api_key = os.environ.get("AGENT_API_KEY", cfg.api_key)
    base_url = os.environ.get("AGENT_BASE_URL", cfg.base_url)
    model = os.environ.get("AGENT_EMBEDDING_MODEL", "text-embedding-3-small")

    client = OpenAI(api_key=api_key, base_url=base_url)
    try:
        response = client.embeddings.create(input=texts, model=model)
        return [item.embedding for item in response.data]
    except Exception as e:
        logs.warn(f"embedding request failed: {e}")
        return None


def _normalise(text):
    """Lowercase + collapse whitespace, for dedupe comparison."""
    return " ".join((text or "").lower().split())


def _recent_dupe(cfg, text, window=20):
    """Return True if `text` (normalised) already exists in the last `window`
    memories. Cheap local dedupe so auto-save doesn't pile up near-identical
    entries."""
    target = _normalise(text)
    if not target:
        return False
    with _get_db(cfg) as conn:
        rows = conn.execute(
            "SELECT content FROM memories ORDER BY id DESC LIMIT ?", (window,)
        ).fetchall()
    return any(_normalise(r["content"]) == target for r in rows)


@tool("memory_save", "Save a durable fact/preference/note for future sessions.",
      {"text": {"type": "string"}}, ["text"])
def memory_save(cfg, text):
    # Local dedupe: skip if an identical (normalised) entry was saved recently.
    if _recent_dupe(cfg, text):
        return "skipped (duplicate of a recent memory)"
    with _get_db(cfg) as conn:
        with conn:
            conn.execute("INSERT INTO memories (content) VALUES (?)", (text,))

    if _vector_enabled():
        try:
            embeddings = _get_embeddings(cfg, [text])
            if embeddings:
                db = lancedb.connect(cfg.data_dir / "lancedb")
                table_name = "memories"
                data = [{
                    "vector": embeddings[0],
                    "text": text,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M")
                }]
                if table_name in db.table_names():
                    table = db.open_table(table_name)
                    table.add(data)
                else:
                    db.create_table(table_name, data=data)
        except Exception as e:
            logs.warn(f"vector save failed: {e}")

    return "saved"


@tool("memory_search",
      "Search saved memory by keywords or semantic meaning. Returns up to 20 matches.",
      {"query": {"type": "string"}}, ["query"])
def memory_search(cfg, query=""):
    if not query:
        with _get_db(cfg) as conn:
            rows = conn.execute(
                "SELECT timestamp, content FROM memories ORDER BY id DESC LIMIT 20"
            ).fetchall()
        if not rows:
            return "(no memory yet)"
        return "\n".join(f"[{r['timestamp']}] {r['content']}" for r in reversed(rows))

    if _vector_enabled():
        try:
            embedding = _get_embeddings(cfg, [query])
            if embedding:
                db = lancedb.connect(cfg.data_dir / "lancedb")
                if "memories" in db.table_names():
                    table = db.open_table("memories")
                    results = table.search(embedding[0]).limit(20).to_list()
                    if results:
                        lines = [f"[{r['timestamp']}] {r['text']}" for r in results]
                        return "\n".join(lines)
        except Exception as e:
            logs.warn(f"vector search failed: {e}")

    with _get_db(cfg) as conn:
        rows = _fts_search(conn, "memories", "memories_fts", query, 20,
                           cols="memories.timestamp AS timestamp, memories.content AS content")
        if rows is None:      # FTS5 missing: substring fallback
            words = query.lower().split()
            placeholders = " AND content LIKE ?" * len(words)
            rows = conn.execute(
                f"SELECT timestamp, content FROM memories WHERE 1=1 {placeholders} ORDER BY id ASC LIMIT 20",
                [f"%{w}%" for w in words]).fetchall()
        toks = [t for t in re.findall(r"\w+", query.lower()) if len(t) >= 3][:6]
        facts = []
        if toks:
            clause = " OR ".join(["lower(key) LIKE ? OR lower(value) LIKE ?"] * len(toks))
            fparams = [x for t in toks for x in (f"%{t}%", f"%{t}%")]
            facts = conn.execute(f"SELECT key, value FROM facts WHERE {clause} LIMIT 10",
                                 fparams).fetchall()

    if not rows and not facts:
        return "no matches"

    lines = [f"[{r['timestamp']}] {r['content']}" for r in rows]
    if facts:
        lines.append("-- facts --")
        lines += [f"{f['key']}: {f['value']}" for f in facts]
    return "\n".join(lines)


@tool("memory_store_fact", "Store a structured fact or preference (e.g. 'user_name', 'theme').",
      {"key": {"type": "string"}, "value": {"type": "string"}}, ["key", "value"])
def memory_store_fact(cfg, key, value):
    key = (key or "").strip()
    value = (value or "").strip()
    if not key:
        return "ERROR: key is required"
    with _get_db(cfg) as conn:
        # 1. Exact-key replace (idempotent).
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO facts (key, value, updated_at) "
                "VALUES (?, ?, datetime('now', 'localtime'))",
                (key, value),
            )
        # 2. Near-identical merge: same family prefix (always_/never_/
        #    prefer_/preference_) with an identical normalised value.
        #    Keep the first-seen key, delete the duplicates. This is
        #    what stops always_use_black / prefer_use_black from both
        #    piling into the system prompt.
        dupes = []
        family = key.split("_", 1)[0]
        if family in ("always", "never", "prefer", "preference", "note"):
            rows = conn.execute(
                "SELECT key, value FROM facts WHERE key LIKE ?",
                (family + "\\_%",),
            ).fetchall()
            norm = _normalise(value)
            dupes = [r["key"] for r in rows
                     if r["key"] != key and _normalise(r["value"]) == norm]
            if dupes:
                with conn:
                    conn.executemany(
                        "DELETE FROM facts WHERE key = ?",
                        [(k,) for k in dupes],
                    )
    return f"Fact '{key}' stored." + (f" (merged {len(dupes)})" if dupes else "")


@tool("memory_get_fact", "Retrieve a specific structured fact by its key.",
      {"key": {"type": "string"}}, ["key"])
def memory_get_fact(cfg, key):
    with _get_db(cfg) as conn:
        row = conn.execute("SELECT value FROM facts WHERE key = ?", (key,)).fetchone()
    if row:
        return row["value"]
    return "Fact not found."


@tool("memory_list_facts", "List all stored structured facts.", {}, [])
def memory_list_facts(cfg):
    with _get_db(cfg) as conn:
        rows = conn.execute("SELECT key, value FROM facts ORDER BY key ASC").fetchall()
    if not rows:
        return "No facts stored."
    return "\n".join(f"{r['key']}: {r['value']}" for r in rows)


@tool("memory_delete",
      "Delete a specific memory by its numeric id, timestamp, or content substring. "
      "If multiple matches are found, it returns the IDs for clarification.",
      {"query": {"type": "string"}}, ["query"])
def memory_delete(cfg, query):
    q = (query or "").strip()
    if not q:
        return "No query provided."

    with _get_db(cfg) as conn:
        # Numeric id: delete that exact row.
        row = None
        if q.isdigit():
            row = conn.execute(
                "SELECT id, timestamp, content FROM memories WHERE id = ?", (int(q),)
            ).fetchone()
        if row is None:
            # Exact content match (what the UI sends), then LIKE fallback.
            rows = conn.execute(
                "SELECT id, timestamp, content FROM memories WHERE content = ?",
                (q,)
            ).fetchall()
            if not rows:
                rows = conn.execute(
                    "SELECT id, timestamp, content FROM memories WHERE content LIKE ? OR timestamp LIKE ?",
                    (f"%{q}%", f"%{q}%")
                ).fetchall()
            if not rows:
                return f"No memories found matching '{q}'."
            if len(rows) > 1:
                lines = [f"ID {r['id']} [{r['timestamp']}]: {r['content']}" for r in rows]
                return "Multiple matches found. Please specify the ID to delete:\n" + "\n".join(lines)
            row = rows[0]

        target_id, target_content = row["id"], row["content"]
        with conn:
            conn.execute("DELETE FROM memories WHERE id = ?", (target_id,))

    if _vector_enabled():
        try:
            db = lancedb.connect(cfg.data_dir / "lancedb")
            if "memories" in db.table_names():
                table = db.open_table("memories")
                table.delete(f"text = {json.dumps(target_content)}")
        except Exception as e:
            logs.warn(f"vector delete failed: {e}")

    return f"Deleted memory: [{row['timestamp']}] {target_content}"


@tool("memory_delete_fact", "Delete a specific structured fact by its key.",
      {"key": {"type": "string"}}, ["key"])
def memory_delete_fact(cfg, key):
    with _get_db(cfg) as conn:
        with conn:
            cursor = conn.execute("DELETE FROM facts WHERE key = ?", (key,))
            if cursor.rowcount > 0:
                return f"Fact '{key}' deleted."
    return f"Fact '{key}' not found."


@tool("memory_clear_all", "WIPE ALL MEMORY (both facts and events). Use with extreme caution.", {}, [])
def memory_clear_all(cfg):
    with _get_db(cfg) as conn:
        with conn:
            conn.execute("DELETE FROM memories")
            conn.execute("DELETE FROM facts")

    if _vector_enabled():
        try:
            db = lancedb.connect(cfg.data_dir / "lancedb")
            if "memories" in db.table_names():
                db.drop_table("memories")
        except Exception as e:
            logs.warn(f"vector clear failed: {e}")

    return "All memories and facts have been wiped."


def _bounded(lines, max_chars):
    """Keep whole lines, newest first, until the budget is spent."""
    out, used = [], 0
    for ln in lines:
        ln = ln if len(ln) <= 400 else ln[:397] + "…"
        if used + len(ln) + 1 > max_chars:
            break
        out.append(ln)
        used += len(ln) + 1
    return out


def recent(cfg, n=15, max_chars=1800):
    """Return the latest entries as bullet points, for the system prompt.

    Bounded: an ever-growing memory must not eat the context window.
    """
    try:
        with _get_db(cfg) as conn:
            rows = conn.execute(
                "SELECT content FROM memories ORDER BY id DESC LIMIT ?", (n,)
            ).fetchall()
        if not rows:
            return ""
        lines = _bounded([f"- {' '.join(str(r['content']).split())}" for r in rows], max_chars)
        return "\n".join(reversed(lines))
    except Exception:
        return ""


def get_all_facts_formatted(cfg, max_chars=2500):
    """Return facts as a string for the system prompt (most recently updated first, bounded)."""
    try:
        with _get_db(cfg) as conn:
            rows = conn.execute(
                "SELECT key, value FROM facts ORDER BY updated_at DESC, key ASC").fetchall()
        if not rows:
            return ""
        lines = _bounded([f"- {r['key']}: {' '.join(str(r['value']).split())}" for r in rows],
                         max_chars)
        extra = len(rows) - len(lines)
        if extra > 0:
            lines.append(f"- (+{extra} more facts — use memory_search / memory_list_facts)")
        return "\n".join(lines)
    except Exception:
        return ""


# ---------------------------------------------------------------- past-session recall
def _clip_for_index(text, n=2000):
    text = str(text or "").strip()
    return text if len(text) <= n else text[:n] + "…"


def index_session(cfg, session_id, history, title=""):
    """(Re)index one chat so `session_search` can find it later.

    Only what a human would call the conversation is indexed — user and
    assistant text plus a one-line digest of each tool call — not megabytes
    of raw tool output.
    """
    if not session_id or not history:
        return 0
    rows = []
    for i, m in enumerate(history):
        role = m.get("role")
        if role == "user":
            c = _clip_for_index(m.get("content"))
            if c and not str(m.get("content", "")).startswith("[Conversation summary"):
                rows.append((i, "user", c))
        elif role == "assistant":
            c = _clip_for_index(m.get("content"))
            if c:
                rows.append((i, "assistant", c))
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                rows.append((i, "tool", _clip_for_index(f"{fn.get('name')} {fn.get('arguments')}", 300)))
    try:
        with _get_db(cfg) as conn:
            with conn:
                conn.execute("DELETE FROM session_msgs WHERE session_id = ?", (session_id,))
                conn.executemany(
                    "INSERT INTO session_msgs (session_id, idx, role, content) VALUES (?,?,?,?)",
                    [(session_id, i, r, c) for i, r, c in rows])
                if not title:
                    title = next((c[:60] for _, r, c in rows if r == "user"), "")
                conn.execute(
                    "INSERT OR REPLACE INTO session_meta (session_id, title, n, updated_at) "
                    "VALUES (?,?,?, datetime('now','localtime'))", (session_id, title, len(rows)))
        return len(rows)
    except Exception as e:
        logs.warn(f"session index failed: {e}")
        return 0


def forget_session(cfg, session_id):
    try:
        with _get_db(cfg) as conn:
            with conn:
                conn.execute("DELETE FROM session_msgs WHERE session_id = ?", (session_id,))
                conn.execute("DELETE FROM session_meta WHERE session_id = ?", (session_id,))
    except Exception:
        pass


@tool("session_search",
      "Search PAST conversations (earlier chats with this user) by keywords. Use it when "
      "the user refers to something done or discussed before ('last week', 'that script "
      "we wrote', 'what did we decide about X') and it is not in the current chat. "
      "Returns matching snippets with the chat title and date.",
      {"query": {"type": "string", "description": "keywords to look for"},
       "limit": {"type": "integer", "description": "max results (default 8)"}},
      ["query"])
def session_search(cfg, query, limit=8):
    limit = max(1, min(int(limit or 8), 25))
    current = (get_run() or {}).get("session_id")
    with _get_db(cfg) as conn:
        where, params = ("AND session_msgs.session_id != ?", (current,)) if current else ("", ())
        rows = None
        if _FTS_OK.get("ok"):
            for mode in ("and", "or"):
                expr = _fts_expr(query, mode)
                if not expr:
                    return "ERROR: give at least one keyword."
                try:
                    rows = conn.execute(
                        "SELECT session_msgs.session_id AS sid, session_msgs.role AS role, "
                        "session_msgs.ts AS ts, snippet(session_fts, 0, '«', '»', '…', 28) AS snip "
                        "FROM session_fts JOIN session_msgs ON session_msgs.id = session_fts.rowid "
                        f"WHERE session_fts MATCH ? {where} ORDER BY bm25(session_fts) LIMIT ?",
                        (expr, *params, limit * 3)).fetchall()
                except sqlite3.OperationalError:
                    rows = None
                    break
                if rows:
                    break
        if rows is None:
            toks = [t for t in re.findall(r"\w+", query.lower()) if len(t) >= 2][:5]
            if not toks:
                return "ERROR: give at least one keyword."
            clause = " AND ".join(["lower(content) LIKE ?"] * len(toks))
            rows = conn.execute(
                f"SELECT session_id AS sid, role, ts, substr(content,1,220) AS snip FROM session_msgs "
                f"WHERE {clause} {where.replace('session_msgs.', '')} ORDER BY id DESC LIMIT ?",
                [f"%{t}%" for t in toks] + list(params) + [limit * 3]).fetchall()
        titles = {r["session_id"]: r["title"] for r in conn.execute(
            "SELECT session_id, title FROM session_meta").fetchall()}
    if not rows:
        return "No past conversation matches."
    seen, out = {}, []
    for r in rows:
        k = r["sid"]
        seen[k] = seen.get(k, 0) + 1
        if seen[k] > 3:
            continue
        out.append(f"[{r['ts']}] chat {k[:8]} \u201c{titles.get(k, '')[:50]}\u201d  {r['role']}: "
                   f"{' '.join(str(r['snip']).split())}")
        if len(out) >= limit:
            break
    return "\n".join(out)