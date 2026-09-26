#!/usr/bin/env python3
"""
plex-download-portal — thin entrypoint.

The application lives in the `plex_download_portal/` package next to this file;
this script only exists so existing invocations (`python -u /app/plex_download_portal.py`,
the compose snippet, README) keep working. `python -m plex_download_portal` is equivalent.
"""
from plex_download_portal.__main__ import main

if __name__ == "__main__":
    main()
