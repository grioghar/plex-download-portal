"""Background threads: completion poller (qBit/SAB) and stale cleanup."""
import os, time, shutil, urllib.parse

from .config import CAT_PREFIX, QBIT_USER, SAB_KEY, PUBLIC_URL, POLL_SECONDS, CLEAN_SECONDS, RETENTION_DAYS
from .db import db, _dblock, audit
from .notify import notify_async
from .clients import qbit_info, qbit_delete, sab_history, sab_delete
from .files import user_dir, ingest_path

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
