"""Environment-driven configuration (evaluated once at import time)."""
import os, secrets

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
