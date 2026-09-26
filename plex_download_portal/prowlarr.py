"""Prowlarr client: search + grab."""
import json, urllib.request, urllib.parse

from .config import PROWLARR_URL, PROWLARR_KEY, UA

# ----------------------------------------------------------------------------- Prowlarr
def prowlarr_search(query):
    url = f"{PROWLARR_URL}/api/v1/search?" + urllib.parse.urlencode({"query": query, "type": "search", "limit": "100"})
    req = urllib.request.Request(url, headers={"X-Api-Key": PROWLARR_KEY, "Accept": "application/json", "User-Agent": UA})
    data = json.load(urllib.request.urlopen(req, timeout=30))
    out = []
    for r in data:
        cats = []
        for c in (r.get("categories") or []):
            nm = c.get("name") or str(c.get("id", ""))
            if nm:
                cats.append(nm)
        out.append({
            "guid": r.get("guid"),
            "indexerId": r.get("indexerId"),
            "indexer": r.get("indexer"),
            "title": r.get("title"),
            "size": int(r.get("size") or 0),
            "seeders": r.get("seeders"),
            "leechers": r.get("leechers"),
            "protocol": (r.get("protocol") or "").lower(),  # 'torrent' | 'usenet'
            "categories": cats,
            "infoUrl": r.get("infoUrl"),
        })
    return out


def prowlarr_grab(guid, indexer_id):
    """Grab via Prowlarr → it routes to the indexer's configured download client."""
    body = json.dumps({"guid": guid, "indexerId": int(indexer_id)}).encode()
    req = urllib.request.Request(f"{PROWLARR_URL}/api/v1/search", data=body, method="POST",
                                 headers={"X-Api-Key": PROWLARR_KEY, "Content-Type": "application/json",
                                          "Accept": "application/json", "User-Agent": UA})
    r = urllib.request.urlopen(req, timeout=30)
    return r.getcode() in (200, 201)
