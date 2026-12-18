"""Read saved-search alert emails (Zillow, Trulia, HotPads, Zumper, PadMapper,
Apartments.com) from the bot's Gmail inbox.

Those sites block bots, but they all email new matches for a saved search.
Set each saved search up with your filters (2+ beds, <= $8,000, in-unit
laundry, cats OK, your neighborhoods) and have the alerts sent to the bot's
Gmail address. This module turns those emails into listings.

Email layouts change without notice, so parsing is heuristic: it looks for
blocks of the email that contain a listing link and a price. Emails it can't
parse are reported in the run log so the parser can be adjusted.
"""
import email
import hashlib
import imaplib
import re
from email.header import decode_header, make_header
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup

SITES = {
    "zillow.com": "Zillow",
    "trulia.com": "Trulia",
    "hotpads.com": "HotPads",
    "zumper.com": "Zumper",
    "padmapper.com": "PadMapper",
    "apartments.com": "Apartments.com",
}

PRICE = re.compile(r"\$\s?(\d{1,2},?\d{3})(?!\d)")
BEDS = re.compile(r"(\d+)\s*(?:bd|bds|bed|beds|br|bedrooms?)\b", re.I)
BATHS = re.compile(r"(\d+(?:\.\d)?)\s*(?:ba|bath|baths|bathrooms?)\b", re.I)
ADDRESS = re.compile(r"\b\d{1,5}(?:\s+[A-Z0-9][A-Za-z0-9'.-]*){1,4}?\s+(?:St|Street|Ave|Avenue|Blvd|Way|Ter|Terrace|Pl|Place|Ct|Dr|Rd|Ln|Hwy|Plz|Aly)\b[^,\n$]*(?:,\s*[^,\n$]+)?(?:,\s*CA\s*\d{5})?")


def _site_for(text):
    t = (text or "").lower()
    for dom, name in SITES.items():
        if dom in t or dom.split(".")[0] in t:
            return name
    return None


def _clean_url(url):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _subject(msg):
    try:
        return str(make_header(decode_header(msg.get("Subject", ""))))
    except Exception:
        return msg.get("Subject", "")


def _html_of(msg):
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if payload:
                return payload.decode(part.get_content_charset() or "utf-8", "replace")
    return ""


def parse_email_html(html, site):
    """Return listing dicts found in one alert email."""
    soup = BeautifulSoup(html, "html.parser")
    found = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not href.startswith("http"):
            continue
        # Walk up until the block has a price in it (one listing card).
        block = a
        text = ""
        for _ in range(6):
            block = block.parent
            if block is None:
                break
            text = block.get_text(" ", strip=True)
            if PRICE.search(text):
                break
        if not text or not PRICE.search(text) or len(text) > 600:
            continue  # not a card, or we climbed into the whole email
        prices = [int(p.replace(",", "")) for p in PRICE.findall(text)]
        price = min(p for p in prices if p >= 500) if any(p >= 500 for p in prices) else None
        beds = BEDS.search(text)
        baths = BATHS.search(text)
        addr = ADDRESS.search(text)
        img = block.find("img") if block else None
        key = (addr.group(0).strip().lower() if addr else "") or _clean_url(href)
        if key in found:
            continue
        found[key] = {
            "id": f"{site.lower()}:" + hashlib.sha1(key.encode()).hexdigest()[:12],
            "source": site,
            "url": href,
            "title": addr.group(0).strip() if addr else text[:90],
            "price": price,
            "beds": int(beds.group(1)) if beds else None,
            "baths": float(baths.group(1)) if baths else None,
            "address": addr.group(0).strip() if addr else "",
            "body": text,
            "attrs": [],
            "images": [img["src"]] if img is not None and img.get("src", "").startswith("http") else [],
            "image_count": None,
            # The saved search on the site applies these filters.
            "from_saved_search": True,
        }
    return list(found.values())


def collect(user, app_password, log=print):
    if not (user and app_password):
        log("email alerts: skipped (no Gmail set up)")
        return []
    out = []
    box = imaplib.IMAP4_SSL("imap.gmail.com")
    try:
        box.login(user, app_password)
        box.select("INBOX")
        typ, data = box.search(None, "UNSEEN")
        ids = data[0].split() if typ == "OK" else []
        for num in ids:
            typ, msg_data = box.fetch(num, "(RFC822)")  # marks it read
            if typ != "OK":
                continue
            msg = email.message_from_bytes(msg_data[0][1])
            sender = msg.get("From", "")
            site = _site_for(sender)
            if not site:
                continue
            items = parse_email_html(_html_of(msg), site)
            log(f"email alerts: {site} '{_subject(msg)[:60]}' -> {len(items)} listings")
            if not items:
                log(f"email alerts: could not find listings in a {site} email; parser may need an update")
            out.extend(items)
    finally:
        try:
            box.logout()
        except Exception:
            pass
    return out
