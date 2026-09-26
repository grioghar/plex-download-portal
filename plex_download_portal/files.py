"""Served-file helpers: safe names, per-user dirs, hardlink/copy ingest."""
import os, re, shutil

from .config import USER_FILES_DIR

# ----------------------------------------------------------------------------- file helpers
def safe_name(name):
    name = os.path.basename(name or "")
    return re.sub(r"[^A-Za-z0-9._ +\-\(\)\[\]]", "", name).strip() or "download"


def user_dir(plex_id):
    d = os.path.realpath(os.path.join(USER_FILES_DIR, str(plex_id)))
    root = os.path.realpath(USER_FILES_DIR)
    if not (d == root or d.startswith(root + os.sep)):
        raise PermissionError("path escape")
    os.makedirs(d, exist_ok=True)
    return d


def link_or_copy(src, dst):
    try:
        if os.path.exists(dst):
            return
        os.link(src, dst)  # hardlink (same filesystem) — instant, no extra space
    except Exception:
        shutil.copy2(src, dst)


def ingest_path(plex_id, content_path, label):
    """Bring a finished torrent/nzo's files into USER_FILES_DIR/<plex_id>/.
       Returns the served entry name (a file or a dir)."""
    dest_root = user_dir(plex_id)
    base = safe_name(label or os.path.basename(content_path.rstrip("/\\")))
    if os.path.isdir(content_path):
        dst_dir = os.path.join(dest_root, base)
        os.makedirs(dst_dir, exist_ok=True)
        for r, _, files in os.walk(content_path):
            rel = os.path.relpath(r, content_path)
            tgt = dst_dir if rel == "." else os.path.join(dst_dir, rel)
            os.makedirs(tgt, exist_ok=True)
            for f in files:
                link_or_copy(os.path.join(r, f), os.path.join(tgt, safe_name(f)))
        return base
    else:
        ext = os.path.splitext(content_path)[1]
        fname = base if base.endswith(ext) else base + ext
        link_or_copy(content_path, os.path.join(dest_root, fname))
        return fname
