"""Collect listings from SF property managers' own websites.

Only sites whose robots.txt allows it, at low volume: each listing index is read
once per run, and a listing's own page is opened once, when it is first seen.
Which sites are read is set under `property_managers` in config.yaml.
"""
import html as htmllib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from . import neighborhoods as nh

UA = "sf-apartment-finder/1.0 (personal, low-volume)"
PAUSE = 1.0
GEOCODER = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
SF_ADDRESSES = "https://data.sf.gov/resource/3mea-di5p.json"
PLACES = "https://nominatim.openstreetmap.org/search"
STREET_KIND = r"\b(st|street|ave|avenue|blvd|boulevard|way|ter|terrace|pl|place|ct|court|dr|drive|rd|road|ln|lane|hwy|plz|plaza|aly|alley)\b\.?"


def _get(session, url, **kw):
    r = session.get(url, timeout=30, **kw)
    r.raise_for_status()
    return r.text


PRICES = {}  # listing id -> the rent on the manager's list right now, known listings included


def _num(text):
    m = re.search(r"\d[\d,]*(?:\.\d+)?", text or "")
    return float(m.group(0).replace(",", "")) if m else None


def _price(text):
    m = re.search(r"\$\s*(\d[\d,]*)", text or "")
    return int(m.group(1).replace(",", "")) if m else None


def _beds_baths(text):
    beds = re.search(r"(\d+)\s*(?:bd|beds?|bedrooms?|br)\b", text or "", re.I)
    baths = re.search(r"(\d+(?:\.\d+)?)\s*(?:ba|baths?|bathrooms?)\b", text or "", re.I)
    if not beds and re.search(r"studio", text or "", re.I):
        return 0, float(baths.group(1)) if baths else None
    return int(beds.group(1)) if beds else None, float(baths.group(1)) if baths else None


def _text(el):
    return el.get_text("\n", strip=True) if el else ""


def _in_sf(text):
    return re.search(r"san\s+franc?isc?i?s?co", text or "", re.I) is not None


def _cat_policy(text):
    """Cat policy from a 'Pet Policy' style line; None when not stated."""
    if re.search(r"cats? (are )?not (allowed|permitted)|no pets|pets:?\s*(not allowed|no\b)", text or "", re.I):
        return "no"
    if re.search(r"cats? (are )?(allowed|welcome|ok)|pets:?\s*(allowed|yes|ok|cats)", text or "", re.I):
        return "yes"
    return None


def _item(source, uid, url, **kw):
    base = {
        "id": uid, "source": source, "url": url, "title": "", "price": None, "beds": None,
        "baths": None, "address": "", "lat": None, "lon": None, "neighborhood": None,
        "body": "", "attrs": [], "images": [], "image_count": None, "posted": None,
        "facts": {}, "trusted": True,  # the manager's own website, not an anonymous ad
    }
    base.update(kw)
    base["facts"] = {k: v for k, v in base["facts"].items() if v}
    return base


def _whole(text):
    """A bedroom count, or None when the site leaves it out (0 is a studio)."""
    n = _num(text)
    return None if n is None else int(n)


def _wanted(item, cfg):
    """Cheap check before opening a listing's own page."""
    s = cfg["search"]
    if item["price"] and item["price"] > s["max_price"]:
        return False
    if item["price"] and item["price"] < s.get("min_price", 0):
        return False
    if item["beds"] is not None and item["beds"] < s["min_bedrooms"]:
        return False
    if item["baths"] is not None and item["baths"] < s["min_bathrooms"]:
        return False
    return True


