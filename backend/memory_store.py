import os
import json
import asyncio
from datetime import datetime, timezone

try:
    import libsql
except ImportError:
    libsql = None

FALLBACK_MEMORY_FILE = "memory.json"

# In-memory caches for 0ms reads during live conversation
_facts_cache: list[dict] = []
_history_cache: list[dict] = []
_initialized = False


def _get_conn():
    url = os.getenv("TURSO_DATABASE_URL", "").strip()
    token = os.getenv("TURSO_AUTH_TOKEN", "").strip()
    if not libsql:
        print("[JARVIS Memory] ERROR: libsql package is NOT installed!")
        return None
    if not url or not token:
        print(f"[JARVIS Memory] ERROR: Missing env vars -> url={bool(url)}, token={bool(token)}")
        return None
    try:
        return libsql.connect(database=url, auth_token=token)
    except Exception as e:
        print(f"[JARVIS Memory] ERROR: libsql.connect failed -> {e}")
        return None


def init_memory_store() -> None:
    """Creates tables in Turso (if configured) and hydrates local RAM caches once at boot."""
    global _facts_cache, _history_cache, _initialized
    if _initialized:
        return

    conn = _get_conn()
    if conn is not None:
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    fact TEXT NOT NULL UNIQUE,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

            fact_rows = conn.execute(
                "SELECT id, category, fact, updated_at FROM memories ORDER BY id ASC"
            ).fetchall()
            _facts_cache = [
                {"id": r[0], "category": r[1], "fact": r[2], "updated_at": r[3]}
                for r in fact_rows
            ]

            hist_rows = conn.execute(
                "SELECT role, text FROM chat_history ORDER BY id DESC LIMIT 30"
            ).fetchall()
            _history_cache = [{"role": r[0], "text": r[1]} for r in reversed(hist_rows)]
            _initialized = True
            return
        except Exception as e:
            print(f"[JARVIS Memory] Turso init warning, using local fallback: {e}")

    # Local fallback if Turso credentials are absent
    if os.path.exists(FALLBACK_MEMORY_FILE):
        try:
            with open(FALLBACK_MEMORY_FILE, "r", encoding="utf-8") as f:
                _history_cache = json.load(f)[-30:]
        except Exception:
            _history_cache = []
    _initialized = True


def get_cached_facts() -> list[dict]:
    init_memory_store()
    return list(_facts_cache)


def format_facts_for_prompt() -> str:
    facts = get_cached_facts()
    if not facts:
        return "No long-term memories stored yet."
    lines = [f"- [{f['category'].upper()}] {f['fact']}" for f in facts]
    return "\n".join(lines)


def get_recent_history() -> list[dict]:
    init_memory_store()
    return list(_history_cache)


