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
FROM_PRICE = re.compile(r"\$\s?\d{1,2},?\d{3}\s*\+")  # "$3,985+/mo"
BED_RANGE = re.compile(r"\b(studio|\d+)\s*(?:beds?\s*)?(?:to|-|\u2013)\s*(\d+)\s*(?:bd|beds?|br|bedrooms?)\b", re.I)
BATHS = re.compile(r"(\d+(?:\.\d)?)\s*(?:ba|bath|baths|bathrooms?)\b", re.I)
ADDRESS = re.compile(r"\b\d{1,5}(?:\s+[A-Z0-9][A-Za-z0-9'.-]*){1,4}?\s+(?:St|Street|Ave|Avenue|Blvd|Way|Ter|Terrace|Pl|Place|Ct|Dr|Rd|Ln|Hwy|Plz|Aly)\b[^,\n$]*(?:,\s*[^,\n$]+)?(?:,\s*CA\s*\d{5})?")


UNREADABLE = set()  # sites that sent an email with rents in it that couldn't be read this run


def _site_for(text):
    t = (text or "").lower()
    for dom, name in SITES.items():
        if dom in t or dom.split(".")[0] in t:
            return name
    return None


def _no_ids(url):
    """HotPads links and photos work without the part that identifies whose alert it was; the dashboard is public."""
    return _clean_url(url) if re.match(r"https?://(www\.)?hotpads\.com/", url or "") else url


def _clean_url(url):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _place(text):
    """Street address or building name on a listing card."""
    t = re.sub(r"\$\s?[\d,]+\+?(/mo)?(\s*(to|-|\u2013)\s*\$\s?[\d,]+)?", "|", re.sub(r"\s+", " ", text))  # "$6,295 251 San Jose Avenue"
    addr = ADDRESS.search(re.sub(r"\d+\s*(sq\.? ?ft|sqft)", "|", t, flags=re.I))
    m = re.search(r"\d\s*(?:ba|baths?|bathrooms?)\b(?:\s*\|\s*[\d,]+\s*sq\.?\s*ft)?\s*(.+?)"
                  r"(?:,?\s*San Francisco\b(?!,? San Francisco)|\s*Total Monthly Price|\s*View Listing|$)", t, re.I)
    name = m.group(1).strip(" ,|") if m else ""
    if not name or re.match(r"view listing", name, re.I):
        # Building cards leave out beds and baths: "$3,995 to $6,195 642 Alvarado, San Francisco View Listing"
        m = re.search(r"\|\s*(?:Total Monthly Price)?[\s|]*([^|$]{3,60}?),?\s*(?:San Francisco\b|View Listing)", t, re.I)
        name = m.group(1).strip(" ,|") if m else ""
        name = re.sub(r"^(?:(?:New!|Total price)\s*)*(?:studio|\d+)(?:\s*(?:to|-|\u2013)\s*\d+)?\s*beds?\s+(?!\W*\d+(?:\.\d)?\s*ba)", "", name, flags=re.I)  # HotPads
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


# "$4,984+/mo New! Total price 1 to 3 beds The Landing 1395 22nd St, San Francisco, CA 94107 Contact View listing"
HOTPADS_CARD = re.compile(
    r"\$[\d,]+\+?/mo\s+(?:(?:New!|Total price|Price (?:drop|cut|reduced)!?)\s+)*(?:(?:studio|\d+)(?:\s*(?:to|-|\u2013)\s*\d+)?(?:\s*(?:beds?|bd))?\b[\s,|]*)?"
    r"(?:[\d.]+(?:\s*(?:to|-|\u2013)\s*[\d.]+)?\s*(?:baths?|ba)\b[\s,|]*)?(?:[\d,]+\+?\s*sq\.?\s*ft\.?[\s,|]*)?(?P<place>.*?),?\s*San Francisco,\s*CA\s*(?P<zip>\d{5})", re.I)


