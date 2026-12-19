"""Spot copied photos: scammers lift pictures from real listings and repost them
cheaper or somewhere else. Each photo becomes a 64-bit fingerprint that survives
resizing and recompression; only the fingerprints are kept.
"""
import io
import time

import requests

try:
    from PIL import Image
except ImportError:  # the check is skipped when Pillow isn't installed
    Image = None

UA = "sf-apartment-finder/1.0 (personal, low-volume)"
PAUSE = 0.3
CLOSE = 5        # fingerprints differing in this many bits or fewer are the same photo
MAX_BYTES = 8_000_000


def fingerprint(data):
    """Difference hash as 16 hex digits; None for blank or logo-like images."""
    img = Image.open(io.BytesIO(data)).convert("L")
    lo, hi = img.resize((32, 32)).getextrema()
    if hi - lo < 60:
        return None
    px = list(img.resize((9, 8), Image.LANCZOS).tobytes())
    bits = [px[r * 9 + c] > px[r * 9 + c + 1] for r in range(8) for c in range(8)]
    if not 12 <= sum(bits) <= 52:
        return None  # mostly flat: would match unrelated pictures
    return f"{int(''.join('1' if b else '0' for b in bits), 2):016x}"


def fingerprints(listing, session):
    out = []
    for url in (listing.get("images") or [])[:4]:
        try:
            r = session.get(url.replace("_600x450.", "_300x300."), timeout=15)
            r.raise_for_status()
            if len(r.content) <= MAX_BYTES:
                fp = fingerprint(r.content)
                if fp and fp not in out:
                    out.append(fp)
        except Exception:
            pass  # a missing photo is not a signal
        time.sleep(PAUSE)
    return out


def same_photo(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count("1") <= CLOSE


def compare(listing, hashes, known):
    """Compare with the photos of listings already found. Returns one of
    ("duplicate", source)        same photos and price: the same place posted twice
    ("copied", points, reason)   same photos, but much cheaper or somewhere else
    None
    """
    worst = None
    for other_id, o in known.items():
        if other_id == listing["id"] or not o.get("hashes"):
            continue
        shared = sum(any(same_photo(h, k) for k in o["hashes"]) for h in hashes)
        # One shared picture can be a building's lobby; a manager's card has only one.
        if shared < min(2, len(o["hashes"])):
            continue
        where, price = o.get("neighborhood"), o.get("price") or 0
        if price == listing["price"]:
            if shared >= 2:
                return "duplicate", o["source"]
        elif price and listing["price"] < 0.85 * price:
            worst = ("copied", 5, f"same photos as a {o['source']} listing at ${price:,}")
        elif where and listing.get("neighborhood") and where != listing["neighborhood"] and not worst:
            worst = ("copied", 3, f"same photos as a {o['source']} listing in {where.title()}")
    return worst


def new_session():
    s = requests.Session()
    s.headers["User-Agent"] = UA
    return s
