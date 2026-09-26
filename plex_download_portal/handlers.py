"""HTTP request handler (routes) and the threading server."""
import os, re, json, time, threading, mimetypes, urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn

from .config import (COOKIE_NAME, COOKIE_DOMAIN, REQUIRE_APPROVAL, QBIT_USER, SAB_KEY, ADMIN_PLEX_ID,
                     SESSION_DAYS, QUOTA_GB, QUOTA_BYTES, CAT_PREFIX, PUBLIC_URL, USER_FILES_DIR)
from .db import db, _dblock, audit, upsert_user, is_blocked
from .quota import user_active_bytes
from .auth import sign, verify, plex_pin, plex_auth_url, plex_poll, plex_user, is_member
from .notify import notify_async
from .prowlarr import prowlarr_search
from .files import safe_name
from .grab import do_grab
from .util import fmt_size, esc
from .frontend import CSS, PAGE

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