def _hotpads_card(text):
    """The first listing in a piece of a HotPads email, without the "Your saved search
    San Francisco $3500-$10000" heading above it. "" when there is none."""
    m = re.search(r"\$[\d,]+\+?/mo\b", text)
    return re.split(r"(?<=View listing)", text[m.start():])[0] if m else ""


def _hotpads_place(text):
    """(title, street, zip): "The Landing 1395 22nd St" is a building's name and then its address."""
    m = HOTPADS_CARD.match(text)
    if not m:
        return "", "", ""
    place = m.group("place").strip(" ,|")
    starts = list(re.finditer(r"(?<!\S)\d{1,5}[A-Z]?(?:-\d{1,5})?\s+(?:\d+(?:st|nd|rd|th)\b|[A-Za-z])", place, re.I))
    if not starts:
        return place, "", m.group("zip")
    street, name = place[starts[-1].start():], place[:starts[-1].start()].strip(" ,|")
    if "#" in name:
        return name, street, m.group("zip")
    repeated = re.match(r"\d+", street).group(0) in re.findall(r"\d+", name[:6]) and not re.match(r"[A-Za-z]", name)
    return (f"{name}, {street}" if name and not repeated else street), street, m.group("zip")


# San Francisco zip codes with none of the wanted neighborhoods in them.
FAR_ZIPS = {"94104", "94105", "94108", "94111", "94112", "94121", "94123", "94124", "94130", "94132", "94133", "94134", "94158"}


def is_banner(text):
    """A promotion above the listings ("Check out these places starting at $4,200"), not a place."""
    return bool(re.search(r"starting at \$|check out these|match your saved search|explore (new|more) ", text, re.I)) and not (BEDS.search(text) or BATHS.search(text))


def other_city(text):
    """The email gives a zip code, and it isn't a San Francisco one."""
    zips = re.findall(r"\b[A-Z]{2} (\d{5})\b", text)
    return bool(zips) and not any(z.startswith("941") for z in zips)


def make_listing(text, href, site, image=None):
    """One listing from the text of its card in an email."""
    text = re.sub(r"\s+", " ", text).strip()
    if site == "HotPads":
        text = _hotpads_card(text) or text
    prices = [int(p.replace(",", "")) for p in PRICE.findall(text)]
    prices = [p for p in prices if p >= 500]
    span = PRICE_RANGE.search(text)
    top = int(span.group(2).replace(",", "")) if span else None
    beds, baths, place = BEDS.search(text), BATHS.search(text), _place(text)
    # Links are often one-off tracking links, so the place identifies a listing.
    # Without a place, the same card in several emails is told apart by its photo, rent and size.
    sqft = re.search(r"([\d,]+)\s*sq\.?\s*ft", text, re.I)
    key = f"{place.lower()}|{beds.group(1) if beds else ''}" if place else "|".join(
        ["no address", urlsplit(image or "").path] + [str(p) for p in prices] + [m.group(1) if m else "" for m in (beds, baths, sqft)]) if prices and beds else _clean_url(href)
    place = place.rstrip(" *")
    inside = re.search(r"\((\d{2,5} [A-Z][A-Za-z ]+)\)", place)  # "096 (700 Presidio)"
    if inside:
        place = inside.group(1)
    title, address = place, f"{place}, San Francisco, CA" if re.match(r"\d+(\w|-\d+)?\s+\w", place) else ""
    if site == "HotPads" and HOTPADS_CARD.match(text):
        title, street, zipcode = _hotpads_place(text)
        address = f"{street}, San Francisco, CA {zipcode}" if street else ""
        key = f"{(street or title + zipcode).lower()}|{beds.group(1) if beds else ''}"
    item = {
        "id": f"{site.lower()}:" + hashlib.sha1(key.encode()).hexdigest()[:12],
        "source": site,
        "url": _no_ids(href),
        "title": title or text[:90],
        "price": min(prices) if prices else None,
        "beds": int(beds.group(1)) if beds else None,
        "baths": float(baths.group(1)) if baths else None,
        "address": address,
        "lat": None, "lon": None, "neighborhood": None,
        "body": text,
        "attrs": [],
        "images": [_no_ids(image).replace(".thumb", ".medium") if "hotpads.com" in image else image] if image else [],  # HotPads emails link tiny ones
        "image_count": None,
        "from_email": True,
    }
    if top and prices and top > min(prices):
        item["price_to"] = top
    sizes = BED_RANGE.search(text)
    sizes = sizes if sizes and (sizes.group(1).lower() == "studio" or int(sizes.group(1)) < int(sizes.group(2))) else None
    if sizes:  # a building: "Studio to 2 beds"
        item["beds"] = int(sizes.group(2))
        item["beds_from"] = 0 if sizes.group(1).lower() == "studio" else int(sizes.group(1))
    if "price_to" not in item and (sizes or FROM_PRICE.search(text)):
        item["price_from"] = True  # the cheapest home there; bigger ones cost more
    if re.search(r"\|\s*Pets\b", text):  # Zillow's own tag
        item["likely"] = {"cats": ["yes", "Zillow says pets are allowed"]}
    return item


