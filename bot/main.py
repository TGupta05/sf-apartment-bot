"""One run of the apartment bot. GitHub Actions calls this every hour.

    python -m bot.main            # normal run (skips outside 7am-9pm)
    python -m bot.main --force    # run now regardless of the hour
    python -m bot.main --dry-run  # collect and evaluate, but send nothing
"""
import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import yaml

from . import craigslist, email_alerts, managers, notify
from .evaluate import evaluate, same_unit

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "state.json"
LISTINGS = ROOT / "docs" / "listings.json"
KEEP_DAYS = 30
MIN_GAP = 40        # minutes; GitHub is asked to start 3x an hour because it skips some
MAX_ALERTS = 5      # phone alerts per run; the rest are summed up in one
RULES_VERSION = 3   # raise after changing the filters: skipped listings get re-checked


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
    recheck = []
    if state.get("rules", 1) != RULES_VERSION:
        # Re-read listings that came from emails, and forget everything skipped.
        for l in [l for l in listings.values() if l.get("from_email") or l.get("from_saved_search")]:
            del listings[l["id"]]
            recheck.append(email_alerts.make_listing(l["body"], l["url"], l["source"], (l.get("images") or [None])[0]))
        recheck = list({l["id"]: l for l in recheck}.values())
        state["seen"] = {k: v for k, v in state["seen"].items() if k in listings}
        state["fingerprints"] = {k: v for k, v in state["fingerprints"].items() if v.get("id") in listings}
        state["rules"] = RULES_VERSION
    quiet = {l["id"] for l in recheck}  # already shown once: no second phone alert
    seen, fps = Seen(state["seen"]), state["fingerprints"]

    # ---- collect ----
    new = []
    pool = ThreadPoolExecutor(max_workers=1)
    from_managers = pool.submit(managers.collect, cfg, seen)  # alongside Craigslist
    try:
        new += craigslist.collect(cfg, seen)
    except craigslist.Blocked as e:
        print(f"WARNING: {e}")
        notify.ntfy_text(topic, "Apartment bot: Craigslist blocked this run",
                         "Craigslist refused the request from the cloud runner. If this repeats, see README > Troubleshooting.")
    except Exception as e:
        print(f"WARNING: Craigslist failed: {e}")
    try:
        new += from_managers.result()
    except Exception as e:
        print(f"WARNING: property managers failed: {e}")
    try:
        if not args.dry_run:  # reading marks alert emails as read
            recheck += email_alerts.collect(gmail_user, gmail_pw)
    except Exception as e:
        print(f"WARNING: email alerts failed: {e}")

    session = requests.Session()
    for l in {l["id"]: l for l in reversed(recheck)}.values():
        if l["id"] not in seen:
            new.append(email_alerts.place_listing(l, cfg["neighborhoods"], lambda a: managers.geocode(session, a)))

    for v in seen.values():
        if isinstance(v, dict):
            v.setdefault("at", now.isoformat(timespec="minutes"))
    first_run = state.get("last_run") is None

    # ---- evaluate ----
    counts, alerts = {}, []
    stamp = now.isoformat(timespec="minutes")
    for l in new:
        evaluate(l, cfg, fps)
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
        listings[l["id"]] = l
        print(f"  {l['status']:<10} {l['price']} {l.get('neighborhood')} rank={l['rank']} scam={l['scam_score']} | {l['title'][:60]}")
        if l["status"] == "top" and l["id"] not in quiet:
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
    state["fingerprints"] = {k: v for k, v in fps.items() if v.get("at", stamp) >= cutoff}

    # ---- daily digest ----
    today = now.date().isoformat()
    if now.hour >= sch["digest_hour"] and state.get("last_digest") != today and not args.dry_run:
        since = (now - timedelta(hours=24)).isoformat()
        recent = sorted((l for l in listings.values() if l["first_seen"] >= since), key=lambda x: -x["rank"])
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
        "config": {k: cfg["search"][k] for k in ("max_price", "ideal_price", "min_bedrooms")} | {"neighborhoods": cfg["neighborhoods"]},
        "listings": sorted(listings.values(), key=lambda x: -x.get("rank", 0)),
    })
    return 0


if __name__ == "__main__":
    sys.exit(main())