def geocode(session, address):
    """(lat, lon) of a street address or a corner ("Haight near Cole"), or (None, None).
    Asks the US Census, then San Francisco's own address list. Free, no keys."""
    street = re.sub(r"\s*(#|\bunit\b|\bapt\b)[^,]*", "", address, flags=re.I)
    street = re.sub(r"\s+-\s*(?=,|$)", "", street)  # "1201 Sutter - #603"
    place, comma, rest = street.partition(",")
    place = re.sub(r"^(\d+)\s*-\s*\d+\b", r"\1", place.strip())  # "9-11 Castro St"
    parts = re.split(r"\s+(?:near|at|and)\s+|\s*[&@]\s*", place, maxsplit=1, flags=re.I)
    numbered = re.match(r"\d+[A-Za-z]?\s+\w", parts[0])
    if len(parts) == 2:
        place = parts[0] if numbered else " & ".join(p if re.search(STREET_KIND, p, re.I) else p + " St" for p in parts)
    try:
        r = session.get(GEOCODER, timeout=20, params={
            "address": place + comma + rest, "benchmark": "Public_AR_Current", "format": "json"})
        c = r.json()["result"]["addressMatches"][0]["coordinates"]
        return c["y"], c["x"]
    except Exception:
        pass
    m = re.match(r"(\d+)[A-Za-z]?\s+(.+)", place)
    if not m or "san francisco" not in address.lower():
        return None, None
    name = re.sub(r"\s+" + STREET_KIND + r".*", "", m.group(2), flags=re.I).upper()
    try:
        rows = session.get(SF_ADDRESSES, timeout=20, params={"address_number": m.group(1), "street_name": name, "$limit": 50}).json()
        if len({r.get("street_type") for r in rows}) == 1:  # "100 Clement" St or Ave would be a guess
            return round(float(rows[0]["latitude"]), 6), round(float(rows[0]["longitude"]), 6)
    except Exception:
        pass
    return None, None


def find_building(session, name):
    """(lat, lon) of a named apartment building ("Potrero 1010"), or (None, None)."""
    if name.lower().strip() in nh.BUILDINGS:
        return geocode(session, nh.BUILDINGS[name.lower().strip()] + ", San Francisco, CA")
    try:
        time.sleep(1)  # OpenStreetMap asks for one lookup a second at most
        for r in session.get(PLACES, timeout=20, headers={"User-Agent": UA}, params={
                "q": f"{name}, San Francisco", "format": "json", "limit": 3, "viewbox": "-122.52,37.84,-122.35,37.70", "bounded": 1}).json():
            if r.get("type") in ("residential", "apartments"):
                return round(float(r["lat"]), 6), round(float(r["lon"]), 6)
    except Exception:
        pass
    return None, None


def locate(session, item, cfg, area_text=""):
    """Set the neighborhood from the site's own label, else the map position."""
    wanted = cfg["neighborhoods"]
    item["neighborhood"] = nh.from_text(area_text, wanted)
    if item["neighborhood"]:
        return item["neighborhood"]
    if item["lat"] is None and item["address"] and not (area_text and nh.is_known_other(area_text)):
        item["lat"], item["lon"] = geocode(session, item["address"])
    item["neighborhood"] = nh.from_coords(item["lat"], item["lon"], wanted)
    # An address the map doesn't know is shown as "location not stated" rather than dropped.
    item["location_unknown"] = item["lat"] is None and bool(item["address"]) and not nh.is_known_other(area_text)
    return item["neighborhood"] or item["location_unknown"]


# ---------- AppFolio (many SF managers) ----------

NOT_A_HOME = re.compile(r"\b(commercial|retail|offices?|storefront|store front|shop space|warehouse|garage (for|space)|parking (space|spot) (for|only)|single rooms?|private room|application|restaurant)\b", re.I)


