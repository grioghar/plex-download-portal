"""Download clients: qBittorrent + SABnzbd."""
import re, json, time, urllib.request, urllib.parse

from .config import QBIT_URL, QBIT_USER, QBIT_PASS, SAB_URL, SAB_KEY, UA

# ----------------------------------------------------------------------------- qBittorrent
_qbit_cookie = {"v": None, "ts": 0}


def qbit_login():
    if not (QBIT_USER and QBIT_PASS):
        return None
    if _qbit_cookie["v"] and time.time() - _qbit_cookie["ts"] < 1800:
        return _qbit_cookie["v"]
    data = urllib.parse.urlencode({"username": QBIT_USER, "password": QBIT_PASS}).encode()
    req = urllib.request.Request(f"{QBIT_URL}/api/v2/auth/login", data=data, method="POST",
                                 headers={"Referer": QBIT_URL, "User-Agent": UA,
                                          "Content-Type": "application/x-www-form-urlencoded"})
    r = urllib.request.urlopen(req, timeout=15)
    sc = r.headers.get("Set-Cookie", "")
    m = re.search(r"SID=([^;]+)", sc)
    if not m:
        raise RuntimeError("qbit login: no SID")
    _qbit_cookie["v"] = "SID=" + m.group(1); _qbit_cookie["ts"] = time.time()
    return _qbit_cookie["v"]


def qbit_req(path, params=None, post=False):
    cookie = qbit_login()
    if cookie is None:
        raise RuntimeError("qbit not configured")
    if post:
        data = urllib.parse.urlencode(params or {}).encode()
        req = urllib.request.Request(f"{QBIT_URL}{path}", data=data, method="POST",
                                     headers={"Cookie": cookie, "Referer": QBIT_URL, "User-Agent": UA,
                                              "Content-Type": "application/x-www-form-urlencoded"})
    else:
        url = f"{QBIT_URL}{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"Cookie": cookie, "Referer": QBIT_URL, "User-Agent": UA})
    r = urllib.request.urlopen(req, timeout=20)
    return r.read()


def qbit_add_url(link, category):
    """Direct add (fallback path) — torrent magnet or .torrent URL, tagged with per-user category."""
    qbit_req("/api/v2/torrents/add", {"urls": link, "category": category, "paused": "false"}, post=True)
    return True


def qbit_info(category=None):
    params = {"category": category} if category else None
    raw = qbit_req("/api/v2/torrents/info", params)
    return json.loads(raw or b"[]")


def qbit_files(torrent_hash):
    raw = qbit_req("/api/v2/torrents/files", {"hash": torrent_hash})
    return json.loads(raw or b"[]")


def qbit_delete(torrent_hash, delete_files=True):
    qbit_req("/api/v2/torrents/delete",
             {"hashes": torrent_hash, "deleteFiles": "true" if delete_files else "false"}, post=True)


# ----------------------------------------------------------------------------- SABnzbd
def sab_call(mode, extra=None):
    params = {"mode": mode, "apikey": SAB_KEY, "output": "json"}
    if extra:
        params.update(extra)
    url = f"{SAB_URL}/api?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return json.loads(urllib.request.urlopen(req, timeout=20).read() or b"{}")


def sab_addurl(link, category):
    return sab_call("addurl", {"name": link, "cat": category})


def sab_history(category=None):
    extra = {"limit": "200"}
    if category:
        extra["cat"] = category
    j = sab_call("history", extra)
    return ((j.get("history") or {}).get("slots")) or []


def sab_delete(nzo_id):
    # del_files=1 removes downloaded data too
    sab_call("history", {"name": "delete", "value": nzo_id, "del_files": "1"})
