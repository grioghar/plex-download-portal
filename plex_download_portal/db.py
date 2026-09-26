"""SQLite access, schema init, audit log, and user rows."""
import os, time, sqlite3, threading

from .config import DB_PATH, USER_FILES_DIR

_dblock = threading.Lock()

# ----------------------------------------------------------------------------- db
def db():
    c = sqlite3.connect(DB_PATH, timeout=20)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    os.makedirs(USER_FILES_DIR, exist_ok=True)
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS requests(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          plex_id TEXT NOT NULL,
          user_name TEXT,
          title TEXT,
          guid TEXT,
          indexer_id INTEGER,
          indexer TEXT,
          protocol TEXT,            -- torrent | usenet
          size_bytes INTEGER DEFAULT 0,
          seeders INTEGER,
          category TEXT,            -- per-user download-client tag
          status TEXT NOT NULL,     -- pending|approved|denied|grabbed|downloading|completed|failed|deleted
          client TEXT,              -- qbit | sab | prowlarr
          client_id TEXT,           -- torrent hash / sab nzo_id
          file_name TEXT,           -- the served file/dir under USER_FILES_DIR/<plex_id>/
          created_at INTEGER,
          updated_at INTEGER,
          completed_at INTEGER,
          decided_by TEXT,
          decided_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS users(
          plex_id TEXT PRIMARY KEY,
          name TEXT, email TEXT,
          blocked INTEGER DEFAULT 0,
          first_seen INTEGER, last_seen INTEGER
        );
        CREATE TABLE IF NOT EXISTS audit(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ts INTEGER, plex_id TEXT, user_name TEXT,
          event TEXT, detail TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_req_user ON requests(plex_id);
        CREATE INDEX IF NOT EXISTS ix_req_status ON requests(status);
        CREATE INDEX IF NOT EXISTS ix_audit_user ON audit(plex_id);
        """)
def audit(plex_id, name, event, detail=""):
    try:
        with _dblock, db() as c:
            c.execute("INSERT INTO audit(ts,plex_id,user_name,event,detail) VALUES(?,?,?,?,?)",
                      (int(time.time()), str(plex_id), name or "", event, detail))
    except Exception as e:
        print("audit err", e, flush=True)
    print(f"[audit] {event} plex={plex_id} {detail}", flush=True)


def upsert_user(s):
    now = int(time.time())
    with _dblock, db() as c:
        c.execute("""INSERT INTO users(plex_id,name,email,first_seen,last_seen)
                     VALUES(?,?,?,?,?)
                     ON CONFLICT(plex_id) DO UPDATE SET
                       name=excluded.name, email=excluded.email, last_seen=excluded.last_seen""",
                  (s["sub"], s.get("name"), s.get("email"), now, now))


def is_blocked(plex_id):
    with db() as c:
        r = c.execute("SELECT blocked FROM users WHERE plex_id=?", (str(plex_id),)).fetchone()
    return bool(r and r["blocked"])
