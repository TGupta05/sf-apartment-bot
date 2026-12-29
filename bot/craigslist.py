"""Collect SF apartment listings from Craigslist (no login, low volume)."""
import json
import re
import time

import requests
from bs4 import BeautifulSoup

from . import neighborhoods as nh
from .evaluate import features
from .managers import geocode

UA = "sf-apartment-finder/1.0 (personal, low-volume)"
SEARCH = "https://sfbay.craigslist.org/search/sfc/apa"
PAUSE = 1.5  # seconds between listing-page requests


class Blocked(Exception):
    pass


def _get(session, url, **kw):
    r = session.get(url, timeout=30, **kw)
    if r.status_code in (403, 429) or "hcaptcha" in r.text[:5000].lower() and "cl-static" not in r.text:
        raise Blocked(f"Craigslist returned {r.status_code} for {url}")
    r.raise_for_status()
    return r.text


def _price(text):
    m = re.search(r"\$\s?([\d,]+)", text or "")
    return int(m.group(1).replace(",", "")) if m else None


STREET_ADDRESS = re.compile(r"\b(\d{1,5} (?:\w+ ){1,3}(?:St|Street|Ave|Avenue|Blvd|Way|Ter|Terrace|Pl|Place|Ct|Court|Dr|Rd|Ln))\b[^\n]{0,25}\s+San Francisco", re.I)
BUDGET = 6 * 60  # seconds spent opening new ads per run; the rest wait for the next one
FAR_CAP = 40  # ads labeled as another area, opened per run
FULL = 250   # one results page stops at about 300 ads


def search(session, cfg):
    """Every matching ad: a price range with too many results is split in two."""
    s = cfg["search"]
    found, todo = {}, [(s.get("min_price", 0), s["max_price"])]
    while todo:
        lo, hi = todo.pop()
        page = search_range(session, s, lo, hi)
        if len(page) >= FULL and hi - lo > 50:
            mid = (lo + hi) // 2
            todo += [(lo, mid), (mid + 1, hi)]
        else:
            found.update((i["id"], i) for i in page)
        time.sleep(PAUSE)
    # Some posters leave the bedroom box at 0 on a "1BR" or "2 bedroom" ad.
    todo = [(s.get("min_price", 0), s["max_price"])]
    while todo:
        lo, hi = todo.pop()
        page = search_range(session, {**s, "min_bedrooms": 0, "max_bedrooms": 0}, lo, hi)
        if len(page) >= FULL and hi - lo > 50:
            mid = (lo + hi) // 2
            todo += [(lo, mid), (mid + 1, hi)]
        for i in page:
            if beds_in_title(i.get("title")) >= s["min_bedrooms"]:
                found.setdefault(i["id"], i)
    return list(found.values())


def beds_in_title(title):
    m = re.search(r"\b([1-6])\s*-?\s*(?:br|bd|bed(?:room)?s?)\b", title or "", re.I)
    return int(m.group(1)) if m else 0


def search_range(session, s, lo, hi):
    params = {
        "min_bedrooms": s["min_bedrooms"],
        "min_price": lo,
        "max_price": hi,
        "sort": "date",
    }
    if "max_bedrooms" in s:
        params["max_bedrooms"] = s["max_bedrooms"]
    if s["min_bathrooms"] >= 2:  # otherwise ads that don't state baths would be lost
        params["min_bathrooms"] = int(s["min_bathrooms"])
    html = _get(session, SEARCH, params=params)
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for li in soup.select("li.cl-static-search-result"):
        a = li.find("a")
        if not a or not a.get("href"):
            continue
        url = a["href"]
        m = re.search(r"/([A-Za-z0-9]{10,})(?:\.html)?$", url)
        loc = li.select_one(".location")
        out.append({
            "id": "cl:" + (m.group(1) if m else url),
            "source": "Craigslist",
            "url": url,
            "title": (li.get("title") or a.get_text(" ", strip=True)).strip(),
            "price": _price(li.select_one(".price").get_text() if li.select_one(".price") else ""),
            "area_text": loc.get_text(strip=True) if loc else "",
        })
    return out


def worth_opening(item, wanted):
    """Cheap pre-filter on search-result text, before fetching the page."""
    hit = nh.from_text(item["area_text"], wanted) or nh.from_text(item["title"], wanted)
    if hit:
        item["neighborhood"] = hit
        return True
    # Vague area text: open it and use the map pin.
    if any(a in item["area_text"].lower() for a in nh.ADJACENT):
        return True
    return not nh.is_known_other(item["area_text"])


def parse_page(html):
    """Everything the bot uses from an ad's own page."""
    soup = BeautifulSoup(html, "html.parser")

    body_el = soup.select_one("#postingbody")
    if body_el:
        for junk in body_el.select(".print-information, .print-qrcode-container"):
            junk.decompose()
    body = body_el.get_text("\n", strip=True) if body_el else ""
    body = re.sub(r"^QR Code Link to This Post\s*", "", body)

    attrs = []
    for g in soup.select(".attrgroup"):
        for el in g.select("span, div.attr"):
            t = el.get_text(" ", strip=True).lower()
            if t and t not in attrs:
                attrs.append(t)

    beds = baths = None
    housing = " ".join(attrs) + " " + (soup.select_one(".housing").get_text(" ") if soup.select_one(".housing") else "")
    m = re.search(r"(\d+)\s*br", housing, re.I)
    if m:
        beds = int(m.group(1))
    m = re.search(r"(\d+(?:\.\d)?)\s*ba", housing, re.I)
    if m:
        baths = float(m.group(1))

    lat = lon = None
    mp = soup.select_one("#map")
    if mp and mp.get("data-latitude"):
        try:
            lat, lon = float(mp["data-latitude"]), float(mp["data-longitude"])
        except ValueError:
            pass

    images = []
    m = re.search(r"var imgList = (\[.*?\]);", html, re.S)
    if m:
        try:
            images = [i["url"] for i in json.loads(m.group(1)) if i.get("url")]
        except (ValueError, KeyError):
            pass

    posted = None
    t = soup.select_one(".postinginfos time")
    if t:
        posted = t.get("datetime")

    addr = soup.select_one(".mapaddress")
    return {
        "body": body,
        "attrs": attrs,
        "beds": beds,
        "baths": baths,
        "lat": lat,
        "lon": lon,
        "address": addr.get_text(" ", strip=True) if addr else "",
        "images": images[:4],
        "image_count": len(images),
        "posted": posted,
        "price": _price(soup.select_one(".price").get_text() if soup.select_one(".price") else ""),
    }


