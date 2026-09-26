# Integrating plex-download-portal into the Plex stack

Step-by-step to wire `plex-download-portal` into `hosts/docker/` alongside
`notes-portal`, `prowlarr`, `qbittorrent`, and `sabnzbd`.

---

## 1. Drop the code in

```
hosts/docker/
  plex-download-portal/
    plex_download_portal.py      # thin entrypoint (mounted read-only at /app)
    plex_download_portal/        # the package: config, auth, prowlarr, quota, handlers, ...
  plex-download-portal-data/     # created on first run (sqlite db)
```

Mirror notes-portal: the script directory is mounted `:ro` at `/app` and run
with `python -u /app/plex_download_portal.py`.

---

## 2. Add env vars to `hosts/docker/.env`

```dotenv
# --- plex-download-portal ---
# Generate once and keep stable (otherwise restarts log everyone out):
#   openssl rand -base64 48
DLPORTAL_APP_SECRET=__CHANGE_ME__

# Prowlarr → Settings → General → API Key
DLPORTAL_PROWLARR_KEY=__CHANGE_ME__

# qBittorrent WebUI login (Settings → Web UI) — used for completion polling + fallback add
DLPORTAL_QBIT_USER=__CHANGE_ME__
DLPORTAL_QBIT_PASS=__CHANGE_ME__

# SABnzbd API key (Config → General → API Key) — only if you use usenet
DLPORTAL_SAB_KEY=__CHANGE_ME__

# A Discord webhook for admin alerts (channel → Integrations → Webhooks → New)
DLPORTAL_DISCORD_ADMIN_WEBHOOK=https://discord.com/api/webhooks/__CHANGE_ME__
```

> `TAUTULLI_KEY` reuses the existing `${HOMEPAGE_VAR_TAUTULLI_KEY}` already in
> your `.env` (same as notes-portal), so there's nothing new to add for
> membership. `ADMIN_PLEX_ID=1382106` is hard-set in the compose block.

---

## 3. Add the compose service

Paste the block from **`compose-snippet.yaml`** into
`hosts/docker/docker-compose.yaml` (next to notes-portal). Key points already
baked into that block:

* `image: python:3.12.14-slim` (pinned), `command: python -u /app/plex_download_portal.py`, plus a `healthcheck` on `GET /healthz`
* `./plex-download-portal:/app:ro` and `./plex-download-portal-data:/data`
* **Userfiles on the same fs as downloads** for hardlinks:
  `/mnt/14TB1/dlportal-userfiles:/userfiles`
* **Same media-drive mounts qBit/SAB use**, at the same in-container paths
  (`/14TB1` …), so a completed torrent's `content_path` resolves to a real file
  the portal can hardlink.

Then:

```bash
docker compose up -d plex-download-portal
docker compose logs -f plex-download-portal   # expect: "plex-download-portal on :8062 …"
curl -s http://localhost:8062/healthz
```

---

## 4. NPM proxy host — `downloads.grio.co`

In Nginx Proxy Manager (same as the other `*.grio.co` hosts):

| Field | Value |
|---|---|
| Domain Names | `downloads.grio.co` |
| Scheme | `http` |
| Forward Hostname | `plex-download-portal` (docker service name) |
| Forward Port | `8062` |
| Websockets | on |
| Block Common Exploits | on |
| SSL | request a Let's Encrypt cert, **Force SSL** + HTTP/2 on |

**Advanced** (allow large file downloads through the proxy):

```nginx
client_max_body_size 0;
proxy_request_buffering off;
proxy_buffering off;
proxy_read_timeout 3600s;
proxy_send_timeout 3600s;
```

Point a `downloads` DNS record (CNAME/A) at the NPM host. The portal sets its
cookie on `.grio.co`, so a member already signed into notes.grio.co etc. is
recognized here too.

---

## 5. Prowlarr / qBittorrent / SABnzbd wiring

### Prowlarr
* **Settings → General → API Key** → `DLPORTAL_PROWLARR_KEY`.
* **Settings → Download Clients**: add qBittorrent (`qbittorrent:8080`) and, if
  used, SABnzbd (`sabnzbd:8081`). The portal grabs via Prowlarr's
  `POST /api/v1/search`, which routes to these.
* **Per-user category** — Prowlarr's grab API can't take a per-call category, so
  for strong per-user isolation prefer the portal's **direct-add** path: remove
  the download client from the indexers you want the portal to handle, and the
  portal will add to qBit/SAB itself with category `dlp-<plex_id>`. (It tries
  Prowlarr first, then falls back to direct add.) If you keep Prowlarr's client,
  the poller still matches finished jobs to the requesting user by title.

### qBittorrent
* **Settings → Web UI**: set a username/password → `DLPORTAL_QBIT_*`. (If you run
  with "Bypass authentication for clients on localhost/subnet", ensure the
  portal container's subnet is NOT bypassed, or set explicit creds — the portal
  logs in with user/pass.)
* **Settings → Downloads**: keep a real completed-files dir on `/mnt/14TB1` so
  the portal (which mounts `/14TB1`) can hardlink it.

### SABnzbd
* **Config → General → API Key** → `DLPORTAL_SAB_KEY`.
* Completed dir on a drive the portal mounts (same as qBit).

---

## 6. Verify end-to-end

1. Visit `https://downloads.grio.co` → **Sign in with Plex** → land on the
   portal (members) / with the admin tabs (you).
2. Search a term → results table; Discord gets `🔎 <you> searched: …`.
3. Click **Request** on a small item → with `REQUIRE_APPROVAL=true` it shows
   *pending*; Discord gets `⬇️ … requested …`.
4. As admin, open **Pending → Approve** → the portal grabs it; **My Downloads**
   moves `grabbed → downloading → completed`; Discord gets `✅ grab sent` then
   `📦 completed` with a private link.
5. Open the private link `/files/<your id>/<name>` → it downloads (and a second
   member cannot open your link → 403, logged in **Audit**).
6. Confirm quota: queue items summing past `QUOTA_GB` → the request is rejected
   with a clear message.
7. After `RETENTION_DAYS`, the cleanup thread deletes the files + torrent/nzo and
   logs `cleanup` in the audit log.

---

## Notes / things to double-check on your setup

* **`APP_SECRET` must be stable.** It's the HMAC key for the session cookie.
* **Hardlink filesystem.** `/userfiles` and the download dir must be the same
  mount (`/mnt/14TB1`) or the portal copies (slower, uses space). Adjust the
  mounts in `compose-snippet.yaml` if your completed dir lives elsewhere.
* **Direct-add fallback uses `guid` as the link.** Many torrent indexers expose
  a usable magnet/`.torrent` URL as the release `guid`/`downloadUrl`; some don't.
  The robust path is letting **Prowlarr** grab (it resolves the real download
  URL). The portal prefers Prowlarr and only falls back to direct add.
