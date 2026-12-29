"""One run of the apartment bot. GitHub Actions calls this every hour.

    python -m bot.main            # normal run (skips outside 7am-9pm)
    python -m bot.main --force    # run now regardless of the hour
    python -m bot.main --dry-run  # leave the alert emails unread
"""
import argparse
import hashlib
import json
import os
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
import yaml

from . import craigslist, email_alerts, live, managers, photos
from .evaluate import decide, different_unit, evaluate, reaches, recheck, restate, same_address, same_unit, share, share_by_building, where

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "state.json"
LISTINGS = ROOT / "docs" / "listings.json"
KEEP_DAYS = 30
MIN_GAP = 40        # minutes; GitHub is asked to start 3x an hour because it skips some
RULES_VERSION = 11   # raise after changing the filters in the code (config.yaml changes are noticed)


class Seen(dict):
    """Remembers which ids came up this run, so long-running ads are not forgotten."""

    def __init__(self, *a):
        super().__init__(*a)
        self.touched = set()

    def __contains__(self, key):
        hit = super().__contains__(key)
        if hit:
            self.touched.add(key)
        return hit


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True))


def typical_rents(listings):
    """Median rent by bedroom count, from the listings found so far."""
    by_beds = {}
    for l in listings:
        if l.get("beds") and l.get("price") and not l.get("income_restricted") and l.get("status") != "suspicious":
            by_beds.setdefault(l["beds"], []).append(l["price"])
    return {b: int(median(p)) for b, p in by_beds.items() if len(p) >= 5}


def find_on_map(l, session):
    """Look up an address that came without a map position, for the final area check."""
    if l.get("lat") is None and l.get("address"):
        address = l["address"] if "san francisco" in l["address"].lower() else l["address"] + ", San Francisco, CA"
        l["lat"], l["lon"] = managers.geocode(session, address)
        return l["lat"] is not None
    return False


def in_range(l, search):
    return bool(l["price"]) and l["price"] <= search["max_price"] and reaches(l, search["min_price"])


def newest_emails(items, floor):
    """One entry per place, from its newest email. A building's emails may each quote a
    different unit, so when the newest is under the minimum, the higher rent is kept as a range."""
    newest, top = {}, {}
    for l in items:
        newest[l["id"]] = l
        top[l["id"]] = max(top.get(l["id"], 0), l.get("price_to") or l["price"] or 0)
    for i, l in newest.items():
        if l["price"] and (l.get("price_to") or l["price"]) < floor <= top[i]:
            l["price_to"] = top[i]
    return list(newest.values())


SECOND_LOOK = ("doesn't fit", "not a home, or already taken", "under $", "over $", "no price", "too few", "no laundry", "furnished",
               "sublet", "location not stated", "already found on", "repost of", "same photos")


def second_look(key, v):
    # RentSFNow units are reopened when their page changes; emails when their price does.
    return key.startswith(("cl:", "mls:", "ri:", "ris:", "bd:", "af:", "jw:", "bp:", "gs:", "venn:", "udr:")) and str(v.get("why") or v.get("skip")).startswith(SECOND_LOOK)