def appfolio(session, cfg, seen, name, account):
    """Reads only the /listings page: robots.txt puts the listings' own pages off limits."""
    base = f"https://{account}.appfolio.com"
    page = _get(session, f"{base}/listings")
    soup = BeautifulSoup(page, "html.parser")
    cards = soup.select(".js-listing-item")
    coords = {}
    m = re.search(r"markers:\s*(?=\[)", page)
    if m:
        try:
            for k in json.JSONDecoder().raw_decode(page[m.end():])[0]:
                coords[k.get("detail_page_url")] = (k.get("latitude"), k.get("longitude"))
        except ValueError:
            pass
    out = []
    for c in cards:
        a = c.select_one('a[href*="/listings/detail/"]')
        addr = _text(c.select_one(".js-listing-address"))
        if not a or not _in_sf(addr):
            continue
        uid = f"af:{account}:{a['href'].rsplit('/', 1)[-1]}"
        PRICES[uid] = _price(_text(c.select_one(".js-listing-blurb-rent")))
        if uid in seen:
            continue
        beds, baths = _beds_baths(_text(c.select_one(".js-listing-blurb-bed-bath")))
        rent = PRICES[uid] or 0
        if beds is None and (NOT_A_HOME.search(_text(c)) or not cfg["search"]["min_price"] <= rent <= cfg["search"]["max_price"]):
            seen[uid] = {"skip": "not a home"}  # shops and offices state no bedrooms
            continue
        lat, lon = coords.get(a["href"], (None, None))
        img = c.select_one(".js-listing-image")
        info = "\n".join(p.get_text(" ", strip=True) for p in c.select("p"))
        item = _item(name, uid, urljoin(base, a["href"]),
                     title=_text(c.select_one(".js-listing-title")) or addr,
                     price=_price(_text(c.select_one(".js-listing-blurb-rent"))),
                     beds=beds, baths=baths, address=addr, lat=lat, lon=lon,
                     images=[img["data-original"]] if img is not None and img.get("data-original") else [])
        if not _wanted(item, cfg) or not locate(session, item, cfg):
            continue
        item["body"] = info
        item["facts"] = {k: v for k, v in {"cats": _cat_policy(info)}.items() if v}
        out.append(item)
    return len(cards), out


# ---------- Buildium ----------

def buildium(session, cfg, seen, name, account):
    base = f"https://{account}.managebuilding.com"
    soup = BeautifulSoup(_get(session, f"{base}/Resident/public/rentals"), "html.parser")
    cards = soup.select("a.featured-listing")
    out = []
    for c in cards:
        uid = f"bd:{account}:{c['href'].rsplit('/', 1)[-1]}"
        PRICES[uid] = int(_num(c.get("data-rent")) or 0) or None
        if uid in seen or not _in_sf(c.get("data-location")):
            continue
        item = _item(name, uid, urljoin(base, c["href"]),
                     price=int(_num(c.get("data-rent")) or 0) or None,
                     beds=_whole(c.get("data-bedrooms")), baths=_num(c.get("data-bathrooms")),
                     title=_text(c.select_one(".featured-listing__title")),
                     address=" ".join([_text(c.select_one(".featured-listing__title")) + ",",
                                       _text(c.select_one(".featured-listing__address"))]))
        if not _wanted(item, cfg) or not locate(session, item, cfg):
            continue
        time.sleep(PAUSE)
        d = BeautifulSoup(_get(session, item["url"]), "html.parser")
        item["images"] = [urljoin(base, i["src"]) for i in d.select("img.unit-detail__gallery-thumbnail--large[src]")[:1]]
        item["body"] = _text(d.select_one("main") or d.body)
        item["facts"] = {k: v for k, v in {"cats": _cat_policy(item["body"])}.items() if v}
        out.append(item)
    return len(cards), out


# ---------- J.Wavro ----------

def embedded_map(page):
    """(lat, lon) from a Google map shown on the page, or (None, None)."""
    geo = re.search(r"maps/embed[^\"']*?q=(37\.\d+),(-122\.\d+)", page)
    return (round(float(geo.group(1)), 6), round(float(geo.group(2)), 6)) if geo else (None, None)


