#!/usr/bin/env python3
"""
plex-download-portal — a Plex-member-gated download portal in front of Prowlarr.

  * Plex PIN OAuth sign-in; membership verified via Tautulli (is_member).
  * Stateless HMAC signed cookie `dlportal_session` on COOKIE_DOMAIN (=.grio.co)
    so it rides alongside the rest of the *.grio.co stack.
  * Any Plex server member can SEARCH Prowlarr and REQUEST a release.
  * Per-user quota (QUOTA_GB, default 10) enforced SERVER-SIDE on the live sum of a
    user's active (not-yet-cleaned) download sizes.
  * If REQUIRE_APPROVAL=true, requests land in a PENDING queue the admin approves /
    denies; otherwise they auto-grab.
  * Grab path: push the release to a download client via Prowlarr's grab API
    (POST /api/v1/search {guid,indexerId}). Each grab is tagged with the user's
    Plex id (qBittorrent category / SABnzbd category) so completion can be tracked.
  * A background poller watches qBittorrent (/api/v2/torrents/info) and SABnzbd
    (mode=history) for the user-tagged jobs; finished files are hardlinked (copy
    fallback) into USER_FILES_DIR/<plex_id>/ and exposed at an AUTH-CHECKED route
    GET /files/<plex_id>/<name> (only that user + admins; realpath confinement;
    HTTP Range supported).
  * Admin (ADMIN_PLEX_ID) gets admin web views: pending queue (approve/deny),
    user list (block/unblock), and the full audit log.
  * Every event (search/request/approve/deny/grab/complete/file-access/cleanup/
    block) is persisted to sqlite and Discord-notified (silent flag + real UA).
  * Stale cleanup thread deletes a user's completed files + torrents/nzo data older
    than RETENTION_DAYS (default 14), logging each deletion.

Views : GET /            member portal (search + my downloads)
        GET /admin       admin console (pending / users / audit shortcuts)
        GET /admin/audit audit log (filter ?user=)
Auth  : GET /login /callback /logout
API   : GET  /api/me
        GET  /api/search?q=...
        POST /api/request            {guid,indexerId,title,size,protocol,indexer,seeders}
        GET  /api/my                 my downloads + quota
        GET  /api/pending            (admin) pending queue
        POST /api/approve            (admin) {id}
        POST /api/deny               (admin) {id}
        GET  /api/users              (admin)
        POST /api/block              (admin) {plex_id, blocked:0|1}
        GET  /api/audit?user=        (admin)
Files : GET /files/<plex_id>/<name>  (owner or admin only; Range supported)
Health: GET /healthz
Stdlib only: http.server, sqlite3, urllib, hmac, threading, secrets, shutil.
"""
import os, re, io, json, time, hmac, hashlib, base64, sqlite3, threading, html, secrets
import shutil, mimetypes, urllib.request, urllib.parse, urllib.error
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn

# ----------------------------------------------------------------------------- config
APP_SECRET     = os.environ.get("APP_SECRET") or secrets.token_urlsafe(32)
COOKIE_DOMAIN  = os.environ.get("COOKIE_DOMAIN", ".grio.co")
COOKIE_NAME    = os.environ.get("COOKIE_NAME", "dlportal_session")
PORT           = int(os.environ.get("PORT", "8062"))
PUBLIC_URL     = os.environ.get("PUBLIC_URL", "https://downloads.grio.co").rstrip("/")
ADMIN_PLEX_ID  = str(os.environ.get("ADMIN_PLEX_ID", "1382106"))
TAUTULLI_URL   = os.environ.get("TAUTULLI_URL", "http://tautulli:8181/tautulli").rstrip("/")
TAUTULLI_KEY   = os.environ.get("TAUTULLI_KEY", "")

PROWLARR_URL   = os.environ.get("PROWLARR_URL", "http://prowlarr:9696").rstrip("/")
PROWLARR_KEY   = os.environ.get("PROWLARR_KEY", "")

QBIT_URL       = os.environ.get("QBIT_URL", "http://qbittorrent:8080").rstrip("/")
QBIT_USER      = os.environ.get("QBIT_USER", "")
QBIT_PASS      = os.environ.get("QBIT_PASS", "")

SAB_URL        = os.environ.get("SAB_URL", "http://sabnzbd:8081").rstrip("/")
SAB_KEY        = os.environ.get("SAB_KEY", "")

DATA_DIR       = os.environ.get("DATA_DIR", "/data")
USER_FILES_DIR = os.environ.get("USER_FILES_DIR", "/userfiles")
DB_PATH        = os.environ.get("DB_PATH", os.path.join(DATA_DIR, "dlportal.db"))

QUOTA_GB         = float(os.environ.get("QUOTA_GB", "10"))
RETENTION_DAYS   = int(os.environ.get("RETENTION_DAYS", "14"))
REQUIRE_APPROVAL = os.environ.get("REQUIRE_APPROVAL", "true").lower() in ("1", "true", "yes", "on")
SESSION_DAYS     = int(os.environ.get("SESSION_DAYS", "30"))
POLL_SECONDS     = int(os.environ.get("POLL_SECONDS", "60"))
CLEAN_SECONDS    = int(os.environ.get("CLEAN_SECONDS", "3600"))

DISCORD_ADMIN_WEBHOOK = os.environ.get("DISCORD_ADMIN_WEBHOOK", "")

CLIENT_ID = os.environ.get("CLIENT_ID", "grio-download-portal")
PRODUCT   = os.environ.get("PRODUCT", "Grio Downloads")
PLEX_HDR  = {"X-Plex-Client-Identifier": CLIENT_ID, "X-Plex-Product": PRODUCT, "Accept": "application/json"}
SECRET    = APP_SECRET.encode()
UA        = "plex-download-portal/1.0 (+https://github.com/grioghar/plex)"
GB        = 1024 ** 3
QUOTA_BYTES = int(QUOTA_GB * GB)

# qBittorrent category prefix used to tag each user's torrents (e.g. dlp-1382106)
CAT_PREFIX = "dlp-"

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


# active = counts against quota & not cleaned up
ACTIVE_STATUSES = ("pending", "approved", "grabbed", "downloading", "completed")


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


def user_active_bytes(plex_id):
    qmarks = ",".join("?" * len(ACTIVE_STATUSES))
    with db() as c:
        r = c.execute(f"SELECT COALESCE(SUM(size_bytes),0) AS s FROM requests "
                      f"WHERE plex_id=? AND status IN ({qmarks})",
                      (str(plex_id), *ACTIVE_STATUSES)).fetchone()
    return int(r["s"] or 0)


# ----------------------------------------------------------------------------- signed cookie
def _b64e(b): return base64.urlsafe_b64encode(b).rstrip(b"=")
def _b64d(b): return base64.urlsafe_b64decode(b + b"=" * (-len(b) % 4))


