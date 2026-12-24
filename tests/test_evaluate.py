import yaml
from pathlib import Path
from bot.evaluate import evaluate

CFG = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text())
CFG["scam_filter"]["enabled"] = True  # off in config.yaml, still tested
BASE = dict(id="t", source="Craigslist", url="https://x", price=6400, beds=2, baths=2,
            neighborhood="noe valley", attrs=[], image_count=8, address="24th near Castro", lat=37.75, lon=-122.43)


def run(**kw):
    return evaluate({**BASE, **kw}, CFG, {})


def test_good_listing_is_top():
    l = run(title="Sunny 2BR flat", body="Quiet rear unit with in-unit washer/dryer, dishwasher, garage parking. Cats OK. " * 3,
            attrs=["cats are ok - purrr", "w/d in unit"])
    assert l["status"] == "top", l
    assert l["parking"] == "yes" and l["dishwasher"] and l["sunny"] and l["quiet"]


def test_overseas_wire_scam_hidden():
    l = run(title="2BR Noe Valley", price=4600, attrs=["w/d in unit", "cats are ok - purrr"],
            body="I am currently out of the country on a mission trip. Send the deposit by wire transfer and I will mail you the keys. " * 2)
    assert l["status"] == "suspicious" and l["scam_score"] >= 10


def test_ai_text_flagged():
    body = ("Nestled in the heart of Noe Valley, this stunning home boasts a seamless blend of modern living. "
            "Discover the perfect blend of comfort; your sanctuary awaits. Elevate your lifestyle in this vibrant oasis. ") * 2
    l = run(title="2BR", body=body, attrs=["w/d in unit", "cats are ok - purrr"], image_count=0)
    assert l["status"] == "suspicious"
    assert any("AI" in r for r in l["scam_reasons"])


def test_unknown_laundry_needs_confirm():
    l = run(title="2BR flat", body="Lovely flat near the park with hardwood floors and a big kitchen, cats welcome. " * 3)
    assert l["status"] == "confirm" and l["laundry"] == "unknown" and l["cats"] == "yes"


def test_exclusions():
    assert run(title="Fully furnished 2BR", body="w/d in unit, cats ok " * 10)["exclude_reason"] == "furnished"
    assert run(title="2BR sublet Jan-Mar", body="w/d in unit, cats ok " * 10)["exclude_reason"].startswith("sublet")
    assert run(title="2BR", body="No laundry. Cats ok. " * 10)["exclude_reason"] == "no laundry"
    assert run(title="Studio", body="w/d in unit, cats ok " * 10, beds=0)["exclude_reason"] == "too few bedrooms"
    assert run(title="2BR", price=10200, body="x " * 50)["exclude_reason"] == "over $10,000"


def test_not_false_positives():
    l = run(title="Unfurnished 2BR", body="In-unit W/D. Cats OK. Great for roommates. Short Term Leases Available too. " * 3)
    assert l["status"] == "top", l.get("exclude_reason")


def test_no_subletting_policy_is_not_a_sublet():
    ok = "In-unit W/D. Cats OK. "
    for rule in ("Subletting is strictly prohibited. Contact staff should you come across a sublet or short term stay at this location.",
                 "No sublets or short-term rentals.", "Subleasing not allowed.", "Laundry room available too."):
        l = run(title="2BR", body=ok * 4 + rule)
        assert l["status"] == "top", (rule, l.get("exclude_reason"))
    for real in ("This is a sublet, no pets issue.", "Sublease available Jan to March.", "Room available in shared flat."):
        assert run(title="2BR", body=ok * 4 + real)["exclude_reason"].startswith("sublet"), real


def test_site_facts_and_trust():
    l = run(title="2BR", body="Nestled oasis, stunning vibrant retreat, seamless haven awaits. Washer / Dryer: in Unit. " * 2,
            trusted=True, image_count=None, facts={"cats": "yes"})
    assert l["status"] == "top" and l["laundry"] == "yes"
    assert run(title="2BR", body="Amenities: Onsite Coin Operated Laundry. ", trusted=True, facts={"cats": "yes"})["laundry"] == "onsite"
    l = run(title="2BR", body="W/D in unit. Cats not allowed, Dogs allowed. " * 5)
    assert l["cats"] == "no" and l["status"] == "match"  # kept and labeled


