"""Find listings on the dashboard that are no longer up.

Each listing's own page is opened once per run; errors, timeouts and blocks leave
it on the dashboard. Craigslist also pulls some ads (flagged ones, for example)
from its search while their pages still open, so an ad that stays missing from
working searches is dropped too.
Listings from alert emails can't be opened by a bot, so those age out instead.
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from .evaluate import square_feet

UA = "sf-apartment-finder/1.0 (personal, low-volume)"
PAUSE = 1.0
EMAIL_DAYS = 4      # alert emails: dropped this long after last being read; each is
                    # read for 3 days, so about a week after it was sent
CL_MISSING_HOURS = 2  # Craigslist and AppFolio: dropped after missing from search this long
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
    if source == "MLSListings":  # title: "... 2 Beds | 2 Baths (Pending) - SF426179071"
        state = re.search(r"Baths \((\w+)\)", soup.title.get_text() if soup.title else "")
        return bool(state) and state.group(1) != "Active"
    for junk in soup(["script", "style"]):
        junk.decompose()
    body = soup.select_one("#postingbody")
    if body:
        body.decompose()  # only the site's own notices count, not the ad's words
    text = re.sub(r"\s+", " ", soup.get_text(" "))
    return bool(GONE.search(text)) or (source == "RentSFNow" and "No Longer Available" in text)


def page_size(html):
    """Square feet from a listing's page, for ads saved without it."""
    soup = BeautifulSoup(html, "html.parser")
    for junk in soup(["script", "style", "nav", "footer"]):
        junk.decompose()
    parts = soup.select(".attrgroup, #titletextonly, #postingbody") or [soup]
    return square_feet(" | ".join(p.get_text(" ") for p in parts))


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
            elif l.get("sqft") is None and r.status_code == 200:
                l["sqft"] = page_size(r.text)
        except requests.RequestException:
            pass
        time.sleep(PAUSE)
    return gone


def find_gone(listings, now, craigslist_ok=None, managers_ok=None):
    """{listing id: reason} for everything that should leave the dashboard.
    craigslist_ok is when the Craigslist search last worked; managers_ok, the same
    for each manager's site by name."""
    gone, sites = {}, {}
    for l in listings:
        last = datetime.fromisoformat(l.get("last_seen") or l["first_seen"])
        if l.get("from_email"):
            if now - last > timedelta(days=EMAIL_DAYS):
                gone[l["id"]] = f"not in an alert email for {EMAIL_DAYS} days"
            continue
        if l["source"] == "Craigslist" and craigslist_ok and datetime.fromisoformat(craigslist_ok) - last >= timedelta(hours=CL_MISSING_HOURS):
            gone[l["id"]] = "no longer in Craigslist's search"
            continue
        # Left out: sites where the bot only reads the newest or recently changed units.
        if l["source"] not in ("Craigslist", "RentSFNow", "MLSListings") and now - last > timedelta(hours=UNLISTED_HOURS):
            gone[l["id"]] = "no longer on the manager's site"
            continue
        host = urlsplit(l["url"]).netloc
        if host.endswith(".appfolio.com"):  # may only be read through its listings page
            ok = (managers_ok or {}).get(l["source"])
            if ok and datetime.fromisoformat(ok) - last >= timedelta(hours=CL_MISSING_HOURS):
                gone[l["id"]] = "no longer on the manager's site"
            continue
        sites.setdefault(host, []).append(l)
    # Different sites in parallel; each one still gets a single request at a time.
    with ThreadPoolExecutor(max_workers=6) as pool:
        for found in pool.map(_check_site, sites.values()):
            gone.update(found)
    return gone
