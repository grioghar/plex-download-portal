"""Per-user quota accounting: the live sum of a user's active download sizes."""
from .db import db

# active = counts against quota & not cleaned up
ACTIVE_STATUSES = ("pending", "approved", "grabbed", "downloading", "completed")


def user_active_bytes(plex_id):
    qmarks = ",".join("?" * len(ACTIVE_STATUSES))
    with db() as c:
        r = c.execute(f"SELECT COALESCE(SUM(size_bytes),0) AS s FROM requests "
                      f"WHERE plex_id=? AND status IN ({qmarks})",
                      (str(plex_id), *ACTIVE_STATUSES)).fetchone()
    return int(r["s"] or 0)
