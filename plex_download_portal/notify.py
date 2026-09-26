"""Discord admin notifications (silent)."""
import json, threading, urllib.request

from .config import DISCORD_ADMIN_WEBHOOK, UA

# ----------------------------------------------------------------------------- Discord (silent)
def discord_notify(text):
    if not DISCORD_ADMIN_WEBHOOK:
        return
    payload = json.dumps({"content": text[:1900], "flags": 1 << 12}).encode()  # SUPPRESS_NOTIFICATIONS
    req = urllib.request.Request(DISCORD_ADMIN_WEBHOOK, data=payload, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    try:
        urllib.request.urlopen(req, timeout=12)
    except Exception as e:
        print("discord err", e, flush=True)


def notify_async(text):
    threading.Thread(target=discord_notify, args=(text,), daemon=True).start()