def _persist_turn_sync(user_msg: str, model_msg: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    conn = _get_conn()
    if conn is not None:
        try:
            conn.execute(
                "INSERT INTO chat_history (role, text, created_at) VALUES (?, ?, ?)",
                ("user", user_msg, now),
            )
            conn.execute(
                "INSERT INTO chat_history (role, text, created_at) VALUES (?, ?, ?)",
                ("model", model_msg, now),
            )
            # Keep last 200 turns in cloud table so it stays lean
            conn.execute(
                """
                DELETE FROM chat_history
                WHERE id NOT IN (SELECT id FROM chat_history ORDER BY id DESC LIMIT 200)
                """
            )
            conn.commit()
            return
        except Exception as e:
            print(f"[JARVIS Memory] Turso turn write error: {e}")

    try:
        with open(FALLBACK_MEMORY_FILE, "w", encoding="utf-8") as f:
            json.dump(_history_cache[-30:], f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def save_conversation_turn(user_msg: str, model_msg: str) -> None:
    """Updates RAM cache immediately and flushes to Turso in a background thread."""
    init_memory_store()
    _history_cache.append({"role": "user", "text": user_msg})
    _history_cache.append({"role": "model", "text": model_msg})
    if len(_history_cache) > 30:
        del _history_cache[:-30]

    try:
        loop = asyncio.get_running_loop()
        loop.create_task(asyncio.to_thread(_persist_turn_sync, user_msg, model_msg))
    except RuntimeError:
        _persist_turn_sync(user_msg, model_msg)


def save_long_term_fact(category: str, fact: str) -> str:
    """Stores or updates a durable personal fact in RAM + Turso."""
    init_memory_store()
    clean_cat = (category or "general").strip().lower()
    clean_fact = fact.strip()
    if not clean_fact:
        return "Cannot store an empty memory."

    now = datetime.now(timezone.utc).isoformat()
    # Update RAM cache immediately
    existing = next((item for item in _facts_cache if item["fact"].lower() == clean_fact.lower()), None)
    if existing:
        existing["category"] = clean_cat
        existing["updated_at"] = now
    else:
        _facts_cache.append({"id": None, "category": clean_cat, "fact": clean_fact, "updated_at": now})

    conn = _get_conn()
    if conn is not None:
        try:
            conn.execute(
                """
                INSERT INTO memories (category, fact, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(fact) DO UPDATE SET category = excluded.category, updated_at = excluded.updated_at
                """,
                (clean_cat, clean_fact, now),
            )
            conn.commit()
            return f"Stored in permanent Turso memory under [{clean_cat}]: {clean_fact}"
        except Exception as e:
            return f"Cached in active session, but Turso sync failed: {e}"

    return f"Stored in active session memory (Turso env vars not configured yet): {clean_fact}"


def search_long_term_facts(query: str = "") -> str:
    """Searches stored long-term facts directly from Turso (with RAM fallback)."""
    global _facts_cache
    init_memory_store()

    conn = _get_conn()
    if conn is not None:
        try:
            rows = conn.execute(
                "SELECT id, category, fact, updated_at FROM memories ORDER BY id ASC"
            ).fetchall()
            _facts_cache = [
                {"id": r[0], "category": r[1], "fact": r[2], "updated_at": r[3]}
                for r in rows
            ]
        except Exception as e:
            print(f"[JARVIS Memory] Turso recall query error: {e}")

    facts = list(_facts_cache)
    if not facts:
        return "No long-term memories are currently stored."

    q = query.strip().lower()
    matches = [
        f for f in facts
        if not q or q in f["fact"].lower() or q in f["category"].lower()
    ]
    if not matches:
        # Return all stored facts if a narrow keyword didn't match, so JARVIS doesn't miss context
        return "\n".join([f"- [{f['category']}] {f['fact']}" for f in facts])

    return "\n".join([f"- [{m['category']}] {m['fact']}" for m in matches])


def delete_long_term_fact(keyword: str) -> str:
    """Deletes stored memories matching a keyword from RAM + Turso."""
    init_memory_store()
    q = keyword.strip().lower()
    if not q:
        return "Specify a keyword for the memory to delete."

    before = len(_facts_cache)
    _facts_cache[:] = [f for f in _facts_cache if q not in f["fact"].lower()]
    removed = before - len(_facts_cache)

    conn = _get_conn()
    if conn is not None:
        try:
            conn.execute("DELETE FROM memories WHERE LOWER(fact) LIKE ?", (f"%{q}%",))
            conn.commit()
        except Exception as e:
            return f"Removed {removed} from active cache, but Turso delete failed: {e}"

    return f"Purged {removed} matching memory item(s) for '{keyword}'."


def clear_chat_history_only() -> None:
    """Clears recent conversation turns while keeping long-term facts intact."""
    init_memory_store()
    _history_cache.clear()
    conn = _get_conn()
    if conn is not None:
        try:
            conn.execute("DELETE FROM chat_history")
            conn.commit()
        except Exception:
            pass
    if os.path.exists(FALLBACK_MEMORY_FILE):
        try:
            os.remove(FALLBACK_MEMORY_FILE)
        except Exception:
            pass