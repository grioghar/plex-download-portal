# plex-download-portal

A **Plex-member-gated download portal that sits in front of Prowlarr**. Server
members sign in with their Plex account, search Prowlarr's indexers, and request
releases. The admin (you — `ADMIN_PLEX_ID`) gets strict controls: an approval
queue, per-user quotas, user blocking, a full audit log, and Discord
notifications on every search and request. Completed files are isolated per
user and served over auth-checked private links. Old files auto-expire.

Single-file, **stdlib-only** Python 3.12 (`http.server`, `sqlite3`, `urllib`,
`hmac`, `threading`, `shutil`). Mirrors the architecture of `notes-portal` and
`discord-silent-relay` in this repo.

---

## Architecture

```
   member ──Plex PIN OAuth──►  plex-download-portal  ──search──►  Prowlarr ──► indexers
                                      │                  ──grab───►  Prowlarr ──► qBittorrent / SABnzbd
   membership check ──► Tautulli      │
   notifications ─────► Discord       │ poll torrents/info + sab history (per-user category dlp-<plexid>)
                                      │ on complete: hardlink → /userfiles/<plexid>/
   member ──auth'd /files/<id>/<name>─┘ (owner-or-admin, realpath confined, Range)
   cleanup thread: delete files + torrent/nzo data older than RETENTION_DAYS
```

* **Auth** — Plex PIN OAuth; membership via Tautulli `get_users`; admin is the
  one Plex id `ADMIN_PLEX_ID`. Session is a **stateless HMAC-signed cookie**
  (`dlportal_session`) scoped to `COOKIE_DOMAIN=.grio.co`, so it works across
  the whole `*.grio.co` stack. Nothing server-side to expire/store.
* **Quota** — enforced **server-side** on the live SUM of a user's `size_bytes`
  across `pending/approved/grabbed/downloading/completed` requests. Rejected
  before anything is grabbed; re-checked at admin approval time.
* **Per-user tagging** — every grab is tagged with the qBittorrent / SABnzbd
  **category** `dlp-<plex_id>`. The poller lists torrents/history by that
  category, so a user only ever matches their own jobs.
* **File isolation** — finished files are hardlinked (copy fallback) into
  `USER_FILES_DIR/<plex_id>/`. `GET /files/<plex_id>/<name>` is served only to
  that user or the admin, with `os.path.realpath` confinement (no `../` escape)
  and HTTP `Range` for large files.

---

## Endpoints

| Method | Path | Who | Purpose |
|---|---|---|---|
| GET | `/` | member | Portal SPA (Search + My Downloads tabs) |
| GET | `/admin` | admin | Pending-queue / Users tabs |
| GET | `/admin/audit` | admin | Audit log view |
| GET | `/login` `[?rd=]` | anyone | Start Plex PIN OAuth |
| GET | `/callback` | anyone | Plex OAuth return → sets cookie |
| GET | `/logout` | anyone | Clear cookie |
| GET | `/healthz` | anyone | Liveness `{ok, approval, qbit, sab}` |
| GET | `/api/me` | member | Session + quota usage |
| GET | `/api/search?q=` | member | Proxy a Prowlarr search (logged + Discord) |
| POST | `/api/request` | member | Create a request `{guid,indexerId,title,size,protocol,indexer,seeders}` (quota-checked) |
| GET | `/api/my` | member | The caller's downloads + quota |
| GET | `/api/pending` | admin | Pending queue |
| POST | `/api/approve` | admin | `{id}` → approve & grab |
| POST | `/api/deny` | admin | `{id}` → deny (nothing downloaded) |
| GET | `/api/users` | admin | Users + per-user active bytes |
| POST | `/api/block` | admin | `{plex_id, blocked:0|1}` |
| GET | `/api/audit?user=` | admin | Audit events (optionally filtered by Plex id) |
| GET | `/files/<plex_id>/<name>` | owner/admin | Private file download (Range; dir listing for folders) |

---

## Environment variables

