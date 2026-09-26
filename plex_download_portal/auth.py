"""Signed session cookie + Plex PIN OAuth + Tautulli membership check."""
import json, time, hmac, hashlib, base64, urllib.request, urllib.parse

from .config import SECRET, PLEX_HDR, PUBLIC_URL, CLIENT_ID, PRODUCT, ADMIN_PLEX_ID, TAUTULLI_URL, TAUTULLI_KEY

# ----------------------------------------------------------------------------- signed cookie
def _b64e(b): return base64.urlsafe_b64encode(b).rstrip(b"=")
def _b64d(b): return base64.urlsafe_b64decode(b + b"=" * (-len(b) % 4))


def sign(payload):
    raw = _b64e(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64e(hmac.new(SECRET, raw, hashlib.sha256).digest())
    return (raw + b"." + sig).decode()


def verify(tok):
    try:
        raw, sig = tok.encode().rsplit(b".", 1)
        if not hmac.compare_digest(sig, _b64e(hmac.new(SECRET, raw, hashlib.sha256).digest())):
            return None
        d = json.loads(_b64d(raw))
        return d if d.get("exp", 0) > time.time() else None
    except Exception:
        return None


# ----------------------------------------------------------------------------- Plex OAuth + membership
def plex_pin():
    r = urllib.request.Request("https://plex.tv/api/v2/pins?strong=true", data=b"", headers=PLEX_HDR, method="POST")
    j = json.load(urllib.request.urlopen(r, timeout=10)); return j["id"], j["code"]


def plex_auth_url(code, pin_id, rd):
    fwd = f"{PUBLIC_URL}/callback?pin={pin_id}" + (("&rd=" + urllib.parse.quote(rd, safe="")) if rd else "")
    q = urllib.parse.urlencode({"clientID": CLIENT_ID, "code": code,
                                "context[device][product]": PRODUCT, "forwardUrl": fwd})
    return "https://app.plex.tv/auth#?" + q


def plex_poll(pin_id):
    r = urllib.request.Request(f"https://plex.tv/api/v2/pins/{pin_id}?X-Plex-Client-Identifier={CLIENT_ID}", headers=PLEX_HDR)
    return json.load(urllib.request.urlopen(r, timeout=10)).get("authToken")


def plex_user(token):
    r = urllib.request.Request("https://plex.tv/api/v2/user", headers={**PLEX_HDR, "X-Plex-Token": token})
    return json.load(urllib.request.urlopen(r, timeout=10))


def is_member(user):
    if str(user.get("id")) == ADMIN_PLEX_ID:
        return True
    try:
        u = f"{TAUTULLI_URL}/api/v2?apikey={TAUTULLI_KEY}&cmd=get_users"
        users = json.load(urllib.request.urlopen(u, timeout=8))["response"]["data"]
    except Exception:
        return False
    uid, em = str(user.get("id")), (user.get("email") or "").lower()
    return any(str(m.get("user_id")) == uid or (em and (m.get("email") or "").lower() == em) for m in users)
