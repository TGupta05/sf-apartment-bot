"""Collect SF apartment listings from Craigslist (no login, low volume)."""
import json
import re
import time

import requests
from bs4 import BeautifulSoup

from . import neighborhoods as nh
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
    return list(found.values())


def search_range(session, s, lo, hi):
    params = {
        "min_bedrooms": s["min_bedrooms"],
        "min_price": lo,
        "max_price": hi,
        "sort": "date",
    }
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


def fetch_details(session, item, wanted):
    html = _get(session, item["url"])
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
    item.update({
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
        "price": _price(soup.select_one(".price").get_text() if soup.select_one(".price") else "") or item.get("price"),
    })
    if lat is not None and lat == round(lat, 3) and lon == round(lon, 3):
        # A rounded pin is only approximate: go by the street address when there is one.
        street = re.sub(r"\s+near\b.*", "", item["address"], flags=re.I)
        spot = geocode(session, f"{street}, San Francisco, CA") if re.match(r"\d+\s+\w", street) else (None, None)
        if spot[0] is not None:
            lat, lon = item["lat"], item["lon"] = spot
        elif nh.is_known_other(item["title"]) and not nh.from_text(item["title"], wanted):
            lat = lon = None
    if not item.get("neighborhood"):
        item["neighborhood"] = (
            nh.from_text(item["address"], wanted)
            or nh.from_coords(lat, lon, wanted)
        )
    return item


def collect(cfg, already_seen, log=print):
    """New Craigslist listings in the wanted neighborhoods, with full details."""
    wanted = cfg["neighborhoods"]
    session = requests.Session()
    session.headers["User-Agent"] = UA
    results = search(session, cfg)
    log(f"craigslist: {len(results)} results in search")
    if not results:
        raise RuntimeError("the search came back empty; its layout may have changed")
    out = []
    for item in results:
        if item["id"] in already_seen:
            continue
        if not worth_opening(item, wanted):
            already_seen[item["id"]] = {"skip": "outside neighborhoods"}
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
    log(f"craigslist: {len(out)} new listings opened")
    return out