def jwavro(session, cfg, seen, name, _account=None):
    base = "https://www.jwavro.com"
    soup = BeautifulSoup(_get(session, f"{base}/rental_list.php", params={"hood": "San Francisco"}), "html.parser")
    cards = soup.select("a.rental-card-link")
    out = []
    for c in cards:
        uid = "jw:" + c["href"].strip("/").split("/")[1]
        PRICES[uid] = int(_num(c.get("data-price")) or 0) or None
        if uid in seen:
            continue
        _, baths = _beds_baths(c.get_text(" ", strip=True))
        item = _item(name, uid, urljoin(base, c["href"]),
                     title=_text(c.select_one(".rental-card-description")),
                     price=int(_num(c.get("data-price")) or 0) or None,
                     beds=_whole(c.get("data-bedrooms")), baths=baths,
                     images=[i["src"] for i in c.select("img")[:1] if i.get("src")])
        area = c.get("data-neighborhood", "")
        if not _wanted(item, cfg) or not (locate(session, item, cfg, area) or any(a in area.lower() for a in nh.ADJACENT)):
            continue
        time.sleep(PAUSE)
        page = _get(session, item["url"])
        item["lat"], item["lon"] = embedded_map(page)
        if not item["neighborhood"] and not locate(session, item, cfg, area):
            seen[uid] = {"skip": "outside neighborhoods"}
            continue
        d = BeautifulSoup(page, "html.parser")
        for junk in d(["script", "style", "nav", "footer"]):
            junk.decompose()
        text = d.get_text("\n", strip=True)
        i = text.find("About This Property")
        item["body"] = text[max(i, 0):].split("\nLocation\n")[0].replace("View Full Size\n", "")
        field = lambda k: (re.search(rf"\n{k}\n([^\n]+)", text) or [None, ""])[1]
        lau, pets = field("Laundry").lower(), field("Pets").lower()
        item["facts"] = {
            "laundry": "yes" if "unit" in lau else "onsite" if re.search(r"building|shared|coin|site", lau) else "no" if "none" in lau else None,
            "cats": "no" if re.search(r"not allowed|^no\b|^none", pets) else "yes" if re.search(r"cat|allowed|ok|yes", pets) else None,
        }
        item["facts"] = {k: v for k, v in item["facts"].items() if v}
        out.append(item)
    return len(cards), out


# ---------- Rentals in SF ----------

