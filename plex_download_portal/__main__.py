"""Entrypoint: `python -m plex_download_portal`."""
import threading

from .config import PORT, ADMIN_PLEX_ID, REQUIRE_APPROVAL, QUOTA_GB, RETENTION_DAYS, QBIT_USER, SAB_KEY
from .db import init_db
from .background import poll_loop, cleanup_loop
from .handlers import Server, H

# ----------------------------------------------------------------------------- main
def main():
    init_db()
    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=cleanup_loop, daemon=True).start()
    print(f"plex-download-portal on :{PORT}  admin={ADMIN_PLEX_ID}  approval={REQUIRE_APPROVAL}  "
          f"quota={QUOTA_GB}GB  retention={RETENTION_DAYS}d  qbit={bool(QBIT_USER)} sab={bool(SAB_KEY)}",
          flush=True)
    Server(("0.0.0.0", PORT), H).serve_forever()


if __name__ == "__main__":
    main()
