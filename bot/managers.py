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


def _get(session, url, **kw):
    r = session.get(url, timeout=30, **kw)
    r.raise_for_status()
    return r.text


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
    """(lat, lon) from the US Census geocoder (free, no key), or (None, None)."""
    try:
        street = re.sub(r"\s*(#|\bunit\b|\bapt\b)[^,]*", "", address, flags=re.I)
        r = session.get(GEOCODER, timeout=20, params={
            "address": street, "benchmark": "Public_AR_Current", "format": "json"})
        c = r.json()["result"]["addressMatches"][0]["coordinates"]
        return c["y"], c["x"]
    except Exception:
        return None, None


def locate(session, item, cfg, area_text=""):
    """Set the neighborhood from the site's own label, else the map position."""
    wanted = cfg["neighborhoods"]
    item["neighborhood"] = nh.from_text(area_text, wanted)
    if item["neighborhood"] or (area_text and nh.is_known_other(area_text)):
        return item["neighborhood"]
    if item["lat"] is None and item["address"]:
        item["lat"], item["lon"] = geocode(session, item["address"])
    item["neighborhood"] = nh.from_coords(item["lat"], item["lon"], wanted)
    return item["neighborhood"]


# ---------- AppFolio (many SF managers) ----------

def appfolio(session, cfg, seen, name, account):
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
        if uid in seen:
            continue
        beds, baths = _beds_baths(_text(c.select_one(".js-listing-blurb-bed-bath")))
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
        time.sleep(PAUSE)
        d = BeautifulSoup(_get(session, item["url"]), "html.parser")
        desc = _text(d.select_one(".listing-detail__description"))
        item["body"] = (desc or "") + "\n" + info
        item["facts"] = {"cats": _cat_policy(_text(d.select_one("main")) or info)}
        item["facts"] = {k: v for k, v in item["facts"].items() if v}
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
        if uid in seen or not _in_sf(c.get("data-location")):
            continue
        item = _item(name, uid, urljoin(base, c["href"]),
                     price=int(_num(c.get("data-rent")) or 0) or None,
                     beds=int(_num(c.get("data-bedrooms")) or 0), baths=_num(c.get("data-bathrooms")),
                     title=_text(c.select_one(".featured-listing__title")),
                     address=" ".join([_text(c.select_one(".featured-listing__title")) + ",",
                                       _text(c.select_one(".featured-listing__address"))]))
        if not _wanted(item, cfg) or not locate(session, item, cfg):
            continue
        time.sleep(PAUSE)
        d = BeautifulSoup(_get(session, item["url"]), "html.parser")
        item["body"] = _text(d.select_one("main") or d.body)
        item["facts"] = {k: v for k, v in {"cats": _cat_policy(item["body"])}.items() if v}
        out.append(item)
    return len(cards), out


# ---------- J.Wavro ----------

def jwavro(session, cfg, seen, name, _account=None):
    base = "https://www.jwavro.com"
    soup = BeautifulSoup(_get(session, f"{base}/rental_list.php", params={"hood": "San Francisco"}), "html.parser")
    cards = soup.select("a.rental-card-link")
    out = []
    for c in cards:
        uid = "jw:" + c["href"].strip("/").split("/")[1]
        if uid in seen:
            continue
        _, baths = _beds_baths(c.get_text(" ", strip=True))
        item = _item(name, uid, urljoin(base, c["href"]),
                     title=_text(c.select_one(".rental-card-description")),
                     price=int(_num(c.get("data-price")) or 0) or None,
                     beds=int(_num(c.get("data-bedrooms")) or 0), baths=baths,
                     images=[i["src"] for i in c.select("img")[:1] if i.get("src")])
        if not _wanted(item, cfg) or not locate(session, item, cfg, c.get("data-neighborhood", "")):
            continue
        time.sleep(PAUSE)
        page = _get(session, item["url"])
        d = BeautifulSoup(page, "html.parser")
        for junk in d(["script", "style", "nav", "footer"]):
            junk.decompose()
        text = d.get_text("\n", strip=True)
        i = text.find("About This Property")
        item["body"] = text[max(i, 0):].split("\nLocation\n")[0].replace("View Full Size\n", "")
        field = lambda k: (re.search(rf"\n{k}\n([^\n]+)", text) or [None, ""])[1]
        lau, pets = field("Laundry").lower(), field("Pets").lower()
        item["facts"] = {
            "laundry": "yes" if "unit" in lau else "no" if re.search(r"building|none|shared|coin", lau) else None,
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
                         "laundry": "yes" if "laundry-in-unit" in classes else "no" if "laundry-in-building" in classes else None}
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

RSN_DAYS = 75   # look at units whose page changed this recently
RSN_CAP = 50    # pages opened per run; a backlog carries over to the next run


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
        if ("No Longer Available" in text or not _in_sf(city) or not _wanted(item, cfg)
                or not locate(session, item, cfg, area)):
            seen[marker] = {"skip": "rented or doesn't fit"}
            continue
        i = text.find("\nAmenities\n")
        item["body"] = desc + (text[i:] if i >= 0 else "")
        item["facts"] = {k: v for k, v in {"cats": _cat_policy(text)}.items() if v}
        out.append(item)
    return len(units), out


KINDS = {"appfolio": appfolio, "buildium": buildium, "jwavro": jwavro,
         "rentalsinsf": rentalsinsf, "rentalsinc": rentalsinc, "rentsfnow": rentsfnow}


def collect(cfg, seen, log=print):
    """New listings from every configured manager. One broken site never stops the rest."""
    def one(m):
        session = requests.Session()
        session.headers["User-Agent"] = UA
        try:
            total, items = KINDS[m["type"]](session, cfg, seen, m["name"], m.get("account"))
        except Exception as e:
            return [f"WARNING: {m['name']} failed: {str(e)[:200]}"], []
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