WORDS = {"studio": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def rentalsinsf(session, cfg, seen, name, _account=None):
    soup = BeautifulSoup(_get(session, "https://www.rentalsinsf.com/listings/"), "html.parser")
    cards = soup.select(".epl-listing-post")
    out = []
    for c in cards:
        a = c.select_one("h3 a")
        if not a:
            continue
        uid = "ris:" + (c.get("id") or a["href"])
        classes = " ".join(c.get("class", []))
        b = re.search(r"rental-type-(\w+)", classes)
        item = _item(name, uid, a["href"], title=_text(a), address=f"{_text(a)}, San Francisco, CA",
                     price=_price(_text(c.select_one(".page-price"))),
                     beds=WORDS.get(b.group(1)) if b else None,
                     images=[i["data-src"] for i in c.select("img[data-src]")[:1]])
        PRICES[uid] = item["price"]
        if uid in seen or not _wanted(item, cfg):
            continue
        time.sleep(PAUSE)
        page = _get(session, item["url"])
        geo = re.search(r"LatLng\((37\.\d+),\s*(-122\.\d+)\)", page)
        if geo:
            item["lat"], item["lon"] = float(geo.group(1)), float(geo.group(2))
        if not locate(session, item, cfg, _text(c.select_one(".neighborhood"))):
            seen[uid] = {"skip": "outside neighborhoods"}
            continue
        d = BeautifulSoup(page, "html.parser")
        for junk in d(["script", "style", "nav", "footer", "header"]):
            junk.decompose()
        text = d.get_text("\n", strip=True)
        item["body"] = text[max(text.find("Property Highlights"), 0):].split("\nLocation:\n")[0]
        m = re.search(r"(one|two|three|four)\w* bath", item["body"], re.I)
        item["baths"] = float(WORDS[m.group(1).lower()]) if m else _beds_baths(item["body"])[1]
        item["facts"] = {"cats": _cat_policy(item["body"]),
                         "laundry": "yes" if "laundry-in-unit" in classes else "onsite" if "laundry-in-building" in classes else None}
        item["facts"] = {k: v for k, v in item["facts"].items() if v}
        out.append(item)
    return len(cards), out


# ---------- Rentals Inc. ----------

def rentalsinc(session, cfg, seen, name, _account=None):
    base = "https://www.rentalsinc.com"
    soup = BeautifulSoup(_get(session, f"{base}/listings"), "html.parser")
    links = {a["href"] for a in soup.select('a[href^="/listings/"]')}
    out = []
    for href in sorted(h for h in links if "san-francisco" in h):
        uid = "ri:" + href.rsplit("-", 1)[-1]
        if uid in seen:
            continue
        time.sleep(PAUSE)
        page = _get(session, base + href)
        d = BeautifulSoup(page, "html.parser")
        title = (d.title.get_text() if d.title else "").split("|")[0].strip()
        price = re.search(r'"price":"?(\d+)', page)
        geo = re.search(r'"latitude":(37\.\d+),"longitude":(-122\.\d+)', page)
        img = d.select_one('meta[property="og:image"]')
        for junk in d(["script", "style", "nav", "footer", "header"]):
            junk.decompose()
        text = d.get_text("\n", strip=True).split("More Options")[0]
        beds, baths = _beds_baths(text.replace("\n", " "))
        item = _item(name, uid, base + href, title=title, address=f"{title}, San Francisco, CA",
                     price=int(price.group(1)) if price else None, beds=beds, baths=baths,
                     lat=float(geo.group(1)) if geo else None, lon=float(geo.group(2)) if geo else None,
                     images=[img["content"]] if img else [],
                     body=text[max(text.find("About This"), 0):], facts={"cats": _cat_policy(text)})
        if not _wanted(item, cfg) or not locate(session, item, cfg):
            seen[uid] = {"skip": "doesn't fit"}
            continue
        out.append(item)
    return len(links), out


# ---------- RentSFNow ----------

RSN_DAYS = 365  # look at units whose page changed this recently
RSN_CAP = 80    # pages opened per run; a backlog carries over to the next run


def rentsfnow(session, cfg, seen, name, _account=None):
    """The search box doesn't serve bots, but the sitemap lists every unit with
    the date its page changed, and rented units say "No Longer Available"."""
    base = "https://www.rentsfnow.com"
    index = _get(session, f"{base}/sitemap.xml")
    units = []
    for sm in re.findall(r"<loc>([^<]*/property-sitemap\d*\.xml)</loc>", index):
        units += re.findall(r"<loc>([^<]*/apartments/rental/[^<]+)</loc>\s*<lastmod>([^<]+)</lastmod>", _get(session, sm))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=RSN_DAYS)).isoformat()
    units = sorted((u for u in units if u[1] >= cutoff), key=lambda u: u[1], reverse=True)
    out, opened = [], 0
    for url, changed in units:
        uid = "rsn:" + url.rstrip("/").rsplit("/", 1)[-1]
        marker = f"{uid}@{changed}"  # reopened if the page changes (e.g. back on the market)
        if uid in seen or marker in seen:
            continue
        if opened >= RSN_CAP:
            break
        opened += 1
        time.sleep(0.5)
        d = BeautifulSoup(_get(session, url), "html.parser")
        img = d.select_one('meta[property="og:image"]')
        desc = _text(d.select_one(".apt-description"))
        for junk in d(["script", "style", "nav", "footer", "header"]):
            junk.decompose()
        text = d.get_text("\n", strip=True).split("Get the Best and Latest")[0]
        crumbs = [x.strip() for x in text.split("\n//\n")]
        city = crumbs[0].split("\n")[-1]
        area = crumbs[1] if len(crumbs) > 2 else ""
        title = text.split("\n")[0].split(" \u2013 ")[0]
        head = re.sub(r"\s+", " ", text[:600])
        beds, baths = _beds_baths(head)
        item = _item(name, uid, url, title=title, price=_price(text), beds=beds, baths=baths,
                     address=f"{title}, San Francisco, CA", images=[img["content"]] if img else [])
        if "No Longer Available" in text:
            seen[marker] = {"skip": "rented"}  # kept when the settings change
            continue
        if not _in_sf(city) or not _wanted(item, cfg) or not locate(session, item, cfg, area):
            seen[marker] = {"skip": "doesn't fit"}
            continue
        i = text.find("\nAmenities\n")
        item["body"] = desc + (text[i:] if i >= 0 else "")
        item["facts"] = {k: v for k, v in {"cats": _cat_policy(text)}.items() if v}
        out.append(item)
    return len(units), out