| Var | Default | Notes |
|---|---|---|
| `APP_SECRET` | random | **Set a stable value** (HMAC cookie key). Random ⇒ every restart logs everyone out. |
| `COOKIE_DOMAIN` | `.grio.co` | Cookie scope. |
| `COOKIE_NAME` | `dlportal_session` | |
| `PORT` | `8062` | |
| `PUBLIC_URL` | `https://downloads.grio.co` | Used in OAuth forward URL + links in Discord. |
| `ADMIN_PLEX_ID` | `1382106` | The admin (you). |
| `TAUTULLI_URL` | `http://tautulli:8181/tautulli` | Membership source. |
| `TAUTULLI_KEY` | — | Reuse the existing Tautulli API key. |
| `PROWLARR_URL` | `http://prowlarr:9696` | |
| `PROWLARR_KEY` | — | Prowlarr → Settings → General → API Key. |
| `QBIT_URL` | `http://qbittorrent:8080` | |
| `QBIT_USER` / `QBIT_PASS` | — | qBittorrent WebUI creds (for polling + fallback add). |
| `SAB_URL` | `http://sabnzbd:8081` | |
| `SAB_KEY` | — | SABnzbd API key (Config → General). |
| `QUOTA_GB` | `10` | Per-user "at a time" active limit. |
| `RETENTION_DAYS` | `14` | Auto-delete completed files older than this. |
| `REQUIRE_APPROVAL` | `true` | `false` ⇒ requests auto-grab. |
| `DISCORD_ADMIN_WEBHOOK` | — | Real Discord webhook URL (posts are silent + real UA). |
| `DATA_DIR` | `/data` | sqlite db dir. |
| `USER_FILES_DIR` | `/userfiles` | Per-user served files (must share fs with downloads — see hardlinks). |
| `SESSION_DAYS` | `30` | Cookie lifetime. |
| `POLL_SECONDS` | `60` | Completion-poll interval. |
| `CLEAN_SECONDS` | `3600` | Cleanup-scan interval. |

---

## Prowlarr download-client setup (operator must do this)

The portal grabs via **Prowlarr's grab API** (`POST /api/v1/search` with
`{guid, indexerId}`). Prowlarr then hands the release to **whatever download
client it has configured**, applying that client's category. For the portal's
per-user tracking + hardlinking to work, set Prowlarr up so grabs land in
qBittorrent/SABnzbd under the portal's per-user category scheme:

1. **Prowlarr → Settings → Download Clients → +**
   * Add **qBittorrent** (`qbittorrent:8080`, your WebUI user/pass).
   * Add **SABnzbd** (`sabnzbd:8081`, your API key) if you use usenet.
2. **Category routing.** The portal tags each user's jobs with the category
   `dlp-<plex_id>`. Prowlarr's grab call does not let an external caller set the
   category per-grab, so use **one of these** so the portal can still find the
   finished job:
   * **Recommended:** leave the Prowlarr download-client **Category blank** and
     turn on the portal's *direct-add* path for the protocols you care about (it
     adds to qBit/SAB itself with the right `dlp-<plex_id>` category). To force
     this, leave Prowlarr with **no** download client for that indexer — the
     portal then falls back to direct add. *(The portal tries Prowlarr first,
     direct add second.)*
   * **Or:** set a single shared category in Prowlarr (e.g. `dlportal`) and the
     poller will still pick up completed jobs by directory; the per-user link is
     resolved from the DB request that matches the release title. (Per-user
     category isolation is stronger — prefer the direct-add path.)
3. **Completed-download path.** Ensure qBittorrent moves completed torrents to a
   directory the portal can read at the **same in-container path** (mount the
   media drives into the portal exactly as qBit sees them — see
   `compose-snippet.yaml`). This is what lets the portal hardlink the finished
   files into `/userfiles/<plex_id>/` instantly.

> **Why hardlink:** zero extra disk + instant. Hardlinks only work within one
> filesystem, so `/userfiles` must be on the **same mount** as the download dir
> (both on `/mnt/14TB1` here). On a cross-filesystem mismatch the code copies.

---

## Security notes

* **Internet-exposed behind Plex auth only** — every member endpoint requires a
  valid signed cookie; admin endpoints additionally require `admin` in the
  token. There is no way for a member to reach an admin route.
* **Quota is server-side**, recomputed from the DB on every request and on admin
  approval — the client cannot spoof its usage.
* **File isolation**: `/files/<plex_id>/<name>` checks `admin OR sub==plex_id`,
  then `os.path.realpath`-confines the target under `USER_FILES_DIR/<plex_id>/`.
  Symlink / `../` escape is rejected; cross-user access is logged + 403'd.
* **No XSS**: all server-rendered output is `html.escape`d; the SPA escapes
  every interpolated value (`E()`), and file downloads are served
  `Content-Disposition: attachment` + `X-Content-Type-Options: nosniff`.
* **Parameterized SQL** everywhere (no string-built queries).
* **Secrets** (Prowlarr/qBit/SAB creds, `APP_SECRET`, webhook) come only from
  env; nothing is logged in clear. Discord posts use the silent flag (`1<<12`)
  and a real `User-Agent` (Cloudflare 1010 otherwise).
* **Blocking**: a blocked user is rejected at every member endpoint and at file
  access, even with a still-valid cookie (checked live against the DB).

---

## Run locally

```bash
DATA_DIR=./d USER_FILES_DIR=./d/uf DB_PATH=./d/dlportal.db PORT=8062 \
  PROWLARR_URL=http://localhost:9696 PROWLARR_KEY=... \
  TAUTULLI_KEY=... ADMIN_PLEX_ID=1382106 \
  python -u plex_download_portal.py
```

`GET /healthz` should return `{"ok": true, ...}`.

See **`INTEGRATION.md`** for the full docker-compose + NPM + `.env` wiring.