def test_same_unit_across_sites():
    from bot.evaluate import same_unit
    cl = {**BASE, "title": "1040 Ashbury@Downey/2BA", "address": "Ashbury near Downey"}
    mgr = {**BASE, "source": "Manager", "title": "Nice flat", "address": "1040 Ashbury St #2, San Francisco, CA"}
    assert same_unit(mgr, [cl]) is cl
    assert same_unit({**mgr, "price": 1}, [cl]) is None
    assert same_unit({**mgr, "address": "1040 Ashbury St #3"}, [{**mgr, "source": "Craigslist"}]) is None
    assert same_unit({**mgr, "address": "2 bedroom home", "title": "20 min to BART"}, [cl]) is None
    a = {**BASE, "title": "2 bedroom + office w/ 2 decks and yard  ~ J.Wavro"}
    assert same_unit({**BASE, "source": "J.Wavro", "title": "2 bedroom + office w/ 2 decks and yard"}, [a]) is a


def email(text):
    from bot.email_alerts import make_listing, place_listing
    coords = {"312 Baker, San Francisco, CA": (37.7735, -122.4410), "4242 Irving Street, San Francisco, CA": (37.7636, -122.5040)}
    l = make_listing(text, "https://x/1", "Zumper")
    return evaluate(place_listing(l, CFG["neighborhoods"], lambda a: coords.get(a, (None, None))), CFG, {})


def test_email_cards_are_checked_not_trusted():
    l = email("$4,695 2 Beds | 2 Baths 312 Baker, San Francisco View Listing Call (866) 350-6591")
    assert (l["title"], l["neighborhood"], l["status"]) == ("312 Baker", "nopa", "confirm")
    assert email("$4,600 2 Beds | 2 Baths 4242 Irving Street, San Francisco View Listing")["exclude_reason"] == "outside neighborhoods"
    assert email("SPECIALS $6,180 to $6,445 2 Beds | 2 Baths Avalon at Mission Bay View Listing")["exclude_reason"] == "outside neighborhoods"
    assert email("$5,580 2 Beds | 2 Baths Castro Villa, San Francisco Dishwasher Furnished + View Listing")["exclude_reason"] == "furnished"
    l = email("$5,611 Total Monthly Price 2 Beds | 2 Baths Astella, San Francisco View Listing")
    assert l["title"] == "Astella" and l["exclude_reason"] == "location not stated"
    assert l["id"] == email("$5,700 2 Beds | 2 Baths Astella, San Francisco View Listing")["id"]


def test_duboce_triangle():
    from bot import neighborhoods as nh
    w = CFG["neighborhoods"]
    assert nh.from_text("castro / duboce triangle", w) == "duboce triangle"
    assert nh.from_coords(37.7665, -122.4320, w) == "duboce triangle"  # Noe & 14th
    assert nh.from_coords(37.7609, -122.4350, w) == "castro"  # 18th & Castro
    assert nh.from_coords(37.7720, -122.4310, w) == "lower haight"  # Haight & Fillmore


def test_private_room_wording():
    ok = "In-unit W/D. Cats OK. " * 4
    assert run(title="3BR condo", body=ok + "Close the pocket door to make the parlor a nice private room to be used as an office.")["status"] == "top"
    for real in ("Private Room For Rent!!", "Private room in a shared house.", "Private bedroom in our apartment."):
        assert run(title=real, body=ok)["exclude_reason"].startswith("sublet"), real