def place_pin(session, item, wanted):
    """Craigslist's exact pins have 6 decimals; shorter ones are the middle of a zip
    code, so the street address or corner is looked up instead when there is one."""
    lat, lon = item.get("lat"), item.get("lon")
    item["approx"] = lat is None or (lat == round(lat, 4) and lon == round(lon, 4))
    if not item["approx"]:
        return
    # Some ads give the address only in the text ("Address: 150 Van Ness Ave San Francisco").
    text = STREET_ADDRESS.search(item["title"] + "\n" + (item.get("body") or ""))
    spot = None, None
    for address in (item.get("address"), text and text.group(1)):
        if address and spot[0] is None:
            spot = geocode(session, f"{address}, San Francisco, CA")
    if spot[0] is not None:
        item["lat"], item["lon"] = spot
        item["approx"] = False
    elif nh.is_known_other(item["title"]) and not nh.from_text(item["title"], wanted):
        item["lat"] = item["lon"] = None


def look_again(session, item, wanted):
    """Before an ad is turned down for its location: some pins are left over from another ad,
    and a pin in the middle of a zip code doesn't say where the place is."""
    area = item["area_text"].lower()
    nearby = any(a in area for a in nh.ADJACENT)
    if (nh.is_known_other(area) and not nearby) or re.search(r"\b(outer|central) (richmond|sunset)\b|parkside|ocean beach|\b(2[1-9]|3\d|4\d)(st|nd|rd|th) ave", item["title"], re.I):
        return
    street = re.match(r"\d{1,5}\s+\w+[^,]*?(?=\s+near\b|\s*[-,#]|$)", item.get("address") or "")
    if street and not item["approx"]:
        lat, lon = geocode(session, f"{street.group(0)}, San Francisco, CA")
        name = nh.from_coords(lat, lon, wanted)
        if name and nh.km_from(item["lat"], item["lon"], name) > 0.05:
            item["lat"], item["lon"], item["neighborhood"] = lat, lon, name
    elif item["approx"] and not (nh.is_known_other(item["title"]) and not nearby):
        lat, lon = item["lat"], item["lon"]
        # Shown as "location not stated" unless the zip code is nowhere near.
        item["location_unknown"] = lat is None or min(nh.km_from(lat, lon, n) for n in wanted if n in nh.BOXES) <= 0.7


def fetch_details(session, item, wanted):
    page = parse_page(_get(session, item["url"]))
    page["price"] = page["price"] or item.get("price")
    page["beds"] = page["beds"] or beds_in_title(item["title"]) or page["beds"]
    item.update(page)
    place_pin(session, item, wanted)
    if not item.get("neighborhood"):
        item["neighborhood"] = (
            nh.from_text(item["address"], wanted)
            or (nh.from_coords(item["lat"], item["lon"], wanted) if not (item["approx"] and nh.is_known_other(item["area_text"])) else None)
        )
    if not item["neighborhood"]:
        look_again(session, item, wanted)
    return item


def refresh(session, l, html, wanted):
    """Bring a listing found earlier up to date with its ad: owners change prices and details."""
    page = parse_page(html)
    page["beds"] = page["beds"] or beds_in_title(l.get("title")) or page["beds"]
    if not page["body"] or not page["price"]:
        return
    moved = "approx" not in l or page["address"] != l.get("address")
    if not moved:
        page.pop("lat"), page.pop("lon")
    l.update(page)
    if moved:
        place_pin(session, l, wanted)
    l.update(features(l))
    l["body"] = l["body"][:1500]
    l.pop("attrs")


def collect(cfg, already_seen, log=print):
    """New Craigslist listings in the wanted neighborhoods, with full details."""
    wanted = cfg["neighborhoods"]
    session = requests.Session()
    session.headers["User-Agent"] = UA
    results = search(session, cfg)
    log(f"craigslist: {len(results)} results in search")
    if not results:
        raise RuntimeError("the search came back empty; its layout may have changed")
    out, far, late, start = [], 0, 0, time.monotonic()
    results.sort(key=lambda i: not worth_opening(i, wanted))
    for item in results:
        if item["id"] in already_seen:
            continue
        if not worth_opening(item, wanted):
            # Labeled as somewhere else, but some posters pick the wrong area: check the
            # map pin too, a limited number per run. The rest wait for the next runs.
            far += 1
            if far > FAR_CAP:
                continue
        if time.monotonic() - start > BUDGET:
            late += 1
            continue
        time.sleep(PAUSE)
        try:
            fetch_details(session, item, wanted)
        except Blocked:
            raise
        except Exception as e:  # one bad page shouldn't stop the run
            log(f"craigslist: could not read {item['url']}: {e}")
            continue
        out.append(item)
    log(f"craigslist: {len(out)} new listings opened" + (f", {far - FAR_CAP} from other areas left for the next runs" if far > FAR_CAP else "")
        + (f", {late} more left for the next run" if late else ""))
    return out
