"""Read saved-search alert emails (Zillow, Trulia, HotPads, Zumper, PadMapper,
Apartments.com) from the bot's Gmail inbox.

Those sites block bots, but they all email new matches for a saved search.
Set each saved search up with only beds, price and neighborhoods (laundry and
cats filters hide places that don't say) and have the alerts sent to the bot's
Gmail address. This module turns those emails into listings.

The sites also send "deals" and "similar places" emails that ignore the saved
filters, so nothing is taken on trust: location, laundry and cats are checked
from what the email says, and anything it doesn't say is marked "confirm".

Email layouts change without notice, so parsing is heuristic: it looks for
blocks of the email that contain a listing link and a price. Emails it can't
parse are reported in the run log so the parser can be adjusted.
"""
import email
import hashlib
import imaplib
import re
import time
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup

from . import neighborhoods as nh

SITES = {
    "hotpads.com": "HotPads",  # before Zillow, which owns both and may send their emails
    "trulia.com": "Trulia",
    "zillow.com": "Zillow",
    "zumper.com": "Zumper",
    "padmapper.com": "PadMapper",
    "apartments.com": "Apartments.com",
}

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()  # IMAP wants English names
PRICE = re.compile(r"\$\s?(\d{1,2},?\d{3})(?!\d)")
PRICE_RANGE = re.compile(r"\$\s?(\d{1,2},?\d{3})\s*(?:to|-|\u2013)\s*\$?\s?(\d{1,2},?\d{3})(?!\d)")
BEDS = re.compile(r"(\d+)\s*(?:bd|bds|bed|beds|br|bedrooms?)\b", re.I)
BATHS = re.compile(r"(\d+(?:\.\d)?)\s*(?:ba|bath|baths|bathrooms?)\b", re.I)
ADDRESS = re.compile(r"\b\d{1,5}(?:\s+[A-Z0-9][A-Za-z0-9'.-]*){1,4}?\s+(?:St|Street|Ave|Avenue|Blvd|Way|Ter|Terrace|Pl|Place|Ct|Dr|Rd|Ln|Hwy|Plz|Aly)\b[^,\n$]*(?:,\s*[^,\n$]+)?(?:,\s*CA\s*\d{5})?")


UNREADABLE = set()  # sites that sent an email with rents in it that couldn't be read this run


def _site_for(text):
    t = (text or "").lower()
    for dom, name in SITES.items():
        if dom in t or dom.split(".")[0] in t:
            return name
    return None


def _clean_url(url):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _place(text):
    """Street address or building name on a listing card."""
    t = re.sub(r"\$\s?[\d,]+(/mo)?(\s*(to|-|\u2013)\s*\$\s?[\d,]+)?", "|", re.sub(r"\s+", " ", text))  # "$6,295 251 San Jose Avenue"
    addr = ADDRESS.search(re.sub(r"\d+\s*(sq\.? ?ft|sqft)", "|", t, flags=re.I))
    m = re.search(r"\d\s*(?:ba|baths?|bathrooms?)\b(?:\s*\|\s*[\d,]+\s*sq\.?\s*ft)?\s*(.+?)"
                  r"(?:,?\s*San Francisco\b(?!,? San Francisco)|\s*Total Monthly Price|\s*View Listing|$)", t, re.I)
    name = m.group(1).strip(" ,|") if m else ""
    if not name or re.match(r"view listing", name, re.I):
        # Building cards leave out beds and baths: "$3,995 to $6,195 642 Alvarado, San Francisco View Listing"
        m = re.search(r"\|\s*(?:Total Monthly Price)?[\s|]*([^|$]{3,60}?),?\s*(?:San Francisco\b|View Listing)", t, re.I)
        name = m.group(1).strip(" ,|") if m else ""
        if re.match(r"(\d+(\.\d)?|studio)\s*(beds?|bd|br|baths?|ba|sq)?\b.{0,3}\d*\s*(beds?|baths?|bd|br|ba|sq)", name, re.I):
            name = ""
    # Zillow puts "| -- sqft | Pets" before the address; some buildings lead with a name.
    street = re.search(r"(?<![\w#-])\d{1,5}[A-Z]?\s+[A-Z0-9].*", name)
    if street and not re.match(r"\d", name):
        name = street.group(0)
    name = re.sub(r"^[\s|]*(?:(?:--|[\d,]+)\s*sq\.?\s*ft)?[\s|]*(?:pets\b)?[\s|]*", "", name, flags=re.I)
    if name and len(name) <= 60:
        return name
    return re.sub(r",?\s*(San Francisco.*|View Listing.*)$", "", addr.group(0)).strip() if addr else ""