# ---------- Brown & Patki ----------

BP_CARD = re.compile(r"RENT\s+(\d[^$]*?)\s+Rent \(\$/mo\.\):\s*([\d,]+)\s+Bed\s+(\d+)\s+Bath\s+([\d.]+)")


def brownpatki(session, cfg, seen, name, _account=None):
    base = "https://www.brownpatki.com"
    soup = BeautifulSoup(_get(session, f"{base}/available-rentals"), "html.parser")
    slug = lambda s: re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    links = {a["href"].rstrip("/").rsplit("/", 1)[-1]: a["href"] for a in soup.select('a[href*="/properties/"]')}
    for junk in soup(["script", "style"]):
        junk.decompose()
    cards = BP_CARD.findall(re.sub(r"\s+", " ", soup.get_text(" ")))
    out = []
    for place, rent, beds, baths in cards:
        key = next((k for k in links if slug(place).startswith(k)), None)
        PRICES[f"bp:{key}"] = int(rent.replace(",", ""))
        if not key or not _in_sf(place) or f"bp:{key}" in seen:
            continue
        item = _item(name, f"bp:{key}", links[key], title=re.sub(r",? San Francisco.*", "", place), address=place,
                     price=int(rent.replace(",", "")), beds=int(beds), baths=float(baths))
        if not _wanted(item, cfg) or not locate(session, item, cfg):
            continue
        time.sleep(PAUSE)
        d = BeautifulSoup(_get(session, item["url"]), "html.parser")
        img = d.select_one('meta[property="og:image"]')
        item["images"] = [img["content"]] if img else []
        for junk in d(["script", "style", "nav", "footer", "header"]):
            junk.decompose()
        text = d.get_text("\n", strip=True)
        item["body"] = text[max(text.find("Property Description"), 0):]
        item["facts"] = {k: v for k, v in {"cats": _cat_policy(text)}.items() if v}
        out.append(item)
    return len(cards), out


# ---------- MLSListings (rentals listed by brokers) ----------

def mlslistings(session, cfg, seen, name, _account=None):
    """Only facts and a link
    are kept, not the brokers' photos or descriptions, as the dashboard is public."""
    base = "https://www.mlslistings.com"
    url, total, out = f"{base}/search/result/city/San%20Francisco/rent", 0, []
    for page in range(2, 10):
        soup = BeautifulSoup(_get(session, url), "html.parser")
        for c in soup.select(".listing-card"):
            a = c.select_one(".listing-address a[href]")
            if not a:
                continue
            total += 1
            uid = "mls:" + (c.get("data-target") or a["href"])
            if uid in seen:
                continue
            text = _text(c)
            if "for Rent" not in text or "Active" not in _text(c.select_one(".status-marker")):
                seen[uid] = {"skip": "not a home, or already taken"}
                continue
            def fact(label):
                m = re.search(r"([\d,.]+(?:/\d)?)\s+" + label + r"\b", text)
                return m.group(1).replace(",", "") if m else None
            full, _, half = (fact("Ba") or "").partition("/")
            size = int(float(fact("Sq Ft") or 0))
            beds = int(fact("Bd")) if fact("Bd") else None
            address = re.sub(r"\s+", " ", _text(a))
            item = _item(name, uid, base + a["href"], title=address.split(", San Francisco")[0], address=address,
                         price=_price(_text(c.select_one(".listing-price"))), beds=beds,
                         baths=float(full) + 0.5 * int(half or 0) if full else None,
                         # Some brokers enter the whole building's size.
                         attrs=[f"{size} sqft"] if 300 <= size <= 1200 + 600 * (beds or 1) else [], facts_only=True)
            if not _wanted(item, cfg):
                seen[uid] = {"skip": "doesn't fit"}
                continue
            time.sleep(PAUSE)
            md = _get(session, item["url"] + "?view=md")
            geo = re.search(r"^lat: (37\.\d+)\s+lng: (-122\.\d+)", md, re.M)
            if geo:
                item["lat"], item["lon"] = float(geo.group(1)), float(geo.group(2))
            if not locate(session, item, cfg):
                seen[uid] = {"skip": "outside neighborhoods"}
                continue
            d = BeautifulSoup(md.split("</head>")[-1], "html.parser")
            for junk in d(["pre", "script", "style"]):
                junk.decompose()
            item["body"] = d.get_text("\n", strip=True)
            cats = _cat_policy(item["body"])
            if cats:
                item["facts"]["cats"] = cats
            out.append(item)
        more = soup.select_one(f'a[href*="/{page}?view=list"]')
        if not more:
            break
        url = urljoin(base, more["href"])
        time.sleep(PAUSE)
    return total, out


