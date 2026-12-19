"""Find listings on the dashboard that are no longer up.

Each listing's own page is opened once per run. A listing is only called gone
when the site says so; errors, timeouts and blocks leave it on the dashboard.
Listings from alert emails can't be opened by a bot, so those age out instead.
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

UA = "sf-apartment-finder/1.0 (personal, low-volume)"
PAUSE = 1.0
EMAIL_DAYS = 14     # alert emails: dropped this long after they were found
UNLISTED_HOURS = 24  # managers: dropped after missing from their site this long

GONE = re.compile(
    r"this posting has been (deleted by its author|flagged for removal)|this posting has expired"
    r"|listing you are trying to access was not found", re.I)


def page_gone(status, source, html):
    """True when a listing's page says it was taken down."""
    if status in (404, 410):
        return True
    if status != 200:
        return False
    soup = BeautifulSoup(html, "html.parser")
    for junk in soup(["script", "style"]):
        junk.decompose()
    body = soup.select_one("#postingbody")
    if body:
        body.decompose()  # only the site's own notices count, not the ad's words
    text = re.sub(r"\s+", " ", soup.get_text(" "))
    return bool(GONE.search(text)) or (source == "RentSFNow" and "No Longer Available" in text)


def _check_site(items):
    gone = {}
    session = requests.Session()
    session.headers["User-Agent"] = UA
    for l in items:
        try:
            r = session.get(l["url"], timeout=20)
            if r.status_code in (403, 429):
                break  # asked to slow down: leave this site until the next run
            if page_gone(r.status_code, l["source"], r.text):
                gone[l["id"]] = "taken down"
        except requests.RequestException:
            pass
        time.sleep(PAUSE)
    return gone


def find_gone(listings, now):
    """{listing id: reason} for everything that should leave the dashboard."""
    gone, sites = {}, {}
    for l in listings:
        if l.get("from_email"):
            if now - datetime.fromisoformat(l["first_seen"]) > timedelta(days=EMAIL_DAYS):
                gone[l["id"]] = f"alert email is over {EMAIL_DAYS} days old"
            continue
        # RentSFNow is left out: its units can be up without appearing in recent changes.
        last = datetime.fromisoformat(l.get("last_seen") or l["first_seen"])
        if l["source"] not in ("Craigslist", "RentSFNow") and now - last > timedelta(hours=UNLISTED_HOURS):
            gone[l["id"]] = "no longer on the manager's site"
            continue
        sites.setdefault(urlsplit(l["url"]).netloc, []).append(l)
    # Different sites in parallel; each one still gets a single request at a time.
    with ThreadPoolExecutor(max_workers=6) as pool:
        for found in pool.map(_check_site, sites.values()):
            gone.update(found)
    return gone