def make_listing(text, href, site, image=None):
    """One listing from the text of its card in an email."""
    text = re.sub(r"\s+", " ", text).strip()
    prices = [int(p.replace(",", "")) for p in PRICE.findall(text)]
    prices = [p for p in prices if p >= 500]
    span = PRICE_RANGE.search(text)
    top = int(span.group(2).replace(",", "")) if span else None
    beds, baths, place = BEDS.search(text), BATHS.search(text), _place(text)
    # Links are often one-off tracking links, so the place identifies a listing.
    key = f"{place.lower()}|{beds.group(1) if beds else ''}" if place else _clean_url(href)
    place = place.rstrip(" *")
    item = {
        "id": f"{site.lower()}:" + hashlib.sha1(key.encode()).hexdigest()[:12],
        "source": site,
        "url": href,
        "title": place or text[:90],
        "price": min(prices) if prices else None,
        "beds": int(beds.group(1)) if beds else None,
        "baths": float(baths.group(1)) if baths else None,
        "address": f"{place}, San Francisco, CA" if re.match(r"\d+(\w|-\d+)?\s+\w", place) else "",
        "lat": None, "lon": None, "neighborhood": None,
        "body": text,
        "attrs": [],
        "images": [image] if image else [],
        "image_count": None,
        "from_email": True,
    }
    if top and prices and top > min(prices):
        item["price_to"] = top
    if re.search(r"\|\s*Pets\b", text):  # Zillow's own tag
        item["likely"] = {"cats": ["yes", "Zillow says pets are allowed"]}
    return item


def place_listing(item, wanted, geocode, find_building=None):
    """Set the neighborhood, or location_unknown when the email doesn't say."""
    item["location_unknown"] = False
    if item["address"]:  # first: 2037 Castro St is in Noe Valley, not the Castro
        item["lat"], item["lon"] = geocode(item["address"])
        if item["lat"] is not None:
            item["neighborhood"] = nh.from_coords(item["lat"], item["lon"], wanted)
            return item
    elif find_building and not PRICE.search(item["title"]):
        item["lat"], item["lon"] = find_building(item["title"])
        if item["lat"] is not None:
            item["neighborhood"] = nh.from_coords(item["lat"], item["lon"], wanted)
            return item
    item["neighborhood"] = nh.from_text(item["title"], wanted)
    if item["neighborhood"] or nh.is_known_other(item["title"] + " " + item["body"]):
        return item
    item["location_unknown"] = item["lat"] is None
    return item


def reread(old, wanted, geocode, find_building=None):
    """A saved listing read again from its email text, after a change to the parser."""
    new = place_listing(make_listing(old["body"], old["url"], old["source"]), wanted, geocode, find_building)
    old.pop("price_to", None)
    old = {**old, **{k: new[k] for k in ("price_to", "likely") if k in new}}
    return {**old, **{k: new[k] for k in ("id", "title", "price", "beds", "baths", "address", "lat", "lon", "neighborhood", "location_unknown")}}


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


NOT_A_PHOTO = re.compile(r"dot\.gif|spacer|pixel|blank|/icons?/|logo|badge|email-statics|\.gif\b|\.svg\b", re.I)


def real_photo(url):
    return bool(re.match(r"https?://", url or "")) and not NOT_A_PHOTO.search(url)


def _photos_in(block):
    for el in block.find_all(True):
        style = re.search(r"url\(\s*['\"]?(https?://[^'\")\s]+)", el.get("style") or "")
        small = any(re.fullmatch(r"\d{1,2}(px)?", str(el.get(k) or "")) for k in ("width", "height"))
        for url in (el.get("src") if el.name == "img" and not small else None, el.get("background"), style and style.group(1)):
            if real_photo(url):
                yield url


def _photo(block):
    """The photo on a listing's card. Zillow puts it in a separate part of the card, beside
    blank spacer images, so the search widens until it would reach another listing."""
    if block is None:
        return None
    prices = PRICE.findall(block.get_text(" ", strip=True))
    for _ in range(8):
        if block is None or block.name in ("body", "[document]") or PRICE.findall(block.get_text(" ", strip=True)) != prices:
            return None
        photos = list(dict.fromkeys(_photos_in(block)))
        if photos:
            return photos[0]
        block = block.parent
    return None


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
        item = make_listing(text, href, site, _photo(block))
        kept = found.setdefault(item["id"], item)
        kept["images"] = kept["images"] or item["images"]
    return list(found.values())


def collect(user, app_password, log=print, days=3, tries=3, wait=10):
    """Listings from the last few days of alerts. Emails already read are read again
    (known listings are skipped later), so a failed run loses nothing."""
    if not (user and app_password):
        log("email alerts: skipped (no Gmail set up)")
        return []
    for n in range(1, tries + 1):
        try:
            return _read_inbox(user, app_password, log, days)
        except (OSError, imaplib.IMAP4.abort) as e:  # dropped or silent connection; a refused login isn't retried
            if n == tries:
                raise
            log(f"email alerts: Gmail connection failed ({e}), trying again")
            time.sleep(wait)


def _read_inbox(user, app_password, log, days):
    out = []
    # Without a timeout, a connection that goes silent holds up the whole run for 15 minutes.
    box = imaplib.IMAP4_SSL("imap.gmail.com", timeout=30)
    try:
        box.login(user, app_password)
        box.select("INBOX")
        since = datetime.now(timezone.utc) - timedelta(days=days)
        typ, data = box.search(None, "SINCE", f"{since.day:02d}-{MONTHS[since.month - 1]}-{since.year}")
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
            html = _html_of(msg)
            items = parse_email_html(html, site)
            log(f"email alerts: {site} '{_subject(msg)[:60]}' -> {len(items)} listings")
            if not items:
                log(f"email alerts: could not find listings in a {site} email; parser may need an update")
                if PRICE.search(BeautifulSoup(html, "html.parser").get_text(" ")):
                    UNREADABLE.add(site)
            out.extend(items)
    finally:
        try:
            box.logout()
        except Exception:
            pass
    return out