def test_price_and_bath_limits():
    ok = "In-unit W/D. Cats OK. " * 10
    assert run(title="2BR", body=ok, price=4495)["exclude_reason"] == "under $4,500"
    assert run(title="2BR", body=ok, price=4500)["status"] == "top"
    assert run(title="2BR", body=ok, baths=1)["status"] == "top"
    assert run(title="2BR", body=ok, baths=0.5)["exclude_reason"] == "too few bathrooms"
    assert run(title="2BR", body=ok, baths=1.5)["status"] == "top"
    assert run(title="2BR", body=ok, baths=None)["status"] == "confirm"


def test_new_scam_signals():
    ok = "In-unit W/D. Cats OK. " * 10
    for bad in ("Message me on WhatsApp for a tour.", "Send deposit by Zelle to hold it.", "Email me: jane (at) gmail (dot) com",
                "Call four one five five five five", "Reply with full name, occupation, reason for moving, move-in date"):
        assert run(title="2BR", body=ok + bad)["scam_score"] >= 3, bad
    for fine in ("Application fee $48 paid at the time of applying. Open house Sunday at 2.", "Rent may be paid online. Security deposit $6,000.",
                 "Two four-burner stoves and three bedrooms, one bath."):
        assert run(title="2BR", body=ok + fine)["scam_score"] == 0, fine
    assert "outside San Francisco" in run(title="2BR", body=ok, lat=37.80, lon=-122.27)["scam_reasons"][0]
    assert run(title="2BR", body=ok)["scam_score"] == 0
    assert evaluate({**BASE, "title": "3BR", "body": ok, "beds": 3, "price": 5300}, {**CFG, "market": {3: 9000}}, {})["scam_score"] == 3


def test_copied_photos():
    from bot.photos import compare
    a, b = "0f1e2d3c4b5a6978", "8899aabbccddeeff"
    known = {"m": {"hashes": [a, b], "price": 7000, "neighborhood": "castro", "source": "J.Wavro"}}
    l = {"id": "x", "price": 5000, "neighborhood": "castro"}
    assert compare(l, [a, b], known)[:2] == ("copied", 5)
    assert compare({**l, "price": 7000}, [a, b], known)[0] == "duplicate"
    assert compare({**l, "price": 6900}, [a, b], known) is None
    assert compare({**l, "price": 6900, "neighborhood": "mission"}, [a, b], known)[:2] == ("copied", 3)
    assert compare(l, [a], known) is None  # one shared lobby photo


def test_blocked_areas():
    ok = "In-unit W/D. Cats OK. " * 10
    def why(**kw):
        return run(**{"title": "2BR", "body": ok, **kw}).get("exclude_reason")
    # The map position wins over what the ad claims.
    assert why(neighborhood="mission", lat=37.7785, lon=-122.4056) == "in soma"            # 6th & Howard
    assert why(neighborhood="nopa", lat=37.7795, lon=-122.4185) == "in civic center"       # City Hall
    assert why(neighborhood="japantown", lat=37.7840, lon=-122.4140) == "in tenderloin"    # Eddy & Leavenworth
    l = run(title="2BR", body=ok, neighborhood="japantown", lat=37.7815, lon=-122.4290)
    assert l["neighborhood"] == "western addition" and l["status"] != "excluded"  # shown, under its real name
    for name, lat, lon in (("nopa", 37.7765, -122.4380), ("japantown", 37.7852, -122.4300), ("lower haight", 37.7722, -122.4310),
                           ("mission", 37.7650, -122.4190), ("potrero hill", 37.7620, -122.3980), ("duboce triangle", 37.7665, -122.4320)):
        assert why(neighborhood=name, lat=lat, lon=lon, area_text="western addition") is None, name
    # Without a map position, the poster's own words decide.
    assert why(lat=None, lon=None, area_text="SOMA / south beach") == "in soma"
    assert why(lat=None, lon=None, title="Tenderloin 2BR loft") == "in tenderloin"
    assert run(title="2BR", body=ok, neighborhood="western addition", lat=37.7764, lon=-122.4346)["neighborhood"] == "nopa"
    assert why(title="Mission flat, 10 min to SoMa", body=ok + "Close to Civic Center BART.") is None