# ---------- Big apartment buildings (one entry per bedroom count) ----------

def _floors(name, prefix, url, building, address, units, cfg, **kw):
    """One item per bedroom count, at its cheapest home in the price range. units: (beds, baths, rent, sqft)."""
    low, high, out = cfg["search"].get("min_price", 0), cfg["search"]["max_price"], []
    for beds in sorted({u[0] for u in units}):
        homes = sorted((u for u in units if u[0] == beds and u[2]), key=lambda u: u[2])
        if not homes:
            continue
        fits = [u for u in homes if low <= u[2] <= high]
        _, baths, rent, sqft = (fits or homes)[0]
        uid = f"{prefix}:{beds}br"
        PRICES[uid] = rent
        size = "Studio" if not beds else f"{beds} bedroom"
        out.append(_item(name, uid, url, title=f"{building} ({size})", price=rent, beds=beds, baths=baths, address=address,
                         attrs=[f"{int(sqft)} sqft"] if sqft else [], **({"price_from": True} if len(fits) > 1 else {}), **kw))
    return out


GS_CITY = "https://www.greystar.com/homes-to-rent/us/ca/san-francisco"


def greystar_units(page):
    """(beds, baths, rent, sqft) of each open home, from the data inside a building's page."""
    text = page.replace('\\"', '"')
    m = re.search(r'"floorplans":(?=\[)', text)
    n = re.search(r'"propertyUnits":(?=\[)', text)
    if not m or not n:
        return []
    read = json.JSONDecoder().raw_decode
    plans = {str(f["id"]): f for f in read(text[m.end():])[0]}
    out = []
    for u in read(text[n.end():])[0]:
        f = plans.get(str(u.get("floorPlanId")))
        if f and f.get("bedroomCount") is not None and u.get("minPrice"):
            out.append((int(f["bedroomCount"]), f.get("bathroomCount"), int(u["minPrice"]), u.get("area")))
    return out


def greystar(session, cfg, seen, name, _account=None):
    soup = BeautifulSoup(_get(session, GS_CITY), "html.parser")
    places = {}
    for a in soup.select('a[href*="/p_"]'):
        m = re.search(r"\d+[^|]*?,\s*San Francisco,\s*CA\s*\d{5}", a.get_text(" | ", strip=True), re.I)
        if m:
            places.setdefault(a["href"], m.group(0))
    out = []
    for href, address in places.items():
        spot = _item(name, "", "", address=address)
        if not locate(session, spot, cfg):
            continue
        time.sleep(PAUSE)
        try:
            page = _get(session, "https://www.greystar.com" + href)
        except requests.RequestException:
            continue  # one building's page being down doesn't lose the others
        d = BeautifulSoup(page, "html.parser")
        photo = d.select_one('meta[property="og:image"]')
        building = _text(d.select_one("h1")) or href.split("/")[1]
        for junk in d(["script", "style"]):
            junk.decompose()
        body = d.get_text("\n", strip=True).split("\nPolicies\n")[0].split("\nBuilding overview\n")[-1]
        for item in _floors(name, "gs:" + href.rsplit("/", 1)[-1], "https://www.greystar.com" + href, building, address,
                            greystar_units(page), cfg, lat=spot["lat"], lon=spot["lon"], neighborhood=spot["neighborhood"],
                            body=body, images=[photo["content"]] if photo else []):
            if item["id"] not in seen and _wanted(item, cfg):
                out.append(item)
    return len(places), out


