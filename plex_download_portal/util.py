"""Formatting helpers."""
import html

# ----------------------------------------------------------------------------- formatting
def fmt_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)