def remember_photos(l, known, session):
    known[l["id"]] = {"hashes": photos.fingerprints(l, session), "price": l["price"],
                      "neighborhood": l.get("neighborhood"), "source": l["source"]}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    tz = ZoneInfo(cfg["schedule"]["timezone"])
    now = datetime.now(tz)
    sch = cfg["schedule"]
    if not args.force and not (sch["first_hour"] <= now.hour <= sch["last_hour"]):
        print(f"{now:%H:%M} is outside {sch['first_hour']}:00-{sch['last_hour']}:59; nothing to do.")
        return 0

    env = os.environ.get
    gmail_user, gmail_pw = env("GMAIL_USER"), env("GMAIL_APP_PASSWORD")

    state = load_json(STATE, {"seen": {}, "fingerprints": {}})
    listings = {l["id"]: l for l in load_json(LISTINGS, {"listings": []})["listings"]}
    last = state.get("last_run")
    if last and not args.force and now - datetime.fromisoformat(last) < timedelta(minutes=MIN_GAP):
        print(f"Already ran at {last}; nothing to do.")
        return 0
    # Any change to the settings or rules re-checks what is shown and forgets what was skipped.
    rules = f"{RULES_VERSION}:" + hashlib.sha1(json.dumps(
        [cfg["search"], cfg["neighborhoods"], cfg.get("exclude_neighborhoods"), cfg["scam_filter"]], sort_keys=True).encode()).hexdigest()[:10]
    session = requests.Session()
    cfg["market"] = typical_rents(listings.values())
    rules_changed = state.get("rules") != rules
    if rules_changed:
        for old in [l for l in listings.values() if l.get("from_email")]:
            if email_alerts.is_banner(old["body"]):
                del listings[old["id"]]
                continue
            l = email_alerts.reread(old, cfg["neighborhoods"], lambda a: managers.geocode(session, a), lambda n: managers.find_building(session, n))
            if l["id"] != old["id"]:
                l["first_seen"] = min(l["first_seen"], listings.get(l["id"], l)["first_seen"])
                state["seen"][l["id"]] = state["seen"].pop(old["id"], {"at": old["first_seen"]})
                state.get("photos", {}).pop(old["id"], None)
                del listings[old["id"]]
            listings[l["id"]] = l
        for l in list(listings.values()):
            find_on_map(l, session)
            if recheck(l, cfg)["status"] == "excluded":
                print(f"  drop  {l['price']} {l.get('neighborhood')}: {l['exclude_reason']} | {l['title'][:60]}")
                del listings[l["id"]]
        state["seen"] = {k: v for k, v in state["seen"].items() if k in listings or v.get("skip") == "rented"}
        state["fingerprints"] = {k: v for k, v in state["fingerprints"].items() if v.get("id") in listings}
        state["rules"] = rules
        for l in listings.values():
            restate(l)
    elif not last or datetime.fromisoformat(last).date() != now.date():
        # Once a day, look again at places turned down for something the owner may have changed.
        state["seen"] = {k: v for k, v in state["seen"].items() if k in listings or not second_look(k, v)}
    for l in listings.values():  # blank spacer images saved from emails by an earlier version
        if l.get("from_email"):
            l["images"] = [u for u in l.get("images") or [] if email_alerts.real_photo(u)]
    # ---- drop listings that were taken down ----
    gone = live.find_gone(listings.values(), now, state.get("craigslist_ok"), state.get("managers_ok"), cfg["neighborhoods"])
    for i, l in listings.items():  # prices and details may have changed
        if i not in gone and recheck(l, cfg)["status"] == "excluded":
            gone[i] = f"no longer fits: {l['exclude_reason']}"
    for i, why in gone.items():
        l = listings.pop(i)
        print(f"  gone  {l['price']} {l.get('neighborhood')}: {why} | {l['title'][:60]}")
        if why.startswith(("no longer", "not in")):
            state["seen"].pop(i, None)  # add it again if it comes back
    if gone:
        # A copy skipped as a duplicate of a removed ad may still be up: look at it again.
        copies = ("already found on", "repost of", "same photos")
        state["seen"] = {k: v for k, v in state["seen"].items() if not (v.get("why") or "").startswith(copies)}
        state["fingerprints"] = {k: v for k, v in state["fingerprints"].items() if v.get("id") not in gone}
        state["photos"] = {k: v for k, v in state.get("photos", {}).items() if k not in gone}
    print(f"still up: {len(listings)} listings ({len(gone)} removed)")

    # Only copies of a place that is on the dashboard count as reposts.
    seen, fps = Seen(state["seen"]), {k: v for k, v in state["fingerprints"].items() if v.get("id") in listings}

    # ---- collect ----
    new = []
    from_emails = []
    problems = []  # shown on the dashboard
    pool = ThreadPoolExecutor(max_workers=1)
    from_managers = pool.submit(managers.collect, cfg, seen)  # alongside Craigslist
    try:
        new += craigslist.collect(cfg, seen)
        state["craigslist_ok"] = now.isoformat(timespec="minutes")
    except craigslist.Blocked as e:
        print(f"WARNING: {e}")
        problems.append("Craigslist")
    except Exception as e:
        print(f"WARNING: Craigslist failed: {e}")
        problems.append("Craigslist")
    try:
        new += from_managers.result()
        state.setdefault("managers_ok", {}).update({n: now.isoformat(timespec="minutes") for n in managers.READ_OK})
    except Exception as e:
        print(f"WARNING: property managers failed: {e}")
        problems.append("the landlord sites")
    try:
        if not args.dry_run:  # reading marks alert emails as read
            from_emails = email_alerts.collect(gmail_user, gmail_pw, days=7 if rules_changed else 3)
    except Exception as e:
        print(f"WARNING: email alerts failed: {e}")
        problems.append("the Zillow and Zumper emails")
    problems += [f"some {site} emails" for site in sorted(email_alerts.UNREADABLE)]

    prices = {i: p for i, p in managers.PRICES.items() if p}
    for l in newest_emails(from_emails, cfg["search"]["min_price"]):
        if l["id"] in listings and l["price"]:
            prices[l["id"]] = l["price"]
            if l["images"]:
                listings[l["id"]]["images"] = l["images"]
            listings[l["id"]]["url"] = l["url"]
            for k in ("price_to", "price_from"):
                listings[l["id"]].pop(k, None)
                if l.get(k):
                    listings[l["id"]][k] = l[k]
        # Turned down for its price before, but the price is in range now.
        repriced = str((seen.get(l["id"]) or {}).get("why")).startswith(("under $", "over $", "no price")) and in_range(l, cfg["search"])
        if l["id"] not in seen or repriced:
            new.append(email_alerts.place_listing(l, cfg["neighborhoods"], lambda a: managers.geocode(session, a), lambda n: managers.find_building(session, n)))

    for i, price in prices.items():
        l = listings.get(i)
        if l and price != l["price"]:
            print(f"  price {l['price']} -> {price} | {l['title'][:60]}")
            l["price"] = price
            if recheck(l, cfg)["status"] == "excluded":
                del listings[i]
                seen.pop(i, None)

    for v in seen.values():
        if isinstance(v, dict):
            v.setdefault("at", now.isoformat(timespec="minutes"))

    # ---- evaluate ----
    counts = {}
    stamp = now.isoformat(timespec="minutes")
    known_photos = state.setdefault("photos", {})
    photo_session = photos.new_session()
    if photos.Image:
        for l in listings.values():
            if l["id"] not in known_photos:
                remember_photos(l, known_photos, photo_session)
    new.sort(key=lambda l: not l.get("trusted"))  # managers first: theirs are the originals
    for l in new:
        others = {k: v for k, v in fps.items() if not different_unit(l, listings.get(v.get("id")))}
        evaluate(l, cfg, others)
        # A vague "western addition" label gets a second look once the address is on the map.
        if (l["status"] != "excluded" or l["exclude_reason"].startswith("in ")) and find_on_map(l, session):
            l.pop("exclude_reason", None)
            decide(l, cfg)
        if photos.Image and l["status"] != "excluded":
            remember_photos(l, known_photos, photo_session)
            match = photos.compare(l, known_photos[l["id"]]["hashes"],
                                   {k: v for k, v in known_photos.items() if not different_unit(l, listings.get(k))})
            if match and match[0] == "copied":
                l["copied_photos"] = match[1:]
                evaluate(l, cfg, others)
            elif match:
                l["status"], l["exclude_reason"] = "excluded", f"same photos and price as a listing from {match[1]}"
        twin = l["status"] != "excluded" and same_unit(l, listings.values())
        if twin and twin.get("from_email") and not l.get("from_email"):
            # The ad itself says more than the email did, so it takes the email's place.
            share(l, twin, twin["source"], same_home=True)
            l["found_first"] = twin["first_seen"]
            seen[twin["id"]] = {"at": stamp, "status": "excluded", "why": f"already found on {l['source']}"}
            del listings[twin["id"]]
        elif twin:
            share(twin, l, l["source"], same_home=True)
            l["status"], l["exclude_reason"] = "excluded", f"already found on {twin['source']}"
        counts[l["status"]] = counts.get(l["status"], 0) + 1
        seen[l["id"]] = {"at": stamp, "status": l["status"], "why": l.get("exclude_reason")}
        if l["status"] == "excluded":
            seen[l["id"]]["what"] = f"{l.get('price')} {l['title'][:60]}"  # to check later what was turned down
        elif l.get("fingerprint") and l["fingerprint"] not in fps:
            fps[l["fingerprint"]] = {"id": l["id"], "price": l.get("price"), "neighborhood": l.get("neighborhood"), "at": stamp}
        if l["status"] == "excluded":
            print(f"  skip  {l.get('price')} {l.get('neighborhood')}: {l['exclude_reason']} | {l['title'][:60]}")
            continue
        l["first_seen"] = l.pop("found_first", stamp)
        l["last_seen"] = stamp
        l["body"] = (l.get("body") or "")[:1500]
        l.pop("attrs", None)
        l.pop("facts", None)
        if l.get("facts_only"):
            l["body"], l["images"] = "", []
        listings[l["id"]] = l
        print(f"  {l['status']:<10} {l['price']} {l.get('neighborhood')} rank={l['rank']} scam={l['scam_score']} | {l['title'][:60]}")

    print(f"new listings: {len(new)} -> {counts}")

    # ---- forget old ----
    cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat()
    for k in seen.touched:
        if not dict.__contains__(seen, k):
            continue  # removed during this run, after a price change
        dict.__getitem__(seen, k)["at"] = stamp
        if k in listings:
            listings[k]["last_seen"] = stamp
    listings = {k: v for k, v in listings.items() if v.get("last_seen", v.get("first_seen", stamp)) >= cutoff}
    state["seen"] = {k: v for k, v in seen.items() if not isinstance(v, dict) or v.get("at", stamp) >= cutoff}
    state["photos"] = {k: v for k, v in known_photos.items() if k in listings}
    state["fingerprints"] = {k: v for k, v in fps.items() if v.get("at", stamp) >= cutoff}

    # An emailed place whose own ad is also here: the ad says more, so it stays.
    for l in [l for l in listings.values() if l.get("from_email")]:
        ad = same_unit(l, [o for o in listings.values() if not o.get("from_email")])
        if ad:
            share(ad, l, l["source"], same_home=True)
            ad["first_seen"] = min(ad["first_seen"], l["first_seen"])
            seen[l["id"]] = {"at": stamp, "status": "excluded", "why": f"already found on {ad['source']}"}
            state["seen"][l["id"]] = seen[l["id"]]
            del listings[l["id"]]
            print(f"  same  {l['price']} {l['title'][:40]}: already found on {ad['source']}")
    # An emailed card without an address, when another card shows the same photo at the same rent and says where it is.
    def photo(l):
        return urlsplit((l.get("images") or [""])[0]).path
    for l in [l for l in listings.values() if l.get("from_email") and l.get("location_unknown") and photo(l)]:
        other = next((o for o in listings.values() if o.get("from_email") and not o.get("location_unknown") and photo(o) == photo(l)
                      and (o["price"], o.get("beds")) == (l["price"], l.get("beds"))), None)
        if other:
            seen[l["id"]] = {"at": stamp, "status": "excluded", "why": f"already found on {other['source']}"}
            state["seen"][l["id"]] = seen[l["id"]]
            del listings[l["id"]]
            print(f"  same  {l['price']} {l['title'][:40]}: same photo as {other['title'][:40]}")
    # HotPads sends one card for a whole building ("from $4,375, studio to 2 beds"). When the building's
    # homes of that size are here from another site, those say more, so its card is dropped.
    for l in [l for l in listings.values() if l["source"] == "HotPads" and l.get("price_from")]:
        other = next((o for o in listings.values() if o["source"] != "HotPads" and (o.get("beds") or 0) >= (l.get("beds") or 0)
                      and same_address(where(l)[0], where(o)[0])), None)
        if other:
            share(other, l, l["source"])
            seen[l["id"]] = {"at": stamp, "status": "excluded", "why": f"already found on {other['source']}"}
            state["seen"][l["id"]] = seen[l["id"]]
            del listings[l["id"]]
            print(f"  same  {l['price']} {l['title'][:40]}: building already found on {other['source']}")
    share_by_building(listings.values())
    state["last_run"] = stamp
    save_json(STATE, state)
    save_json(LISTINGS, {
        "updated": stamp,
        "problems": problems,
        "config": {k: cfg["search"][k] for k in ("min_price", "max_price", "ideal_price", "min_bedrooms", "min_bathrooms")} | {"neighborhoods": cfg["neighborhoods"]},
        "listings": sorted(listings.values(), key=lambda x: -x.get("rank", 0)),
    })
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        # Shown on the run's summary page, so the cause can be seen without opening the log.
        at = [f for f in traceback.extract_tb(e.__traceback__) if "/bot/" in f.filename][-1]
        print(f"::error::{type(e).__name__} in {Path(at.filename).name} line {at.lineno}")
        raise