def test_scam_filter_can_be_turned_off():
    from bot.evaluate import recheck
    off = {**CFG, "scam_filter": {**CFG["scam_filter"], "enabled": False}}
    ad = {**BASE, "title": "2BR", "body": "In-unit W/D. Cats OK. Message me on WhatsApp and pay by wire transfer. " * 3}
    hidden = evaluate(dict(ad), CFG, {})
    assert hidden["status"] == "suspicious"
    assert recheck(hidden, off)["status"] == "top" and hidden["scam_score"] == 0
    assert evaluate(dict(ad), off, {})["status"] == "top"


def test_taken_down_pages():
    from bot.live import page_gone
    assert page_gone(410, "Craigslist", "")
    assert page_gone(200, "Craigslist", "<p>This posting has been deleted by its author.</p>")
    assert page_gone(200, "Chandler Properties", "<p>The listing you are trying to access was not found.</p>")
    assert page_gone(200, "RentSFNow", "<b>No Longer Available</b>")
    assert not page_gone(200, "Craigslist", "<h1>2BR</h1><section id=postingbody>Delete this posting has expired notice</section>")
    assert not page_gone(500, "Craigslist", "") and not page_gone(403, "Craigslist", "")


def test_old_listings_age_out(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from bot import live
    now = datetime.now(timezone.utc)
    ago = lambda **k: (now - timedelta(**k)).isoformat()
    monkeypatch.setattr(live, "_check_site", lambda items, wanted: {})
    out = live.find_gone([
        {"id": "old-email", "source": "Zumper", "url": "https://z/1", "from_email": True, "first_seen": ago(days=15)},
        {"id": "new-email", "source": "Zumper", "url": "https://z/2", "from_email": True, "first_seen": ago(days=20), "last_seen": ago(days=2)},
        {"id": "unlisted", "source": "J.Wavro", "url": "https://j/1", "first_seen": ago(days=3), "last_seen": ago(hours=30)},
        {"id": "listed", "source": "J.Wavro", "url": "https://j/2", "first_seen": ago(days=3), "last_seen": ago(hours=10)},
        {"id": "pulled", "source": "Craigslist", "url": "https://c/1", "first_seen": ago(days=3), "last_seen": ago(hours=5)},
        {"id": "in-search", "source": "Craigslist", "url": "https://c/2", "first_seen": ago(days=3), "last_seen": ago(hours=1)},
    ], now, ago(hours=1))
    assert set(out) == {"old-email", "unlisted", "pulled"}
    # When the search itself has been failing, a stale date proves nothing.
    old = {"id": "x", "source": "Craigslist", "url": "https://c/1", "first_seen": ago(days=3), "last_seen": ago(hours=9)}
    assert live.find_gone([old], now, ago(hours=9)) == {}


def test_laundry_kinds():
    from bot.evaluate import laundry
    for text, want in (("In-unit washer/dryer", "yes"), ("Laundry on-site", "onsite"), ("Shared laundry room", "onsite"), ("Coin-op laundry", "onsite"),
                       ("Washer and dryer in the building", "onsite"), ("No in-unit laundry, but laundry in building", "onsite"),
                       ("No laundry on site", "no"), ("W/D hookups", "no"), ("Hardwood floors", "unknown")):
        assert laundry({"title": "", "body": text}) == want, text
    assert laundry({"attrs": ["laundry in bldg"]}) == "onsite" and laundry({"attrs": ["no laundry on site"]}) == "no"
    l = run(title="2BR", body="Laundry on-site. Cats OK. " * 10)
    assert l["status"] == "match" and l["laundry"] == "onsite"


def test_square_feet():
    from bot.evaluate import square_feet
    for text, want in (("1455ft 2", 1455), ("1,250sf Top-Floor", 1250), ("approx 2,200 square feet, two levels", 2200), ("Square Feet: 1,292", 1292),
                       ("2,500 sq ft lot with an 850 sq ft flat", 850), ("rent $2,500", None), ("94110 sf", None), ("San Francisco (SF)", None)):
        assert square_feet(text) == want, text


def test_zillow_cards():
    from bot.email_alerts import make_listing, place_listing
    l = make_listing("● For rent New $6,495/mo 3 bd | 2 ba | -- sqft | Pets 2037 Castro St #22B, San Francisco, CA", "https://x/1", "Zillow")
    assert (l["title"], l["address"]) == ("2037 Castro St #22B", "2037 Castro St #22B, San Francisco, CA")
    place_listing(l, CFG["neighborhoods"], lambda a: (37.7480, -122.4330))
    assert l["neighborhood"] == "noe valley"
    assert make_listing("$5,000/mo 2 bd | 1 ba | 900 sqft 88 Noe St APT 4, San Francisco, CA", "https://x/2", "Zillow")["title"] == "88 Noe St APT 4"


def test_busy_craigslist_searches_are_split(monkeypatch):
    from bot import craigslist
    monkeypatch.setattr(craigslist, "PAUSE", 0)
    ads = list(range(4500, 10001, 10))
    monkeypatch.setattr(craigslist, "search_range", lambda s, c, lo, hi: [{"id": p} for p in ads if lo <= p <= hi][:300])
    assert {i["id"] for i in craigslist.search(None, CFG)} == set(ads)


def test_no_hole_between_castro_and_mission():
    from bot import neighborhoods as nh
    assert all(nh.from_coords(37.7600, -122.4430 + i * 0.0005, CFG["neighborhoods"]) for i in range(75))


def test_saved_email_listing_is_read_again():
    from bot.email_alerts import make_listing, reread
    text = "\u25cf For rent New $6,495/mo 3 bd | 2 ba | -- sqft | Pets 2037 Castro St #22B, San Francisco, CA"
    old = {"id": "zillow:old", "title": "-- sqft | Pets 2037 Castro St #22B", "address": "", "neighborhood": "castro", "price": 6495,
           "body": text, "url": "https://x/1", "source": "Zillow", "from_email": True, "first_seen": "2026-12-19T20:06-08:00"}
    new = reread(old, CFG["neighborhoods"], lambda a: (37.7480, -122.4330))
    assert new["id"] == make_listing(text, "https://x/other", "Zillow")["id"]  # so the next email matches it
    assert (new["title"], new["neighborhood"], new["first_seen"]) == ("2037 Castro St #22B", "noe valley", old["first_seen"])


def test_japantown_and_nopa_stop_at_western_addition():
    from bot import neighborhoods as nh
    where = lambda lat, lon: nh.from_coords(lat, lon, CFG["neighborhoods"])
    assert where(37.7855, -122.4300) == "japantown" and where(37.7764, -122.4346) == "nopa" and where(37.7776, -122.4414) == "nopa"
    for lat, lon in ((37.78317, -122.432681), (37.785616, -122.424743), (37.78348, -122.421355), (37.779364, -122.433529)):
        assert where(lat, lon) in ("western addition", None)  # 1475 Fillmore, 1333 Gough, 851 Van Ness, 1395 Golden Gate


def test_hayes_valley_and_its_blocked_neighbors():
    from bot import neighborhoods as nh
    unwanted = CFG["exclude_neighborhoods"]
    area = lambda lat, lon, label="hayes valley": nh.blocked({"lat": lat, "lon": lon, "area_text": label}, CFG["neighborhoods"], unwanted)
    for lat, lon in ((37.7767, -122.4243), (37.7765, -122.4229), (37.7745, -122.4262)):  # Hayes & Octavia, Hayes & Gough, Page & Laguna
        assert area(lat, lon) is None and nh.from_coords(lat, lon, CFG["neighborhoods"]) in ("hayes valley", "lower haight")
    # Labeled Hayes Valley, but really somewhere else.
    assert area(37.7793, -122.4193) == "civic center"   # City Hall
    assert nh.from_coords(37.7815, -122.4290, CFG["neighborhoods"]) == "western addition"   # Turk & Webster
    assert area(37.7730, -122.4170) == "soma"


def test_broker_listing_is_dropped_once_pending():
    from bot.live import page_gone
    page = "<title>429 Arkansas St, San Francisco, CA - 3 Beds | 2 Baths (%s) - SF1 | RESFAR</title>"
    assert not page_gone(200, "MLSListings", page % "Active")
    assert page_gone(200, "MLSListings", page % "PendingDoNotShow") and page_gone(200, "MLSListings", page % "Closed")


def test_managers_that_only_allow_their_listings_page(monkeypatch):
    from datetime import datetime, timedelta
    from bot import live, managers
    card = """<div class="js-listing-item"><a href="/listings/detail/%s"></a><span class="js-listing-address">1 Noe St, San Francisco, CA</span>
      <h2 class="js-listing-title">Flat</h2><div class="js-listing-blurb-rent">$6,000</div><span class="js-listing-blurb-bed-bath">%s</span>
      <p>Square Feet: 900</p><p>Laundry in unit. Pet Policy: Cats allowed</p></div>"""
    opened = []
    monkeypatch.setattr(managers, "_get", lambda s, url, **kw: opened.append(url) or card % ("a", "2 bd / 1 ba") + card % ("shop", ""))
    monkeypatch.setattr(managers, "geocode", lambda s, a: (37.7665, -122.4320))
    total, items = managers.appfolio(None, CFG, {}, "X", "x")
    assert opened == ["https://x.appfolio.com/listings"] and total == 2 and len(items) == 1
    l = evaluate(items[0], CFG, {})
    assert (l["status"], l["sqft"], l["cats"], l["neighborhood"]) == ("top", 900, "yes", "duboce triangle")

    now = datetime.fromisoformat("2026-12-21T12:00-08:00")
    old = {"id": "a", "source": "X", "url": "https://x.appfolio.com/listings/detail/a", "first_seen": "2026-12-20T12:00-08:00", "last_seen": "2026-12-21T09:00-08:00"}
    assert live.find_gone([old], now, None, {"X": "2026-12-21T11:00-08:00"}) == {"a": "no longer on the manager's site"}
    assert live.find_gone([old], now, None, {"X": "2026-12-21T09:00-08:00"}) == {}  # their site has been failing since


def test_parking_yes_no_or_not_stated():
    from bot.evaluate import parking, restate_parking
    for text, want in (("Garage parking available for $250", "yes"), ("*** No garage parking available; Street parking only. ***", "no"),
                       ("GARAGE PARKING NOT AVAILABLE, STREET PARKING ONLY", "no"), ("No parking included", "no"), ("Parking\nStreet\nPets", "no"), ("Parking\nNo\nPets", "no"),
                       ("Motorcycle Parking", "unknown"), ("Sunny flat", "unknown"), ("On-Site Parking", "yes"), ("Covered Gated Parking Available", "yes"),
                       ("Off-street parking", "yes"), ("No parking included, but a garage spot can be rented", "yes"), ("Leased parking available nearby", "unknown")):
        assert parking({"title": "", "body": text}) == want, text
    assert parking({"title": "78 Buchanan/Parking/W+D"}) == "yes"
    assert parking({"attrs": ["no parking"]}) == "no" and parking({"attrs": ["attached garage"]}) == "yes"
    for old, text, want in (("no", "Sunny flat", "unknown"), ("yes", "Sunny flat", "yes"), ("yes", "No garage parking available", "no")):
        l = {"title": "", "body": text, "parking": old}
        restate_parking(l)
        assert l["parking"] == want


def test_known_ads_are_refreshed(monkeypatch):
    from bot import craigslist
    monkeypatch.setattr(craigslist, "geocode", lambda s, a: (37.7532, -122.4242) if "Fair Oaks" in a else (None, None))
    page = """<span class="price">$5,495</span><span class="housing">/ 2br - 900ft</span><div id="map" data-latitude="37.7509" data-longitude="-122.4153"></div>
      <div class="mapaddress">216 Fair Oaks Street</div><p class="attrgroup"><span>2BR / 2Ba</span><span>w/d in unit</span><span>cats are OK - purrr</span><span>attached garage</span><span>900ft2</span></p>
      <section id="postingbody">Lovely flat</section>"""
    l = {"id": "cl:1", "source": "Craigslist", "title": "2 BR cottage", "price": 5695, "laundry": "unknown", "cats": "unknown", "neighborhood": "noe valley", "body": "old", "lat": 37.7509, "lon": -122.4153}
    craigslist.refresh(None, l, page, ["noe valley"])
    assert (l["price"], l["laundry"], l["cats"], l["parking"], l["baths"], l["sqft"]) == (5495, "yes", "yes", "yes", 2.0, 900)
    assert (l["lat"], l["approx"]) == (37.7532, False)  # the zip-code pin was replaced by the address
    craigslist.refresh(None, l, "<p>blocked</p>", ["noe valley"])
    assert l["price"] == 5495  # an odd page changes nothing
    rough = {"title": "Loft", "address": "", "lat": 37.7621, "lon": -122.3971}
    craigslist.place_pin(None, rough, ["potrero hill"])
    assert rough["approx"] and rough["lat"] == 37.7621


def test_landlord_page_prices():
    from bot.live import page_price
    assert page_price("RentSFNow", "<nav>$1,000 /month</nav><b>Apply Now</b><i>$5,995</i><i>/month</i>") == 5995
    assert page_price("MLSListings", "8 Octavia St #706 listed at $7,000. (RESFAR)") == 7000
    assert page_price("RentSFNow", "nothing") is None


def test_exact_pin_beats_a_wrong_label():
    from bot.neighborhoods import settle
    W = ["mission", "noe valley", "potrero hill"]
    far = {"neighborhood": "potrero hill", "lat": 37.7527, "lon": -122.4216}
    settle(far, W); assert far["neighborhood"] == "mission"
    out = {"neighborhood": "mission", "lat": 37.7250, "lon": -122.3950}
    settle(out, W); assert out["neighborhood"] is None
    rough = {"neighborhood": "potrero hill", "lat": 37.7527, "lon": -122.4216, "approx": True}
    settle(rough, W); assert rough["neighborhood"] == "potrero hill"


def test_email_place_names():
    from bot.email_alerts import make_listing, place_listing
    l = make_listing("$6,295 251 San Jose Avenue, San Francisco View Listing", "https://z/1", "Zumper")
    assert (l["title"], l["price"]) == ("251 San Jose Avenue", 6295)
    assert make_listing("$6,250 2 Beds | 1 Bath 9-11 Castro St, San Francisco View Listing", "https://z/1", "Zumper")["address"].startswith("9-11 Castro St")
    b = make_listing("$5,946 2 Beds | 2 Baths Potrero 1010, San Francisco View Listing", "https://z/2", "Zumper")
    place_listing(b, ["potrero hill"], lambda a: (None, None), lambda n: (37.7672, -122.3967))
    assert b["title"] == "Potrero 1010" and b["neighborhood"] == "potrero hill" and b["lat"]


def test_wrongly_dropped_ads():
    from bot.evaluate import furnished, is_sublet
    from bot.neighborhoods import blocked, from_coords
    for text, want in (("Furnished Apartments", False), ("Furnished Units Available", False), ("Beautiful furnished apartment near the park", True), ("fully furnished", True)):
        assert furnished({"title": "", "body": text}) == want, text
    assert not is_sublet("Beautiful 2 Bedroom For Rent") and is_sublet("Room for rent in Noe")
    here = {"lat": 37.7725, "lon": -122.4147, "area_text": "Duboce Triangle / Mission", "title": "3BR"}
    assert blocked(here, ["mission"], ["soma"]) == "soma" and blocked({**here, "approx": True}, ["mission"], ["soma"]) is None
    assert from_coords(37.78317, -122.422562, ["western addition"]) == "western addition"  # 950 Franklin


def test_address_from_the_ad_text(monkeypatch):
    from bot import craigslist
    monkeypatch.setattr(craigslist, "geocode", lambda s, a: (37.777, -122.4193) if a.startswith("150 Van Ness Ave") else (None, None))
    l = {"title": "AMAZING 2 BEDROOM", "body": "977 Sq.Ft\nAddress:\n150 Van Ness Ave San Francisco, CA 94102", "address": "", "lat": 37.7813, "lon": -122.4167}
    craigslist.place_pin(None, l, ["hayes valley"])
    assert l["lat"] == 37.777 and not l["approx"]


def test_same_unit_after_a_price_cut():
    from bot.evaluate import same_unit
    from bot.managers import embedded_map
    a = {"source": "Progressive", "price": 6145, "beds": 2, "address": "1301 Fulton Street, #201", "title": "Spacious and Light Filled NOPA 2br/1Ba Condo with Laundry"}
    b = {"source": "Craigslist", "price": 6395, "beds": 2, "address": "1301 Fulton St. near Divisadero", "title": "Spacious and Light Filled NOPA 2br/1Ba Condo - PROGRESSIVE"}
    assert same_unit(b, [a]) is a
    assert same_unit({**b, "title": "Garden level two bedroom with a yard"}, [a]) is None
    assert same_unit({**b, "price": 7500}, [a]) is None
    assert embedded_map('src="https://www.google.com/maps/embed/v1/place?key=x&amp;q=37.7664119,-122.41561819999998"') == (37.766412, -122.415618)


def test_gmail_connection_is_retried(monkeypatch):
    import imaplib
    import pytest
    from bot import email_alerts
    calls = []

    def flaky(*a):
        calls.append(1)
        if len(calls) < 3:
            raise TimeoutError("timed out")
        return ["ok"]
    monkeypatch.setattr(email_alerts, "_read_inbox", flaky)
    assert email_alerts.collect("u", "p", log=lambda *_: None, wait=0) == ["ok"]

    def refused(*a):
        calls.append(1)
        raise imaplib.IMAP4.error("bad login")
    calls.clear()
    monkeypatch.setattr(email_alerts, "_read_inbox", refused)
    with pytest.raises(imaplib.IMAP4.error):
        email_alerts.collect("u", "p", log=lambda *_: None, wait=0)
    assert len(calls) == 1


def test_price_change_out_of_range_does_not_stop_the_run(tmp_path, monkeypatch):
    import json
    from bot import main as m
    stamp = m.datetime.now(m.ZoneInfo("America/Los_Angeles")).isoformat(timespec="minutes")
    old = {"id": "zumper:1", "source": "Zumper", "url": "https://example.com", "title": "1100 Gough St", "price": 4500,
           "beds": 2, "baths": 1.0, "address": "", "lat": None, "lon": None, "neighborhood": "western addition",
           "body": "", "images": [], "from_email": True, "first_seen": stamp, "laundry": "unknown", "cats": "unknown",
           "parking": "unknown", "furnished": False, "sublet": False, "scam_score": 0, "scam_reasons": [], "sqft": None}
    monkeypatch.setattr(m, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(m, "LISTINGS", tmp_path / "listings.json")
    m.save_json(m.LISTINGS, {"listings": [old]})
    m.save_json(m.STATE, {"seen": {"zumper:1": {"at": stamp}}, "fingerprints": {}})
    monkeypatch.setattr(m.email_alerts, "reread", lambda l, *a: l)
    monkeypatch.setattr(m.craigslist, "collect", lambda *a: [])
    monkeypatch.setattr(m.managers, "collect", lambda *a: [])
    monkeypatch.setattr(m.live, "find_gone", lambda *a: {})
    monkeypatch.setattr(m.photos, "Image", None)
    monkeypatch.setattr(m.email_alerts, "collect", lambda *a, **k: [{**old, "price": 4400}])
    assert m.main(["--force"]) == 0
    assert json.loads(m.LISTINGS.read_text())["listings"] == []
