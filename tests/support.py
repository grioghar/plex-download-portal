"""Shared test scaffolding: temp sqlite DB, fake request handler, sync threads.

Everything here is stdlib-only. Network calls (Prowlarr, Plex, Discord) are
never made: the tests patch the functions that would make them.
"""
import io
import json
import os
import tempfile
import time
import unittest
from email.message import Message
from unittest import mock

import plex_download_portal.db as dbmod
import plex_download_portal.files as filesmod
import plex_download_portal.handlers as handlers
from plex_download_portal.auth import sign
from plex_download_portal.config import ADMIN_PLEX_ID, COOKIE_NAME

MEMBER_ID = "42"
OTHER_ID = "77"


class SyncThread:
    """Drop-in for threading.Thread that runs the target synchronously on start()."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


class _SyncThreading:
    Thread = SyncThread


def session(plex_id, name="user", admin=None, exp_offset=3600):
    """A signed session payload the handler will accept as a cookie."""
    admin = (str(plex_id) == ADMIN_PLEX_ID) if admin is None else admin
    return {"sub": str(plex_id), "name": name, "email": f"{name}@example.invalid",
            "admin": admin, "exp": int(time.time() + exp_offset)}


class Response:
    def __init__(self, raw):
        head, _, body = raw.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        self.status = int(lines[0].split(" ", 2)[1])
        self.headers = {}
        for line in lines[1:]:
            k, _, v = line.partition(": ")
            self.headers.setdefault(k, v)
        self.body = body

    def json(self):
        return json.loads(self.body.decode())


def request(method, path, body=None, sess=None, headers=None):
    """Drive plex_download_portal.handlers.H without a socket and parse its reply."""
    h = handlers.H.__new__(handlers.H)
    msg = Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    if sess is not None:
        msg["Cookie"] = f"{COOKIE_NAME}={sign(sess)}"
    data = b""
    if body is not None:
        data = json.dumps(body).encode() if not isinstance(body, bytes) else body
        msg["Content-Length"] = str(len(data))
    h.headers = msg
    h.rfile = io.BytesIO(data)
    h.wfile = io.BytesIO()
    h.command = method
    h.path = path
    h.request_version = "HTTP/1.1"
    h.requestline = f"{method} {path} HTTP/1.1"
    h.client_address = ("127.0.0.1", 0)
    getattr(h, "do_" + method)()
    return Response(h.wfile.getvalue())


class PortalTestCase(unittest.TestCase):
    """Fresh sqlite DB per test; Discord + grab threads neutralised."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db_path = os.path.join(self.tmp.name, "test.db")
        userfiles = os.path.join(self.tmp.name, "userfiles")
        self.patch(dbmod, "DB_PATH", db_path)
        self.patch(dbmod, "USER_FILES_DIR", userfiles)
        self.patch(filesmod, "USER_FILES_DIR", userfiles)
        self.patch(handlers, "USER_FILES_DIR", userfiles)
        self.userfiles = userfiles
        dbmod.init_db()
        # never hit Discord; run "background" grab threads synchronously
        self.notify = self.patch(handlers, "notify_async", mock.Mock())
        self.patch(handlers, "threading", _SyncThreading)

    def patch(self, target, attr, value):
        p = mock.patch.object(target, attr, value)
        started = p.start()
        self.addCleanup(p.stop)
        return started

    # -- db helpers --
    def insert_request(self, plex_id, size, status="pending", title="x", **cols):
        now = int(time.time())
        row = {"plex_id": str(plex_id), "user_name": f"u{plex_id}", "title": title, "guid": f"guid-{title}",
               "indexer_id": 1, "indexer": "idx", "protocol": "torrent", "size_bytes": size,
               "category": f"dlp-{plex_id}", "status": status, "created_at": now, "updated_at": now}
        row.update(cols)
        with dbmod.db() as c:
            cur = c.execute(f"INSERT INTO requests({','.join(row)}) VALUES({','.join('?' * len(row))})",
                            tuple(row.values()))
            return cur.lastrowid

    def row(self, rid):
        with dbmod.db() as c:
            r = c.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
        return dict(r) if r else None

    def audit_events(self, plex_id=None):
        with dbmod.db() as c:
            if plex_id is None:
                rows = c.execute("SELECT event FROM audit ORDER BY id").fetchall()
            else:
                rows = c.execute("SELECT event FROM audit WHERE plex_id=? ORDER BY id", (str(plex_id),)).fetchall()
        return [r["event"] for r in rows]