def venn(session, cfg, seen, name, _account=None):
    """Venn on Market. Its pages promise a washer and dryer in every home, garage parking and pets."""
    url = "https://vennonmarket.com/floorplans/"
    page, units = _get(session, url), []
    for m in re.finditer(r'"card_html":("(?:[^"\\]|\\.)*")', page):
        text = BeautifulSoup(json.loads(m.group(1)), "html.parser").get_text(" ", strip=True)
        beds, baths = _beds_baths(text)
        sqft = re.search(r"([\d,]+) sq", text)
        if beds is not None and _price(text):
            units.append((beds, baths, _price(text), _num(sqft.group(1)) if sqft else None))
    items = _floors(name, "venn", url, "Venn on Market", "1844 Market St, San Francisco, CA 94102", units, cfg,
                    body="Pets welcome. In-home washer and dryer. Garage parking.",
                    facts={"laundry": "yes", "cats": "yes", "parking": "yes"})
    return len(units), [i for i in items if i["id"] not in seen and _wanted(i, cfg) and locate(session, i, cfg)]


def udr(session, cfg, seen, name, account):
    """2000 Post, from the search-engine data on its price page."""
    url = f"https://www.udr.com/san-francisco-bay-area-apartments/san-francisco/{account}/apartments-pricing/"
    units = []
    for s in BeautifulSoup(_get(session, url), "html.parser").find_all("script", type="application/ld+json"):
        for m in re.finditer(r'"price":\s*"?(\d+).{0,200}?"value":\s*"?(\d+).{0,80}?"numberOfBathroomsTotal":\s*"?([\d.]+)"?,\s*"numberOfBedrooms":\s*"?(\d+)', s.string or "", re.S):
            units.append((int(m.group(4)), float(m.group(3)), int(m.group(1)), int(m.group(2))))
    items = _floors(name, f"udr:{account}", url, name, "2000 Post St, San Francisco, CA 94115", units, cfg)
    return len(units), [i for i in items if i["id"] not in seen and _wanted(i, cfg) and locate(session, i, cfg)]


KINDS = {"greystar": greystar, "venn": venn, "udr": udr, "mlslistings": mlslistings, "brownpatki": brownpatki, "appfolio": appfolio, "buildium": buildium, "jwavro": jwavro,
         "rentalsinsf": rentalsinsf, "rentalsinc": rentalsinc, "rentsfnow": rentsfnow}


READ_OK = set()  # managers whose site was read without trouble this run


def collect(cfg, seen, log=print):
    """New listings from every configured manager. One broken site never stops the rest."""
    def one(m):
        session = requests.Session()
        session.headers["User-Agent"] = UA
        try:
            total, items = KINDS[m["type"]](session, cfg, seen, m["name"], m.get("account"))
        except Exception as e:
            return [f"WARNING: {m['name']} failed: {str(e)[:200]}"], []
        if total or m.get("may_be_empty"):
            READ_OK.add(m["name"])
        notes = [f"{m['name']}: {total} listed, {len(items)} new in your area"]
        if not total and not m.get("may_be_empty"):
            notes.append(f"WARNING: {m['name']}: no listings found; the site's layout may have changed")
        return notes, items

    out = []
    # Different companies in parallel; each site still gets one request at a time.
    with ThreadPoolExecutor(max_workers=6) as pool:
        for notes, items in pool.map(one, cfg.get("property_managers") or []):
            for n in notes:
                log(n)
            out += items
    for i in out:
        i["title"] = htmllib.unescape(i["title"])
    return out
