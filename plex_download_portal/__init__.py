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


