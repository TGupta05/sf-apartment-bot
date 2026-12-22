"""One run of the apartment bot. GitHub Actions calls this every hour.

    python -m bot.main            # normal run (skips outside 7am-9pm)
    python -m bot.main --force    # run now regardless of the hour
    python -m bot.main --dry-run  # collect and evaluate, but send nothing
"""
import argparse
import hashlib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import requests
import yaml

from . import craigslist, email_alerts, live, managers, notify, photos
from .evaluate import decide, evaluate, recheck, same_unit

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "state.json"
LISTINGS = ROOT / "docs" / "listings.json"
KEEP_DAYS = 30
MIN_GAP = 40        # minutes; GitHub is asked to start 3x an hour because it skips some
MAX_ALERTS = 5      # phone alerts per run; the rest are summed up in one
RULES_VERSION = 6   # raise after changing the filters in the code (config.yaml changes are noticed)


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
    if l.get("lat") is None and re.match(r"\s*\d", l.get("address") or ""):
        address = l["address"] if "san francisco" in l["address"].lower() else l["address"] + ", San Francisco, CA"
        l["lat"], l["lon"] = managers.geocode(session, address)
        return l["lat"] is not None
    return False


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
    email_to = env("DIGEST_TO") or gmail_user
    topic = env("NTFY_TOPIC")
    dashboard_url = env("DASHBOARD_URL", "")
    if args.dry_run:
        topic = None

    state = load_json(STATE, {"seen": {}, "fingerprints": {}, "last_digest": None})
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
            l = email_alerts.reread(old, cfg["neighborhoods"], lambda a: managers.geocode(session, a))
            if l["id"] != old["id"]:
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
    # ---- drop listings that were taken down ----
    gone = live.find_gone(listings.values(), now, state.get("craigslist_ok"), state.get("managers_ok"))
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

    seen, fps = Seen(state["seen"]), state["fingerprints"]

    # ---- collect ----
    new = []
    from_emails = []
    pool = ThreadPoolExecutor(max_workers=1)
    from_managers = pool.submit(managers.collect, cfg, seen)  # alongside Craigslist
    try:
        new += craigslist.collect(cfg, seen)
        state["craigslist_ok"] = now.isoformat(timespec="minutes")
    except craigslist.Blocked as e:
        print(f"WARNING: {e}")
        notify.ntfy_text(topic, "Apartment bot: Craigslist blocked this run",
                         "Craigslist refused the request from the cloud runner. If this repeats, see README > Troubleshooting.")
    except Exception as e:
        print(f"WARNING: Craigslist failed: {e}")
    try:
        new += from_managers.result()
        state.setdefault("managers_ok", {}).update({n: now.isoformat(timespec="minutes") for n in managers.READ_OK})
    except Exception as e:
        print(f"WARNING: property managers failed: {e}")
    try:
        if not args.dry_run:  # reading marks alert emails as read
            from_emails = email_alerts.collect(gmail_user, gmail_pw, days=7 if rules_changed else 3)
    except Exception as e:
        print(f"WARNING: email alerts failed: {e}")

    for l in {l["id"]: l for l in reversed(from_emails)}.values():
        if l["id"] not in seen:
            new.append(email_alerts.place_listing(l, cfg["neighborhoods"], lambda a: managers.geocode(session, a)))

    for v in seen.values():
        if isinstance(v, dict):
            v.setdefault("at", now.isoformat(timespec="minutes"))
    first_run = state.get("last_run") is None

    # ---- evaluate ----
    counts, alerts = {}, []
    stamp = now.isoformat(timespec="minutes")
    known_photos = state.setdefault("photos", {})
    photo_session = photos.new_session()
    if photos.Image:
        for l in listings.values():
            if l["id"] not in known_photos:
                remember_photos(l, known_photos, photo_session)
    new.sort(key=lambda l: not l.get("trusted"))  # managers first: theirs are the originals
    for l in new:
        evaluate(l, cfg, fps)
        # A vague "western addition" label gets a second look once the address is on the map.
        if (l["status"] != "excluded" or l["exclude_reason"].startswith("in ")) and find_on_map(l, session):
            l.pop("exclude_reason", None)
            decide(l, cfg)
        if photos.Image and l["status"] != "excluded":
            remember_photos(l, known_photos, photo_session)
            match = photos.compare(l, known_photos[l["id"]]["hashes"], known_photos)
            if match and match[0] == "copied":
                l["copied_photos"] = match[1:]
                evaluate(l, cfg, fps)
            elif match:
                l["status"], l["exclude_reason"] = "excluded", f"same photos and price as a listing from {match[1]}"
        twin = l["status"] != "excluded" and same_unit(l, listings.values())
        if twin:
            l["status"], l["exclude_reason"] = "excluded", f"already found on {twin['source']}"
        counts[l["status"]] = counts.get(l["status"], 0) + 1
        seen[l["id"]] = {"at": stamp, "status": l["status"], "why": l.get("exclude_reason")}
        if l.get("fingerprint") and l["fingerprint"] not in fps:
            fps[l["fingerprint"]] = {"id": l["id"], "price": l.get("price"), "neighborhood": l.get("neighborhood"), "at": stamp}
        if l["status"] == "excluded":
            print(f"  skip  {l.get('price')} {l.get('neighborhood')}: {l['exclude_reason']} | {l['title'][:60]}")
            continue
        l["first_seen"] = stamp
        l["body"] = (l.get("body") or "")[:1500]
        l.pop("attrs", None)
        l.pop("facts", None)
        if l.get("facts_only"):
            l["body"], l["images"] = "", []
        listings[l["id"]] = l
        print(f"  {l['status']:<10} {l['price']} {l.get('neighborhood')} rank={l['rank']} scam={l['scam_score']} | {l['title'][:60]}")
        if l["status"] == "top" and (l.get("beds") or 9) >= cfg["search"].get("alert_min_bedrooms", 1):
            alerts.append(l)

    print(f"new listings: {len(new)} -> {counts}")

    # ---- phone alerts ----
    if first_run and alerts:
        # Don't send one alert per existing listing on day one.
        notify.ntfy_text(topic, f"Apartment bot is running: {len(alerts)} top matches already listed",
                         f"Open the dashboard to see them. From now on you'll get one alert per new top match. {dashboard_url}")
        alerts = []
    alerts.sort(key=lambda x: -x["rank"])
    if len(alerts) > MAX_ALERTS:
        notify.ntfy_text(topic, f"{len(alerts) - MAX_ALERTS} more top matches",
                         f"Alerts are limited to {MAX_ALERTS} per run. See the rest on the dashboard. {dashboard_url}")
        alerts = alerts[:MAX_ALERTS]
    for l in alerts:
        try:
            if notify.ntfy(topic, l):
                l["alerted"] = stamp
        except Exception as e:
            print(f"WARNING: ntfy failed: {e}")

    # ---- forget old ----
    cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat()
    for k in seen.touched:
        dict.__getitem__(seen, k)["at"] = stamp
        if k in listings:
            listings[k]["last_seen"] = stamp
    listings = {k: v for k, v in listings.items() if v.get("last_seen", v.get("first_seen", stamp)) >= cutoff}
    state["seen"] = {k: v for k, v in seen.items() if not isinstance(v, dict) or v.get("at", stamp) >= cutoff}
    state["photos"] = {k: v for k, v in known_photos.items() if k in listings}
    state["fingerprints"] = {k: v for k, v in fps.items() if v.get("at", stamp) >= cutoff}

    # ---- daily digest ----
    today = now.date().isoformat()
    if now.hour >= sch["digest_hour"] and state.get("last_digest") != today and not args.dry_run:
        since = (now - timedelta(hours=24)).isoformat()
        recent = sorted((l for l in listings.values() if l["first_seen"] >= since and l.get("cats") != "no"), key=lambda x: -x["rank"])
        groups = [
            ("Best matches", [l for l in recent if l["status"] in ("top", "match")]),
            ("Worth a look: confirm laundry, cats or location", [l for l in recent if l["status"] == "confirm"]),
        ]
        n = sum(len(g[1]) for g in groups)
        hidden = sum(1 for l in recent if l["status"] == "suspicious")
        if n:
            subject = f"{n} new SF apartment{'s' if n != 1 else ''} today" + (f" ({hidden} hidden as suspicious)" if hidden else "")
            try:
                if notify.send_email(gmail_user, gmail_pw, email_to, subject, notify.digest_html(groups, dashboard_url)):
                    print(f"digest sent: {subject}")
            except Exception as e:
                print(f"WARNING: digest email failed: {e}")
        state["last_digest"] = today

    state["last_run"] = stamp
    save_json(STATE, state)
    save_json(LISTINGS, {
        "updated": stamp,
        "config": {k: cfg["search"][k] for k in ("min_price", "max_price", "ideal_price", "min_bedrooms", "min_bathrooms")} | {"neighborhoods": cfg["neighborhoods"]},
        "listings": sorted(listings.values(), key=lambda x: -x.get("rank", 0)),
    })
    return 0


if __name__ == "__main__":
    sys.exit(main())
