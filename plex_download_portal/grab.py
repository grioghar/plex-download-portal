"""Grab orchestration: push an approved/auto request to a download client."""
import time

from .config import CAT_PREFIX, SAB_KEY, QBIT_USER
from .db import db, _dblock, audit
from .notify import notify_async
from .prowlarr import prowlarr_grab
from .clients import sab_addurl, qbit_add_url
from .util import fmt_size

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