def sign(payload):
    raw = _b64e(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64e(hmac.new(SECRET, raw, hashlib.sha256).digest())
    return (raw + b"." + sig).decode()


def verify(tok):
    try:
        raw, sig = tok.encode().rsplit(b".", 1)
        if not hmac.compare_digest(sig, _b64e(hmac.new(SECRET, raw, hashlib.sha256).digest())):
            return None
        d = json.loads(_b64d(raw))
        return d if d.get("exp", 0) > time.time() else None
    except Exception:
        return None


# ----------------------------------------------------------------------------- Plex OAuth + membership
def plex_pin():
    r = urllib.request.Request("https://plex.tv/api/v2/pins?strong=true", data=b"", headers=PLEX_HDR, method="POST")
    j = json.load(urllib.request.urlopen(r, timeout=10)); return j["id"], j["code"]


def plex_auth_url(code, pin_id, rd):
    fwd = f"{PUBLIC_URL}/callback?pin={pin_id}" + (("&rd=" + urllib.parse.quote(rd, safe="")) if rd else "")
    q = urllib.parse.urlencode({"clientID": CLIENT_ID, "code": code,
                                "context[device][product]": PRODUCT, "forwardUrl": fwd})
    return "https://app.plex.tv/auth#?" + q


def plex_poll(pin_id):
    r = urllib.request.Request(f"https://plex.tv/api/v2/pins/{pin_id}?X-Plex-Client-Identifier={CLIENT_ID}", headers=PLEX_HDR)
    return json.load(urllib.request.urlopen(r, timeout=10)).get("authToken")


def plex_user(token):
    r = urllib.request.Request("https://plex.tv/api/v2/user", headers={**PLEX_HDR, "X-Plex-Token": token})
    return json.load(urllib.request.urlopen(r, timeout=10))


def is_member(user):
    if str(user.get("id")) == ADMIN_PLEX_ID:
        return True
    try:
        u = f"{TAUTULLI_URL}/api/v2?apikey={TAUTULLI_KEY}&cmd=get_users"
        users = json.load(urllib.request.urlopen(u, timeout=8))["response"]["data"]
    except Exception:
        return False
    uid, em = str(user.get("id")), (user.get("email") or "").lower()
    return any(str(m.get("user_id")) == uid or (em and (m.get("email") or "").lower() == em) for m in users)


# ----------------------------------------------------------------------------- Discord (silent)
def discord_notify(text):
    if not DISCORD_ADMIN_WEBHOOK:
        return
    payload = json.dumps({"content": text[:1900], "flags": 1 << 12}).encode()  # SUPPRESS_NOTIFICATIONS
    req = urllib.request.Request(DISCORD_ADMIN_WEBHOOK, data=payload, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    try:
        urllib.request.urlopen(req, timeout=12)
    except Exception as e:
        print("discord err", e, flush=True)


def notify_async(text):
    threading.Thread(target=discord_notify, args=(text,), daemon=True).start()


# ----------------------------------------------------------------------------- Prowlarr
def prowlarr_search(query):
    url = f"{PROWLARR_URL}/api/v1/search?" + urllib.parse.urlencode({"query": query, "type": "search", "limit": "100"})
    req = urllib.request.Request(url, headers={"X-Api-Key": PROWLARR_KEY, "Accept": "application/json", "User-Agent": UA})
    data = json.load(urllib.request.urlopen(req, timeout=30))
    out = []
    for r in data:
        cats = []
        for c in (r.get("categories") or []):
            nm = c.get("name") or str(c.get("id", ""))
            if nm:
                cats.append(nm)
        out.append({
            "guid": r.get("guid"),
            "indexerId": r.get("indexerId"),
            "indexer": r.get("indexer"),
            "title": r.get("title"),
            "size": int(r.get("size") or 0),
            "seeders": r.get("seeders"),
            "leechers": r.get("leechers"),
            "protocol": (r.get("protocol") or "").lower(),  # 'torrent' | 'usenet'
            "categories": cats,
            "infoUrl": r.get("infoUrl"),
        })
    return out


def prowlarr_grab(guid, indexer_id):
    """Grab via Prowlarr → it routes to the indexer's configured download client."""
    body = json.dumps({"guid": guid, "indexerId": int(indexer_id)}).encode()
    req = urllib.request.Request(f"{PROWLARR_URL}/api/v1/search", data=body, method="POST",
                                 headers={"X-Api-Key": PROWLARR_KEY, "Content-Type": "application/json",
                                          "Accept": "application/json", "User-Agent": UA})
    r = urllib.request.urlopen(req, timeout=30)
    return r.getcode() in (200, 201)


# ----------------------------------------------------------------------------- qBittorrent
_qbit_cookie = {"v": None, "ts": 0}


def qbit_login():
    if not (QBIT_USER and QBIT_PASS):
        return None
    if _qbit_cookie["v"] and time.time() - _qbit_cookie["ts"] < 1800:
        return _qbit_cookie["v"]
    data = urllib.parse.urlencode({"username": QBIT_USER, "password": QBIT_PASS}).encode()
    req = urllib.request.Request(f"{QBIT_URL}/api/v2/auth/login", data=data, method="POST",
                                 headers={"Referer": QBIT_URL, "User-Agent": UA,
                                          "Content-Type": "application/x-www-form-urlencoded"})
    r = urllib.request.urlopen(req, timeout=15)
    sc = r.headers.get("Set-Cookie", "")
    m = re.search(r"SID=([^;]+)", sc)
    if not m:
        raise RuntimeError("qbit login: no SID")
    _qbit_cookie["v"] = "SID=" + m.group(1); _qbit_cookie["ts"] = time.time()
    return _qbit_cookie["v"]


def qbit_req(path, params=None, post=False):
    cookie = qbit_login()
    if cookie is None:
        raise RuntimeError("qbit not configured")
    if post:
        data = urllib.parse.urlencode(params or {}).encode()
        req = urllib.request.Request(f"{QBIT_URL}{path}", data=data, method="POST",
                                     headers={"Cookie": cookie, "Referer": QBIT_URL, "User-Agent": UA,
                                              "Content-Type": "application/x-www-form-urlencoded"})
    else:
        url = f"{QBIT_URL}{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"Cookie": cookie, "Referer": QBIT_URL, "User-Agent": UA})
    r = urllib.request.urlopen(req, timeout=20)
    return r.read()


def qbit_add_url(link, category):
    """Direct add (fallback path) — torrent magnet or .torrent URL, tagged with per-user category."""
    qbit_req("/api/v2/torrents/add", {"urls": link, "category": category, "paused": "false"}, post=True)
    return True


def qbit_info(category=None):
    params = {"category": category} if category else None
    raw = qbit_req("/api/v2/torrents/info", params)
    return json.loads(raw or b"[]")


def qbit_files(torrent_hash):
    raw = qbit_req("/api/v2/torrents/files", {"hash": torrent_hash})
    return json.loads(raw or b"[]")


def qbit_delete(torrent_hash, delete_files=True):
    qbit_req("/api/v2/torrents/delete",
             {"hashes": torrent_hash, "deleteFiles": "true" if delete_files else "false"}, post=True)


# ----------------------------------------------------------------------------- SABnzbd
def sab_call(mode, extra=None):
    params = {"mode": mode, "apikey": SAB_KEY, "output": "json"}
    if extra:
        params.update(extra)
    url = f"{SAB_URL}/api?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return json.loads(urllib.request.urlopen(req, timeout=20).read() or b"{}")


def sab_addurl(link, category):
    return sab_call("addurl", {"name": link, "cat": category})


def sab_history(category=None):
    extra = {"limit": "200"}
    if category:
        extra["cat"] = category
    j = sab_call("history", extra)
    return ((j.get("history") or {}).get("slots")) or []


def sab_delete(nzo_id):
    # del_files=1 removes downloaded data too
    sab_call("history", {"name": "delete", "value": nzo_id, "del_files": "1"})


# ----------------------------------------------------------------------------- file helpers
def safe_name(name):
    name = os.path.basename(name or "")
    return re.sub(r"[^A-Za-z0-9._ +\-\(\)\[\]]", "", name).strip() or "download"


def user_dir(plex_id):
    d = os.path.realpath(os.path.join(USER_FILES_DIR, str(plex_id)))
    root = os.path.realpath(USER_FILES_DIR)
    if not (d == root or d.startswith(root + os.sep)):
        raise PermissionError("path escape")
    os.makedirs(d, exist_ok=True)
    return d


def link_or_copy(src, dst):
    try:
        if os.path.exists(dst):
            return
        os.link(src, dst)  # hardlink (same filesystem) — instant, no extra space
    except Exception:
        shutil.copy2(src, dst)


def ingest_path(plex_id, content_path, label):
    """Bring a finished torrent/nzo's files into USER_FILES_DIR/<plex_id>/.
       Returns the served entry name (a file or a dir)."""
    dest_root = user_dir(plex_id)
    base = safe_name(label or os.path.basename(content_path.rstrip("/\\")))
    if os.path.isdir(content_path):
        dst_dir = os.path.join(dest_root, base)
        os.makedirs(dst_dir, exist_ok=True)
        for r, _, files in os.walk(content_path):
            rel = os.path.relpath(r, content_path)
            tgt = dst_dir if rel == "." else os.path.join(dst_dir, rel)
            os.makedirs(tgt, exist_ok=True)
            for f in files:
                link_or_copy(os.path.join(r, f), os.path.join(tgt, safe_name(f)))
        return base
    else:
        ext = os.path.splitext(content_path)[1]
        fname = base if base.endswith(ext) else base + ext
        link_or_copy(content_path, os.path.join(dest_root, fname))
        return fname


# ----------------------------------------------------------------------------- grab orchestration
def do_grab(req_row):
    """Push an approved/auto request to a download client; mark grabbed."""
    rid       = req_row["id"]
    plex_id   = req_row["plex_id"]
    name      = req_row["user_name"]
    protocol  = (req_row["protocol"] or "").lower()
    category  = req_row["category"] or (CAT_PREFIX + str(plex_id))
    client = client_id = None
    ok = False
    try:
        # Preferred: let Prowlarr grab & route to its configured download client.
        # Prowlarr applies the indexer's category; we still poll by per-user category
        # which the operator maps in Prowlarr's download-client "Category" field, OR
        # we fall back to a direct add below if Prowlarr has no client.
        ok = prowlarr_grab(req_row["guid"], req_row["indexer_id"])
        client = "prowlarr"
    except Exception as e:
        audit(plex_id, name, "grab_error", f"prowlarr grab failed for #{rid}: {e}")
        ok = False

    if not ok:
        # Fallback: direct add. We only have guid/title here, not a raw URL, so the
        # operator-recommended path is Prowlarr. Direct add is best-effort and only
        # works if guid is a usable magnet/URL (some indexers expose it as such).
        try:
            link = req_row["guid"]
            if protocol == "usenet" and SAB_KEY:
                r = sab_addurl(link, category); client = "sab"
                client_id = (r.get("nzo_ids") or [None])[0]
                ok = bool(r.get("status", True))
            elif QBIT_USER:
                qbit_add_url(link, category); client = "qbit"; ok = True
        except Exception as e:
            audit(plex_id, name, "grab_error", f"direct add failed for #{rid}: {e}")

    now = int(time.time())
    with _dblock, db() as c:
        c.execute("UPDATE requests SET status=?, client=?, client_id=?, updated_at=? WHERE id=?",
                  ("grabbed" if ok else "failed", client, client_id, now, rid))
    audit(plex_id, name, "grab" if ok else "grab_failed",
          f"#{rid} '{req_row['title']}' via {client} cat={category}")
    notify_async(f"{'✅' if ok else '⚠️'} grab {'sent' if ok else 'FAILED'}: **{req_row['title']}** "
                 f"for {name} via {client} ({fmt_size(req_row['size_bytes'])})")
    return ok


# ----------------------------------------------------------------------------- background: completion poller
def match_request_to_torrent(c, plex_id, t):
    """Find an open grabbed/downloading request for this user that matches a torrent."""
    rows = c.execute("SELECT * FROM requests WHERE plex_id=? AND status IN ('grabbed','downloading') "
                     "ORDER BY id DESC", (str(plex_id),)).fetchall()
    name = (t.get("name") or "").lower()
    for r in rows:
        if r["client_id"] and r["client_id"] == t.get("hash"):
            return r
    for r in rows:
        title = (r["title"] or "").lower()
        if title and name and (title[:40] in name or name[:40] in title):
            return r
    return rows[0] if rows else None


def poll_qbit():
    if not QBIT_USER:
        return
    with db() as c:
        cats = [row["category"] for row in c.execute(
            "SELECT DISTINCT category FROM requests WHERE client='qbit' OR client='prowlarr' "
            "OR category IS NOT NULL") if row["category"]]
    seen = set()
    for cat in cats:
        if cat in seen:
            continue
        seen.add(cat)
        try:
            torrents = qbit_info(cat)
        except Exception as e:
            print("qbit info err", cat, e, flush=True)
            continue
        plex_id = cat[len(CAT_PREFIX):] if cat.startswith(CAT_PREFIX) else None
        if not plex_id:
            continue
        for t in torrents:
            state = t.get("state", "")
            with db() as c:
                req = match_request_to_torrent(c, plex_id, t)
            if not req:
                continue
            now = int(time.time())
            if state in ("uploading", "stalledUP", "pausedUP", "queuedUP", "forcedUP", "checkingUP") \
               or float(t.get("progress", 0)) >= 1.0:
                if req["status"] == "completed":
                    continue
                content = t.get("content_path") or t.get("save_path")
                try:
                    served = ingest_path(plex_id, content, t.get("name"))
                except Exception as e:
                    audit(plex_id, req["user_name"], "ingest_error", f"#{req['id']}: {e}")
                    continue
                with _dblock, db() as c:
                    c.execute("UPDATE requests SET status='completed', client_id=?, file_name=?, "
                              "completed_at=?, updated_at=? WHERE id=?",
                              (t.get("hash"), served, now, now, req["id"]))
                audit(plex_id, req["user_name"], "complete", f"#{req['id']} '{req['title']}' → {served}")
                notify_async(f"📦 completed: **{req['title']}** for {req['user_name']} "
                             f"→ {PUBLIC_URL}/files/{plex_id}/{urllib.parse.quote(served)}")
            elif req["status"] == "grabbed":
                with _dblock, db() as c:
                    c.execute("UPDATE requests SET status='downloading', client_id=?, updated_at=? WHERE id=?",
                              (t.get("hash"), now, req["id"]))


def poll_sab():
    if not SAB_KEY:
        return
    try:
        slots = sab_history()
    except Exception as e:
        print("sab history err", e, flush=True)
        return
    for s in slots:
        cat = s.get("category") or ""
        if not cat.startswith(CAT_PREFIX):
            continue
        plex_id = cat[len(CAT_PREFIX):]
        status = (s.get("status") or "").lower()
        nzo = s.get("nzo_id")
        with db() as c:
            rows = c.execute("SELECT * FROM requests WHERE plex_id=? AND status IN "
                             "('grabbed','downloading') ORDER BY id DESC", (plex_id,)).fetchall()
        req = None
        for r in rows:
            if r["client_id"] == nzo:
                req = r; break
        if not req and rows:
            nm = (s.get("name") or "").lower()
            for r in rows:
                if r["title"] and (r["title"].lower()[:40] in nm or nm[:40] in (r["title"] or "").lower()):
                    req = r; break
            req = req or rows[0]
        if not req:
            continue
        now = int(time.time())
        if status == "completed":
            path = s.get("storage") or s.get("path")
            if not path or not os.path.exists(path):
                continue
            try:
                served = ingest_path(plex_id, path, s.get("name"))
            except Exception as e:
                audit(plex_id, req["user_name"], "ingest_error", f"#{req['id']}: {e}")
                continue
            with _dblock, db() as c:
                c.execute("UPDATE requests SET status='completed', client='sab', client_id=?, "
                          "file_name=?, completed_at=?, updated_at=? WHERE id=?",
                          (nzo, served, now, now, req["id"]))
            audit(plex_id, req["user_name"], "complete", f"#{req['id']} '{req['title']}' → {served}")
            notify_async(f"📦 completed: **{req['title']}** for {req['user_name']} "
                         f"→ {PUBLIC_URL}/files/{plex_id}/{urllib.parse.quote(served)}")
        elif status in ("downloading", "queued", "extracting", "verifying", "repairing"):
            if req["status"] == "grabbed":
                with _dblock, db() as c:
                    c.execute("UPDATE requests SET status='downloading', client='sab', client_id=?, "
                              "updated_at=? WHERE id=?", (nzo, now, req["id"]))


def poll_loop():
    while True:
        try:
            poll_qbit()
        except Exception as e:
            print("poll_qbit err", e, flush=True)
        try:
            poll_sab()
        except Exception as e:
            print("poll_sab err", e, flush=True)
        time.sleep(POLL_SECONDS)


# ----------------------------------------------------------------------------- background: stale cleanup
def cleanup_loop():
    while True:
        try:
            cutoff = int(time.time()) - RETENTION_DAYS * 86400
            with db() as c:
                rows = c.execute("SELECT * FROM requests WHERE status='completed' AND "
                                 "COALESCE(completed_at,updated_at) < ?", (cutoff,)).fetchall()
            for r in rows:
                plex_id = r["plex_id"]
                # remove served files
                try:
                    if r["file_name"]:
                        d = user_dir(plex_id)
                        tgt = os.path.realpath(os.path.join(d, r["file_name"]))
                        if (tgt == d or tgt.startswith(d + os.sep)) and os.path.exists(tgt):
                            if os.path.isdir(tgt):
                                shutil.rmtree(tgt, ignore_errors=True)
                            else:
                                os.remove(tgt)
                except Exception as e:
                    print("cleanup file err", e, flush=True)
                # remove the underlying torrent / nzo data
                try:
                    if r["client"] == "sab" and r["client_id"]:
                        sab_delete(r["client_id"])
                    elif r["client_id"] and QBIT_USER:
                        qbit_delete(r["client_id"], delete_files=True)
                except Exception as e:
                    print("cleanup client err", e, flush=True)
                with _dblock, db() as c:
                    c.execute("UPDATE requests SET status='deleted', updated_at=? WHERE id=?",
                              (int(time.time()), r["id"]))
                audit(plex_id, r["user_name"], "cleanup",
                      f"#{r['id']} '{r['title']}' expired after {RETENTION_DAYS}d")
                notify_async(f"🧹 cleaned up **{r['title']}** for {r['user_name']} "
                             f"(>{RETENTION_DAYS}d old)")
        except Exception as e:
            print("cleanup_loop err", e, flush=True)
        time.sleep(CLEAN_SECONDS)


# ----------------------------------------------------------------------------- formatting
def fmt_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)


# ----------------------------------------------------------------------------- HTTP
class H(BaseHTTPRequestHandler):
    server_version = "plex-download-portal"

    # -- helpers --
    def _cookie(self):
        for p in (self.headers.get("Cookie") or "").split(";"):
            if "=" in p:
                k, v = p.strip().split("=", 1)
                if k == COOKIE_NAME:
                    return v
        return ""

    def _user(self):
        return verify(self._cookie())

    def _body_json(self):
        n = int(self.headers.get("Content-Length", "0") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def _send(self, code, body=b"", ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, *a):
        pass

    # -- routing --
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = urllib.parse.parse_qs(u.query); p = u.path
        if p == "/healthz":
            return self._send(200, {"ok": True, "approval": REQUIRE_APPROVAL,
                                    "qbit": bool(QBIT_USER), "sab": bool(SAB_KEY)})
        if p == "/login":
            try:
                pid, code = plex_pin()
                return self._send(302, b"", extra=[("Location", plex_auth_url(code, pid, (q.get("rd") or [""])[0]))])
            except Exception as e:
                return self._send(502, f"plex login error: {esc(e)}", "text/plain")
        if p == "/callback":
            return self._callback(q)
        if p == "/logout":
            clear = f"{COOKIE_NAME}=; Path=/; Max-Age=0" + (f"; Domain={COOKIE_DOMAIN}" if COOKIE_DOMAIN else "")
            return self._send(302, b"", extra=[("Location", "/"), ("Set-Cookie", clear)])
        if p in ("/", "/admin", "/admin/audit"):
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if p == "/api/me":          return self._api_me()
        if p == "/api/search":      return self._api_search(q)
        if p == "/api/my":          return self._api_my()
        if p == "/api/pending":     return self._api_pending()
        if p == "/api/users":       return self._api_users()
        if p == "/api/audit":       return self._api_audit(q)
        if p.startswith("/files/"): return self._serve_file(p)
        self._send(404, {"error": "not found"})

    def do_HEAD(self): self.do_GET()

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        if p == "/api/request": return self._api_request()
        if p == "/api/approve": return self._api_decide(True)
        if p == "/api/deny":    return self._api_decide(False)
        if p == "/api/block":   return self._api_block()
        self._send(404, {"error": "not found"})

    # -- auth helpers --
    def _require(self):
        """Return session if a valid, non-blocked member; else send error and return None."""
        s = self._user()
        if not s:
            self._send(401, {"error": "auth required"}); return None
        if is_blocked(s["sub"]):
            self._send(403, {"error": "Your access has been blocked by the admin."}); return None
        return s

    def _require_admin(self):
        s = self._require()
        if s is None:
            return None
        if not s.get("admin"):
            self._send(403, {"error": "admin only"}); return None
        return s

    def _callback(self, q):
        pid = (q.get("pin") or [""])[0]; rd = (q.get("rd") or ["/"])[0]
        try:
            token = None
            for _ in range(12):
                token = plex_poll(pid)
                if token: break
                time.sleep(1)
            if not token:
                return self._send(408, "Plex sign-in timed out — try again.", "text/plain")
            user = plex_user(token)
            if not is_member(user):
                return self._send(403, "That Plex account is not a member of this server.", "text/plain")
            payload = {"sub": str(user.get("id")), "name": user.get("username") or user.get("title"),
                       "email": (user.get("email") or "").lower(),
                       "admin": str(user.get("id")) == ADMIN_PLEX_ID,
                       "exp": int(time.time() + SESSION_DAYS * 86400)}
            upsert_user(payload)
            cookie = (f"{COOKIE_NAME}={sign(payload)}; Path=/; HttpOnly; Secure; SameSite=Lax; "
                      f"Max-Age={SESSION_DAYS*86400}" + (f"; Domain={COOKIE_DOMAIN}" if COOKIE_DOMAIN else ""))
            loc = rd if rd.startswith("/") else "/"
            return self._send(302, b"", extra=[("Location", loc), ("Set-Cookie", cookie)])
        except Exception as e:
            return self._send(502, f"callback error: {esc(e)}", "text/plain")

    # -- member api --
    def _api_me(self):
        s = self._user()
        if not s:
            return self._send(200, {"auth": False})
        upsert_user(s)
        return self._send(200, {
            "auth": True, "name": s.get("name"), "email": s.get("email"),
            "admin": bool(s.get("admin")), "plex_id": s["sub"],
            "blocked": is_blocked(s["sub"]),
            "quota_gb": QUOTA_GB, "used_bytes": user_active_bytes(s["sub"]),
            "require_approval": REQUIRE_APPROVAL,
        })

    def _api_search(self, q):
        s = self._require()
        if s is None:
            return
        query = (q.get("q") or [""])[0].strip()
        if not query:
            return self._send(400, {"error": "empty query"})
        audit(s["sub"], s.get("name"), "search", query)
        notify_async(f"🔎 **{s.get('name')}** searched: `{query[:200]}`")
        try:
            results = prowlarr_search(query)
        except Exception as e:
            return self._send(502, {"error": f"Prowlarr search failed: {e}"})
        return self._send(200, {"results": results, "count": len(results)})

    def _api_request(self):
        s = self._require()
        if s is None:
            return
        d = self._body_json()
        guid = (d.get("guid") or "").strip()
        try:
            indexer_id = int(d.get("indexerId"))
        except Exception:
            return self._send(400, {"error": "missing indexerId"})
        if not guid:
            return self._send(400, {"error": "missing guid"})
        title    = (d.get("title") or "(untitled)").strip()
        size     = int(d.get("size") or 0)
        protocol = (d.get("protocol") or "torrent").lower()
        indexer  = (d.get("indexer") or "").strip()
        seeders  = d.get("seeders")

        # SERVER-SIDE quota enforcement
        used = user_active_bytes(s["sub"])
        if used + size > QUOTA_BYTES:
            return self._send(403, {"error": (
                f"Over quota: you have {fmt_size(used)} active of a {QUOTA_GB:g} GB limit; "
                f"this item is {fmt_size(size)}. Wait for downloads to finish or expire, "
                f"or ask the admin.")})

        category = CAT_PREFIX + str(s["sub"])
        now = int(time.time())
        status = "pending" if REQUIRE_APPROVAL else "approved"
        with _dblock, db() as c:
            cur = c.execute("""INSERT INTO requests
                (plex_id,user_name,title,guid,indexer_id,indexer,protocol,size_bytes,seeders,
                 category,status,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (s["sub"], s.get("name"), title, guid, indexer_id, indexer, protocol, size, seeders,
                 category, status, now, now))
            rid = cur.lastrowid
        audit(s["sub"], s.get("name"), "request", f"#{rid} '{title}' {fmt_size(size)} [{protocol}]")
        if REQUIRE_APPROVAL:
            notify_async(f"⬇️ **{s.get('name')}** requested: **{title}** ({fmt_size(size)}, {protocol}) "
                         f"— PENDING approval → {PUBLIC_URL}/admin  [req #{rid}]")
            return self._send(200, {"ok": True, "id": rid, "status": "pending",
                                    "message": "Request submitted — waiting for admin approval."})
        else:
            notify_async(f"⬇️ **{s.get('name')}** requested: **{title}** ({fmt_size(size)}, {protocol}) "
                         f"— auto-grabbing  [req #{rid}]")
            with db() as c:
                row = c.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
            threading.Thread(target=do_grab, args=(dict(row),), daemon=True).start()
            return self._send(200, {"ok": True, "id": rid, "status": "approved",
                                    "message": "Grabbing now — watch My Downloads."})

    def _api_my(self):
        s = self._require()
        if s is None:
            return
        with db() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT id,title,size_bytes,protocol,indexer,status,client,file_name,"
                "created_at,completed_at FROM requests WHERE plex_id=? AND status!='deleted' "
                "ORDER BY id DESC", (s["sub"],))]
        for r in rows:
            if r["status"] == "completed" and r["file_name"]:
                r["link"] = f"/files/{s['sub']}/{urllib.parse.quote(r['file_name'])}"
        return self._send(200, {"downloads": rows, "quota_gb": QUOTA_GB,
                                "used_bytes": user_active_bytes(s["sub"])})

    # -- admin api --
    def _api_pending(self):
        s = self._require_admin()
        if s is None:
            return
        with db() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM requests WHERE status='pending' ORDER BY id ASC")]
        return self._send(200, {"pending": rows})

    def _api_decide(self, approve):
        s = self._require_admin()
        if s is None:
            return
        d = self._body_json()
        try:
            rid = int(d.get("id"))
        except Exception:
            return self._send(400, {"error": "missing id"})
        with db() as c:
            row = c.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
        if not row:
            return self._send(404, {"error": "no such request"})
        if row["status"] != "pending":
            return self._send(409, {"error": f"request is already {row['status']}"})
        now = int(time.time())
        if approve:
            # re-check the requester's quota at approval time
            used = user_active_bytes(row["plex_id"])
            # the pending row already counts toward used; subtract itself before comparing
            if (used) > QUOTA_BYTES:
                # still over even counting this one — allow admin override but warn
                audit(s["sub"], s.get("name"), "approve_overquota",
                      f"#{rid} requester over quota ({fmt_size(used)})")
            with _dblock, db() as c:
                c.execute("UPDATE requests SET status='approved', decided_by=?, decided_at=?, updated_at=? WHERE id=?",
                          (s.get("name"), now, now, rid))
            audit(s["sub"], s.get("name"), "approve", f"#{rid} '{row['title']}' for {row['user_name']}")
            notify_async(f"✅ admin approved **{row['title']}** for {row['user_name']} — grabbing.")
            with db() as c:
                fresh = dict(c.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone())
            threading.Thread(target=do_grab, args=(fresh,), daemon=True).start()
            return self._send(200, {"ok": True, "status": "approved"})
        else:
            with _dblock, db() as c:
                c.execute("UPDATE requests SET status='denied', decided_by=?, decided_at=?, updated_at=? WHERE id=?",
                          (s.get("name"), now, now, rid))
            audit(s["sub"], s.get("name"), "deny", f"#{rid} '{row['title']}' for {row['user_name']}")
            notify_async(f"🚫 admin denied **{row['title']}** for {row['user_name']} — nothing downloaded.")
            return self._send(200, {"ok": True, "status": "denied"})

    def _api_users(self):
        s = self._require_admin()
        if s is None:
            return
        with db() as c:
            users = [dict(r) for r in c.execute("SELECT * FROM users ORDER BY last_seen DESC")]
            for u in users:
                agg = c.execute("SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN status IN "
                                "('pending','approved','grabbed','downloading','completed') "
                                "THEN size_bytes ELSE 0 END),0) act "
                                "FROM requests WHERE plex_id=?", (u["plex_id"],)).fetchone()
                u["req_count"] = agg["n"]; u["active_bytes"] = agg["act"]
        return self._send(200, {"users": users, "quota_gb": QUOTA_GB})

    def _api_block(self):
        s = self._require_admin()
        if s is None:
            return
        d = self._body_json()
        plex_id = str(d.get("plex_id") or "")
        blocked = 1 if d.get("blocked") else 0
        if not plex_id:
            return self._send(400, {"error": "missing plex_id"})
        if plex_id == ADMIN_PLEX_ID:
            return self._send(400, {"error": "cannot block the admin"})
        with _dblock, db() as c:
            c.execute("UPDATE users SET blocked=? WHERE plex_id=?", (blocked, plex_id))
        audit(s["sub"], s.get("name"), "block" if blocked else "unblock", f"user {plex_id}")
        notify_async(f"{'⛔ blocked' if blocked else '✅ unblocked'} user `{plex_id}`")
        return self._send(200, {"ok": True, "blocked": bool(blocked)})

    def _api_audit(self, q):
        s = self._require_admin()
        if s is None:
            return
        user = (q.get("user") or [""])[0].strip()
        with db() as c:
            if user:
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM audit WHERE plex_id=? ORDER BY id DESC LIMIT 500", (user,))]
            else:
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM audit ORDER BY id DESC LIMIT 500")]
        return self._send(200, {"audit": rows})

    # -- file serving (owner or admin; realpath confinement; Range) --
    def _serve_file(self, path):
        s = self._user()
        if not s:
            return self._send(401, "auth required", "text/plain")
        m = re.match(r"^/files/([^/]+)/(.+)$", path)
        if not m:
            return self._send(404, "not found", "text/plain")
        owner = urllib.parse.unquote(m.group(1))
        rel   = urllib.parse.unquote(m.group(2))
        # access control: only the owner or the admin
        if not (s.get("admin") or str(s["sub"]) == str(owner)):
            audit(s["sub"], s.get("name"), "file_access_denied", f"tried {owner}/{rel}")
            return self._send(403, "forbidden", "text/plain")
        if is_blocked(s["sub"]):
            return self._send(403, "blocked", "text/plain")
        try:
            base = os.path.realpath(os.path.join(USER_FILES_DIR, str(owner)))
            root = os.path.realpath(USER_FILES_DIR)
            if not (base == root or base.startswith(root + os.sep)):
                raise PermissionError("base escape")
            target = os.path.realpath(os.path.join(base, rel))
            if not (target == base or target.startswith(base + os.sep)):
                raise PermissionError("path escape")
        except Exception:
            return self._send(403, "forbidden", "text/plain")
        if os.path.isdir(target):
            return self._dir_listing(owner, rel, target)
        if not os.path.isfile(target):
            return self._send(404, "not found", "text/plain")
        audit(s["sub"], s.get("name"), "file_access", f"{owner}/{rel}")
        return self._stream_file(target)

    def _dir_listing(self, owner, rel, target):
        items = []
        for f in sorted(os.listdir(target)):
            full = os.path.join(target, f)
            href = "/files/" + urllib.parse.quote(str(owner)) + "/" + \
                   urllib.parse.quote((rel.rstrip("/") + "/" + f) if rel else f)
            isdir = os.path.isdir(full)
            sz = "" if isdir else fmt_size(os.path.getsize(full))
            items.append(f"<li><a href='{esc(href)}'>{esc(f)}{'/' if isdir else ''}</a> "
                         f"<span class=mut>{sz}</span></li>")
        body = ("<!doctype html><meta charset=utf-8><title>Files</title>"
                f"<style>{CSS}</style><div class=wrap><h2>{esc(rel or owner)}</h2>"
                f"<ul class=files>{''.join(items) or '<li class=mut>empty</li>'}</ul></div>")
        return self._send(200, body, "text/html; charset=utf-8")

    def _stream_file(self, target):
        size = os.path.getsize(target)
        ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        partial = False
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = int(m.group(2))
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers(); return
                end = min(end, size - 1)
                partial = True
        length = end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Disposition",
                         "attachment; filename=\"%s\"" % safe_name(os.path.basename(target)))
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(target, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    break
                remaining -= len(chunk)


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True


# ----------------------------------------------------------------------------- frontend
CSS = """
:root{--bg:#0b1220;--card:#0e1830;--bd:#243049;--mut:#64748b;--fg:#e2e8f0;--plex:#e5a00d;
--ok:#16a34a;--warn:#f59e0b;--bad:#ef4444;--accent:#7dd3fc}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:14px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.wrap{max-width:1040px;margin:0 auto;padding:16px}
a{color:var(--accent)}.mut{color:var(--mut);font-size:12px}
.btn{background:var(--plex);color:#1b1b1b;font-weight:700;border:0;border-radius:8px;
padding:7px 13px;cursor:pointer;text-decoration:none;display:inline-block;font-size:13px}
.btn.sec{background:#1e293b;color:var(--fg)}.btn.bad{background:var(--bad);color:#fff}
.btn.ok{background:var(--ok);color:#fff}.btn:disabled{opacity:.5;cursor:not-allowed}
.bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.bar h2{margin:0;font-size:18px}
.tabs{display:flex;gap:6px;margin:14px 0;flex-wrap:wrap}
.tab{padding:6px 12px;border:1px solid var(--bd);border-radius:8px;cursor:pointer;background:var(--card)}
.tab.on{background:var(--plex);color:#1b1b1b;font-weight:700;border-color:var(--plex)}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:12px 14px;margin:10px 0}
input[type=text],input[type=search]{width:100%;background:#0b1220;border:1px solid var(--bd);color:var(--fg);
border-radius:8px;padding:9px;font-size:14px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--bd);vertical-align:top}
th{color:var(--mut);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.04em}
.pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:11px;font-weight:700}
.s-pending{background:#3b2f0e;color:#fbbf24}.s-approved{background:#0e3b2f;color:#34d399}
.s-grabbed,.s-downloading{background:#0e2a3b;color:#7dd3fc}
.s-completed{background:#0e3b1a;color:#4ade80}.s-denied,.s-failed{background:#3b0e16;color:#fca5a5}
.quota{height:8px;background:#0b1220;border:1px solid var(--bd);border-radius:6px;overflow:hidden;margin:6px 0}
.quota>span{display:block;height:100%;background:var(--plex)}
.files li{margin:4px 0}.row-act{white-space:nowrap}
.toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:#16a34a;color:#fff;
padding:9px 18px;border-radius:8px;opacity:0;transition:.3s;z-index:99}
.toast.bad{background:var(--bad)}
.center{max-width:460px;margin:8vh auto;text-align:center}
"""

PAGE = """<!doctype html><html><head><meta charset=utf-8>
<title>Grio Downloads</title><meta name=viewport content="width=device-width,initial-scale=1">
<style>__CSS__</style></head>
<body><div class=wrap id=app></div><div class=toast id=toast></div>
<script>
const $=(h)=>{const t=document.createElement('template');t.innerHTML=h.trim();return t.content.firstChild;};
const api=(p,m='GET',b)=>fetch(p,{method:m,credentials:'include',
  headers:b?{'Content-Type':'application/json'}:{},body:b?JSON.stringify(b):undefined})
  .then(async r=>{const j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(j.error||('HTTP '+r.status));return j;});
const E=(s)=>(s==null?'':String(s)).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function fmtSize(n){n=+n||0;const u=['B','KB','MB','GB','TB'];let i=0;while(n>=1024&&i<4){n/=1024;i++;}
  return (i===0?n:n.toFixed(1))+' '+u[i];}
function when(t){return t?new Date(t*1000).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):'—';}
function toast(m,bad){const t=document.getElementById('toast');t.textContent=m;t.className='toast'+(bad?' bad':'');
  t.style.opacity=1;setTimeout(()=>t.style.opacity=0,2600);}
let ME={auth:false},TAB='search';

async function boot(){
  try{ME=await api('/api/me');}catch(e){ME={auth:false};}
  if(!ME.auth)return renderLogin();
  if(ME.blocked)return renderBlocked();
  const path=location.pathname;
  if(path.startsWith('/admin')&&ME.admin)TAB=path==='/admin/audit'?'audit':'pending';
  render();
}
function renderLogin(){
  document.getElementById('app').innerHTML=
   '<div class=center><h2>⬇️ Grio Downloads</h2>'+
   '<p class=mut>Sign in with your Plex account to search and request downloads.</p>'+
   '<a class=btn target=_top href="/login?rd=/">Sign in with Plex</a></div>';
}
function renderBlocked(){
  document.getElementById('app').innerHTML=
   '<div class=center><h2>Access blocked</h2>'+
   '<p class=mut>Your download access has been blocked by the admin.</p>'+
   '<a class="btn sec" href=/logout>Log out</a></div>';
}
function header(){
  let tabs='<div class=tab data-t=search>Search</div><div class=tab data-t=my>My Downloads</div>';
  if(ME.admin)tabs+='<div class=tab data-t=pending>Pending</div>'+
    '<div class=tab data-t=users>Users</div><div class=tab data-t=audit>Audit</div>';
  return '<div class=bar><h2>⬇️ Grio Downloads</h2><span style="margin-left:auto"></span>'+
    '<span class=mut>'+E(ME.name)+(ME.admin?' · admin':'')+'</span>'+
    '<a class="btn sec" href=/logout>Log out</a></div>'+
    '<div class=tabs>'+tabs+'</div><div id=view></div>';
}
function render(){
  const app=document.getElementById('app');
  app.innerHTML=header();
  app.querySelectorAll('.tab').forEach(el=>{
    if(el.dataset.t===TAB)el.classList.add('on');
    el.onclick=()=>{TAB=el.dataset.t;
      history.replaceState(null,'',TAB==='pending'?'/admin':TAB==='audit'?'/admin/audit':'/');
      render();};
  });
  ({search:viewSearch,my:viewMy,pending:viewPending,users:viewUsers,audit:viewAudit}[TAB]||viewSearch)();
}

function quotaBar(used,gb){
  const pct=Math.min(100,100*used/(gb*1073741824));
  return '<div class=mut>Quota: '+fmtSize(used)+' / '+gb+' GB used</div>'+
    '<div class=quota><span style="width:'+pct+'%"></span></div>';
}

function viewSearch(){
  const v=document.getElementById('view');
  v.innerHTML='<div class=card>'+quotaBar(ME.used_bytes,ME.quota_gb)+
    (ME.require_approval?'<div class=mut>Requests require admin approval before downloading.</div>':'')+
    '<div class=bar style="margin-top:8px"><input type=search id=q placeholder="Search for a release…" autofocus>'+
    '<button class=btn id=go>Search</button></div></div><div id=results></div>';
  const run=async()=>{
    const q=document.getElementById('q').value.trim();if(!q)return;
    const res=document.getElementById('results');res.innerHTML='<div class=mut>Searching…</div>';
    try{const{results}=await api('/api/search?q='+encodeURIComponent(q));
      if(!results.length){res.innerHTML='<div class=card mut>No results.</div>';return;}
      res.innerHTML='<div class=card><table><thead><tr><th>Title</th><th>Size</th>'+
        '<th>Indexer</th><th>Seeders</th><th>Type</th><th></th></tr></thead><tbody></tbody></table></div>';
      const tb=res.querySelector('tbody');
      results.forEach(r=>{
        const tr=$('<tr></tr>');
        tr.innerHTML='<td>'+E(r.title)+'<div class=mut>'+E((r.categories||[]).join(', '))+'</div></td>'+
          '<td>'+fmtSize(r.size)+'</td><td>'+E(r.indexer)+'</td>'+
          '<td>'+(r.seeders==null?'—':r.seeders)+'</td><td>'+E(r.protocol)+'</td>'+
          '<td class=row-act></td>';
        const btn=$('<button class=btn>Request</button>');
        btn.onclick=async()=>{btn.disabled=true;
          try{const out=await api('/api/request','POST',{guid:r.guid,indexerId:r.indexerId,
              title:r.title,size:r.size,protocol:r.protocol,indexer:r.indexer,seeders:r.seeders});
            toast(out.message||'Requested');btn.textContent=out.status==='pending'?'Pending':'Requested';
            ME=await api('/api/me');
          }catch(e){toast(e.message,true);btn.disabled=false;}
        };
        tr.querySelector('.row-act').append(btn);tb.append(tr);
      });
    }catch(e){res.innerHTML='<div class="card bad">'+E(e.message)+'</div>';}
  };
  document.getElementById('go').onclick=run;
  document.getElementById('q').addEventListener('keydown',e=>{if(e.key==='Enter')run();});
}

async function viewMy(){
  const v=document.getElementById('view');v.innerHTML='<div class=mut>Loading…</div>';
  try{const{downloads,used_bytes,quota_gb}=await api('/api/my');
    let h='<div class=card>'+quotaBar(used_bytes,quota_gb)+'</div><div class=card><table>'+
      '<thead><tr><th>Title</th><th>Size</th><th>Status</th><th>Requested</th><th>Access</th></tr></thead><tbody>';
    if(!downloads.length)h+='<tr><td colspan=5 class=mut>No downloads yet — search and request something.</td></tr>';
    downloads.forEach(d=>{
      const link=d.link?'<a href="'+E(d.link)+'" target=_blank>open ↗</a>':'<span class=mut>—</span>';
      h+='<tr><td>'+E(d.title)+'</td><td>'+fmtSize(d.size_bytes)+'</td>'+
        '<td><span class="pill s-'+E(d.status)+'">'+E(d.status)+'</span></td>'+
        '<td class=mut>'+when(d.created_at)+'</td><td>'+link+'</td></tr>';
    });
    v.innerHTML=h+'</tbody></table></div>';
  }catch(e){v.innerHTML='<div class="card bad">'+E(e.message)+'</div>';}
}

async function viewPending(){
  const v=document.getElementById('view');v.innerHTML='<div class=mut>Loading…</div>';
  try{const{pending}=await api('/api/pending');
    let h='<div class=card><table><thead><tr><th>User</th><th>Title</th><th>Size</th>'+
      '<th>Type</th><th>Indexer</th><th></th></tr></thead><tbody>';
    if(!pending.length)h+='<tr><td colspan=6 class=mut>No pending requests.</td></tr>';
    v.innerHTML=h+'</tbody></table></div>';
    const tb=v.querySelector('tbody');
    pending.forEach(p=>{
      const tr=$('<tr></tr>');
      tr.innerHTML='<td>'+E(p.user_name)+'</td><td>'+E(p.title)+'</td><td>'+fmtSize(p.size_bytes)+
        '</td><td>'+E(p.protocol)+'</td><td>'+E(p.indexer)+'</td><td class=row-act></td>';
      const ok=$('<button class="btn ok">Approve</button>'),no=$('<button class="btn bad">Deny</button>');
      ok.onclick=async()=>{try{await api('/api/approve','POST',{id:p.id});toast('Approved');viewPending();}catch(e){toast(e.message,true);}};
      no.onclick=async()=>{try{await api('/api/deny','POST',{id:p.id});toast('Denied');viewPending();}catch(e){toast(e.message,true);}};
      const cell=tr.querySelector('.row-act');cell.append(ok,document.createTextNode(' '),no);tb.append(tr);
    });
  }catch(e){v.innerHTML='<div class="card bad">'+E(e.message)+'</div>';}
}

async function viewUsers(){
  const v=document.getElementById('view');v.innerHTML='<div class=mut>Loading…</div>';
  try{const{users,quota_gb}=await api('/api/users');
    let h='<div class=card><table><thead><tr><th>User</th><th>Plex ID</th><th>Requests</th>'+
      '<th>Active</th><th>Status</th><th></th></tr></thead><tbody>';
    v.innerHTML=h+'</tbody></table></div>';
    const tb=v.querySelector('tbody');
    users.forEach(u=>{
      const tr=$('<tr></tr>');
      tr.innerHTML='<td>'+E(u.name)+'<div class=mut>'+E(u.email||'')+'</div></td>'+
        '<td class=mut>'+E(u.plex_id)+'</td><td>'+u.req_count+'</td>'+
        '<td>'+fmtSize(u.active_bytes)+' / '+quota_gb+'GB</td>'+
        '<td>'+(u.blocked?'<span class="pill s-denied">blocked</span>':'<span class="pill s-completed">ok</span>')+'</td>'+
        '<td class=row-act></td>';
      const b=$('<button class="btn '+(u.blocked?'ok':'bad')+'">'+(u.blocked?'Unblock':'Block')+'</button>');
      b.onclick=async()=>{try{await api('/api/block','POST',{plex_id:u.plex_id,blocked:u.blocked?0:1});
        toast(u.blocked?'Unblocked':'Blocked');viewUsers();}catch(e){toast(e.message,true);}};
      const al=$('<a class="btn sec" href="#">Audit</a>');al.onclick=(e)=>{e.preventDefault();
        TAB='audit';AUDIT_USER=u.plex_id;history.replaceState(null,'','/admin/audit');render();};
      const cell=tr.querySelector('.row-act');cell.append(b,document.createTextNode(' '),al);tb.append(tr);
    });
  }catch(e){v.innerHTML='<div class="card bad">'+E(e.message)+'</div>';}
}

let AUDIT_USER='';
async function viewAudit(){
  const v=document.getElementById('view');v.innerHTML='<div class=mut>Loading…</div>';
  try{const{audit}=await api('/api/audit'+(AUDIT_USER?'?user='+encodeURIComponent(AUDIT_USER):''));
    let h='<div class=card><div class=bar>'+
      '<input type=text id=fu placeholder="Filter by Plex ID" value="'+E(AUDIT_USER)+'" style="max-width:240px">'+
      '<button class="btn sec" id=ff>Filter</button>'+
      (AUDIT_USER?'<button class="btn sec" id=fc>Clear</button>':'')+'</div></div>'+
      '<div class=card><table><thead><tr><th>When</th><th>User</th><th>Event</th><th>Detail</th></tr></thead><tbody>';
    if(!audit.length)h+='<tr><td colspan=4 class=mut>No events.</td></tr>';
    audit.forEach(a=>{h+='<tr><td class=mut>'+when(a.ts)+'</td><td>'+E(a.user_name||a.plex_id)+
      '</td><td><span class=pill style="background:#1e293b;color:#cbd5e1">'+E(a.event)+'</span></td>'+
      '<td>'+E(a.detail)+'</td></tr>';});
    v.innerHTML=h+'</tbody></table></div>';
    document.getElementById('ff').onclick=()=>{AUDIT_USER=document.getElementById('fu').value.trim();viewAudit();};
    if(document.getElementById('fc'))document.getElementById('fc').onclick=()=>{AUDIT_USER='';viewAudit();};
  }catch(e){v.innerHTML='<div class="card bad">'+E(e.message)+'</div>';}
}
boot();
</script></body></html>"""
PAGE = PAGE.replace("__CSS__", CSS)


# ----------------------------------------------------------------------------- main
if __name__ == "__main__":
    init_db()
    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=cleanup_loop, daemon=True).start()
    print(f"plex-download-portal on :{PORT}  admin={ADMIN_PLEX_ID}  approval={REQUIRE_APPROVAL}  "
          f"quota={QUOTA_GB}GB  retention={RETENTION_DAYS}d  qbit={bool(QBIT_USER)} sab={bool(SAB_KEY)}",
          flush=True)
    Server(("0.0.0.0", PORT), H).serve_forever()