def place_listing(item, wanted, geocode, find_building=None):
    """Set the neighborhood, or location_unknown when the email doesn't say."""
    item["location_unknown"] = False
    if other_city(item["body"]):
        return item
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
    # "700 Presidio" is Presidio Avenue, beside Laurel Heights, not the Presidio.
    if item["neighborhood"] or nh.is_known_other(re.sub(r"\d+[A-Z]?\s+(presidio|richmond|marina)\b", " ", item["title"] + " " + item["body"], flags=re.I)):
        return item
    zips = set(re.findall(r"\bCA (94\d{3})\b", item["body"]))
    item["location_unknown"] = item["lat"] is None and not (zips and zips <= FAR_ZIPS)
    return item


def reread(old, wanted, geocode, find_building=None):
    """A saved listing read again from its email text, after a change to the parser."""
    new = place_listing(make_listing(old["body"], old["url"], old["source"], (old.get("images") or [None])[0]), wanted, geocode, find_building)
    for k in ("price_to", "price_from", "beds_from"):
        old.pop(k, None)
    old = {**old, **{k: new[k] for k in ("price_to", "price_from", "beds_from", "likely") if k in new}}
    return {**old, **{k: new[k] for k in ("id", "url", "title", "price", "beds", "baths", "address", "lat", "lon", "neighborhood", "location_unknown")}}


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
        # HotPads sizes its photos with styles and gives them width="1" height="1", like a tracking pixel.
        small = "/photo/stream/" not in (el.get("src") or "") and any(re.fullmatch(r"\d{1,2}(px)?", str(el.get(k) or "")) for k in ("width", "height"))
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


def _wider(block, text):
    """The card's text with the parts beside it, for cards that keep the name apart from the
    price. Stops before the next card. Failing that, the photo's description may say."""
    prices, inner = PRICE.findall(text), block
    for _ in range(4):
        block = block.parent
        if block is None or block.name in ("body", "[document]"):
            break
        more = block.get_text(" ", strip=True)
        if PRICE.findall(more) != prices or len(more) > 600:
            break
        inner = block
        if _place(more):
            return more
    for img in inner.find_all("img", alt=True):
        if re.match(r"\d{1,5}[A-Z]?(-\d+)? [A-Z0-9]", img["alt"]) and _place(f"{text} {img['alt']}, San Francisco View Listing"):
            return re.sub(r"\s*View Listing.*$", "", text, flags=re.I) + f" {img['alt']}, San Francisco View Listing"
    return text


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
        if is_banner(text):
            continue
        if not _place(text):
            text = _wider(block, text)
        if site == "HotPads" and (not text.startswith("$") or len(re.findall(r"\$[\d,]+\+?/mo\b", text)) != 1):
            continue  # the email's heading or footer, or several listings at once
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
