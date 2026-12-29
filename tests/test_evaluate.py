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
    assert l["title"] == "Astella" and l["status"] == "confirm" and l["location_unknown"]  # shown, not dropped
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
    assert run(title="2BR", body=ok, price=3495)["exclude_reason"] == "under $3,500"
    assert run(title="2BR", body=ok, price=3500)["status"] == "top"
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
                       ("No laundry on site", "no"), ("W/D hookups", "unknown"), ("Near a laundromat", "no"), ("No more laundromat runs", "unknown"), ("Shared laundry room. Laundromat nearby", "onsite"), ("In-unit washer/dryer, near a laundromat", "yes"), ("Appliances: Dishwasher, washer/dryer, fridge", "yes"),
                       ("In Home Washer and Dryer", "yes"), ("in-unit full-size washer/dryer", "yes"), ("a laundry area located in the garage", "onsite"), ("Washer/Dryer: In Building", "onsite"), ("Dishwasher, dryer rack", "unknown"), ("Hardwood floors", "unknown")):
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
    monkeypatch.setattr(managers, "_get", lambda s, url, **kw: opened.append(url) or card % ("a", "2 bd / 1 ba") + (card % ("shop", "")).replace("Flat", "Retail space") + (card % ("nobeds", "")).replace("Flat", "1821 Irving"))
    monkeypatch.setattr(managers, "geocode", lambda s, a: (37.7665, -122.4320))
    total, items = managers.appfolio(None, CFG, {}, "X", "x")
    assert opened == ["https://x.appfolio.com/listings"] and total == 3 and [i["id"] for i in items] == ["af:x:a", "af:x:nobeds"]
    l = evaluate(items[0], CFG, {})
    assert (l["status"], l["sqft"], l["cats"], l["neighborhood"]) == ("top", 900, "yes", "duboce triangle")

    now = datetime.fromisoformat("2026-12-21T12:00-08:00")
    old = {"id": "a", "source": "X", "url": "https://x.appfolio.com/listings/detail/a", "first_seen": "2026-12-20T12:00-08:00", "last_seen": "2026-12-21T09:00-08:00"}
    assert live.find_gone([old], now, None, {"X": "2026-12-21T11:00-08:00"}) == {"a": "no longer on the manager's site"}
    assert live.find_gone([old], now, None, {"X": "2026-12-21T09:00-08:00"}) == {}  # their site has been failing since


def test_parking_yes_no_or_not_stated():
    from bot.evaluate import parking, restate
    for text, want in (("Garage parking available for $250", "yes"), ("*** No garage parking available; Street parking only. ***", "street"),
                       ("GARAGE PARKING NOT AVAILABLE, STREET PARKING ONLY", "street"), ("No parking included", "unknown"), ("Parking\nStreet\nPets", "street"), ("Parking\nNo\nPets", "no"),
                       ("Motorcycle Parking", "unknown"), ("Sunny flat", "unknown"), ("On-Site Parking", "yes"), ("Covered Gated Parking Available", "yes"),
                       ("Off-street parking", "yes"), ("No parking included, but a garage spot can be rented", "yes"), ("Leased parking available nearby", "unknown")):
        assert parking({"title": "", "body": text}) == want, text
    assert parking({"title": "78 Buchanan/Parking/W+D"}) == "yes"
    assert parking({"attrs": ["no parking"]}) == "no" and parking({"attrs": ["attached garage"]}) == "yes"
    for old, text, want in (("unknown", "Street parking only", "street"), ("no", "Street parking only", "street"), ("no", "Sunny flat", "no"), ("yes", "Sunny flat", "yes")):
        l = {"title": "", "body": text, "parking": old}
        restate(l)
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
    monkeypatch.setattr(m.email_alerts, "collect", lambda *a, **k: [{**old, "price": 3400}])
    assert m.main(["--force"]) == 0
    assert json.loads(m.LISTINGS.read_text())["listings"] == []


def test_unclear_or_contradicting_ads_are_not_a_no():
    from bot.evaluate import cats, is_sublet, parking
    for text, want in (("No dogs, cats ok", "yes"), ("No pets. Cats allowed with deposit", "unknown"), ("No pets", "no"), ("No cats or dogs", "no"),
                       ("Pets considered", "yes"), ("Pets: negotiable", "yes"), ("Cats not allowed, Dogs not allowed", "no"), ("No cats allowed", "no")):
        assert cats({"title": "", "body": text}) == want, text
    assert cats({"title": "", "body": "Sorry, no pets", "attrs": ["cats are ok - purrr"]}) == "unknown"
    assert parking({"title": "", "body": "Street parking only"}) == "street"
    assert parking({"title": "", "body": "", "attrs": ["street parking"]}) == "street"
    assert parking({"title": "", "body": "", "attrs": ["no parking"]}) == "no"
    assert not is_sublet("6-12 month lease") and is_sublet("available 3-6 months")


def test_building_price_ranges():
    from bot.email_alerts import make_listing
    from bot.main import in_range, newest_emails
    l = make_listing("$4,092 to $6,530 \u00b7 1 Bed | 1 Bath The Fitzgerald Total Monthly Price View Listing", "https://zumper.com/x", "Zumper")
    assert (l["price"], l["price_to"], l["title"]) == (4092, 6530, "The Fitzgerald")
    s = {"min_price": 4500, "max_price": 10000}
    assert in_range(l, s) and not in_range({"price": 4092}, s) and not in_range({"price": 11000, "price_to": 12000}, s)
    # Two units of one building in two emails: the pricier one still fits.
    got = newest_emails([{"id": "a", "price": 4781}, {"id": "a", "price": 4092}, {"id": "b", "price": 5695}, {"id": "b", "price": 5495}], 4500)
    assert got == [{"id": "a", "price": 4092, "price_to": 4781}, {"id": "b", "price": 5495}]


def test_facts_from_the_same_place_or_building():
    from bot.evaluate import share, share_by_building
    a = {"address": "642 Alvarado St", "title": "x", "beds": 2, "laundry": "unknown", "cats": "unknown", "parking": "unknown"}
    b = {"address": "642 Alvarado", "title": "y", "beds": 1, "laundry": "yes", "cats": "yes", "parking": "no"}
    c = dict(b, cats="no")
    share_by_building([a, b, c])
    assert a["likely"] == {"laundry": ["yes", "building", False], "parking": ["no", "building", False]} and a["laundry"] == "unknown"  # cats: they disagree
    share_by_building([a])
    assert a["likely"] == {}
    share(a, b, "Craigslist")
    share_by_building([a, c])
    assert a["likely"]["cats"] == ["yes", "Craigslist", False]


def test_second_look_leaves_far_away_ads_alone():
    from bot.main import second_look
    assert second_look("cl:1", {"why": "no laundry"}) and second_look("mls:1", {"skip": "doesn't fit"})
    assert not second_look("cl:1", {"skip": "outside neighborhoods"}) and not second_look("rsn:1", {"skip": "rented"}) and not second_look("zumper:1", {"why": "under $4,500"})


def test_edges_and_contradictions():
    from bot import neighborhoods as nh
    from bot.evaluate import laundry
    w = CFG["neighborhoods"]
    assert nh.from_coords(37.7895155, -122.4313517, w) == "lower pac heights"  # just north of Japantown
    assert nh.from_coords(37.7895155, -122.4313517, ["japantown"]) == "japantown"  # half a block outside the box
    assert nh.from_coords(37.769428, -122.403979, w) == "potrero hill"  # 1 Henry Adams
    assert nh.from_coords(37.790625, -122.427784, w) == "lower pac heights"  # a block past the edge still counts
    assert nh.from_coords(37.7934, -122.4179, w) is None  # Nob Hill
    assert nh.from_coords(37.775682, -122.455340, w) == "nopa"  # 2620 McAllister
    assert nh.from_coords(37.7785, -122.4205, w) is None  # Civic Center, next to Hayes Valley
    tick = ["no laundry on site"]
    assert laundry({"title": "", "body": "a convenient laundry area located in the garage", "attrs": tick}) == "onsite"
    assert laundry({"title": "", "body": "Coin laundry one block away, wash and fold laundry service", "attrs": tick}) == "no"
    assert laundry({"title": "", "body": "Coin laundry one block away"}) == "no"


def test_ads_labeled_as_another_area_are_checked_by_their_pin(monkeypatch):
    from bot import craigslist
    ads = [{"id": f"cl:{i}", "url": "u", "title": "Flat", "area_text": "nob hill"} for i in range(50)] + [{"id": "cl:x", "url": "u", "title": "Flat", "area_text": "castro"}]
    opened = []
    monkeypatch.setattr(craigslist, "search", lambda *a: ads)
    monkeypatch.setattr(craigslist, "PAUSE", 0)
    monkeypatch.setattr(craigslist, "fetch_details", lambda s, item, w: opened.append(item["id"]))
    seen = {}
    craigslist.collect(CFG, seen, log=lambda *_: None)
    assert opened[0] == "cl:x" and len(opened) == 1 + craigslist.FAR_CAP and not seen


def test_furnished_box_alone_is_worth_asking():
    from bot.evaluate import furnished
    assert furnished({"title": "4BR Victorian", "body": "Freshly painted", "attrs": ["furnished"]}) == "maybe"
    assert furnished({"title": "Flat", "body": "Furnishings included", "attrs": ["furnished"]}) is True
    assert furnished({"title": "Flat", "body": "Unfurnished", "attrs": ["furnished"]}) is False
    assert run(attrs=["furnished"])["status"] != "excluded"


def test_ad_that_replaces_its_email_stays_up(tmp_path, monkeypatch):
    import json
    from bot import live, main as m
    now = m.datetime.now(m.ZoneInfo("America/Los_Angeles"))
    stamp, before = now.isoformat(timespec="minutes"), (now - m.timedelta(days=1)).isoformat(timespec="minutes")
    mail = {"id": "zillow:1", "source": "Zillow", "url": "https://example.com", "title": "45 Ord Ct", "price": 5500, "beds": 1, "baths": 1.0,
            "address": "45 Ord Ct, San Francisco, CA", "lat": 37.7640, "lon": -122.4400, "neighborhood": "castro", "body": "", "images": [],
            "from_email": True, "first_seen": before, "last_seen": before, "laundry": "unknown", "cats": "yes", "parking": "unknown", "furnished": False,
            "sublet": False, "scam_score": 0, "scam_reasons": [], "sqft": 560}
    ad = {**{k: v for k, v in mail.items() if k not in ("from_email", "first_seen", "last_seen")}, "id": "cl:1", "source": "Craigslist", "attrs": ["w/d in unit"], "title": "Great 1BR"}
    monkeypatch.setattr(m, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(m, "LISTINGS", tmp_path / "listings.json")
    m.save_json(m.LISTINGS, {"listings": [mail]})
    m.save_json(m.STATE, {"seen": {"zillow:1": {"at": before}}, "fingerprints": {}})
    monkeypatch.setattr(m.email_alerts, "reread", lambda l, *a: l)
    monkeypatch.setattr(m.email_alerts, "collect", lambda *a, **k: [])
    monkeypatch.setattr(m.craigslist, "collect", lambda *a: [ad])
    monkeypatch.setattr(m.managers, "collect", lambda *a: [])
    monkeypatch.setattr(m.photos, "Image", None)
    assert m.main(["--force"]) == 0
    got = json.loads(m.LISTINGS.read_text())["listings"]
    assert [(l["id"], l["first_seen"]) for l in got] == [("cl:1", before)]
    monkeypatch.setattr(live, "_check_site", lambda *a: {})
    assert live.find_gone(got, now, stamp) == {}


def test_one_building_written_differently():
    from bot.evaluate import same_unit, share_by_building, where
    at = lambda **k: where(k)
    assert at(address="405-413 Laguna St #2B, San Francisco, CA") == ((405, 413, "laguna"), "2b")
    assert at(address="1010 16th St #S-402")[1] == "s402" and at(address="158A Clinton Park #158A")[0] == (158, 158, "clinton")
    assert at(title="Rhode Island Street - 1143-1145")[0] == (1143, 1145, "rhode")
    assert at(title="Potrero 1010")[0] == (1010, 1010, "16th") and at(title="2 bedroom + office")[0] is None and at(title="3 Large rooms")[0] is None
    assert [at(address=f"800 {s} St")[0][2] for s in ("Minnesota", "Carolina", "Bryant", "Broderick")] == ["minnesota", "carolina", "bryant", "broderick"]
    assert at(address="4138-26th St near Noe")[0] == (4138, 4138, "26th") and at(address="4116 - 17th Street")[0] == (4116, 4116, "17th")
    assert at(title="20 min to BART")[0] is None and at(title="10 minutes to downtown")[0] is None
    z = {"source": "Zillow", "price": 5495, "beds": 2, "title": "405-413 Laguna St #2B", "address": "405-413 Laguna St #2B, San Francisco, CA"}
    c = {"source": "Craigslist", "price": 5495, "beds": 2, "title": "EASY COMMUTE", "address": "409 Laguna St near Oak"}
    assert same_unit(z, [c]) is c and same_unit(z, [{**c, "beds": 1}]) is None and same_unit(z, [{**c, "address": "421 Laguna St"}]) is None
    h = {"source": "Zillow", "title": "1010 16th St #S-402", "address": "1010 16th St #S-402", "laundry": "unknown", "cats": "unknown", "parking": "unknown"}
    share_by_building([h])
    assert h["likely"]["laundry"] == ["yes", "building", False]


def test_neighborhoods_added_later():
    from bot import neighborhoods as nh
    w = CFG["neighborhoods"]
    for label, name in (("inner sunset / UCSF", "inner sunset"), ("bernal heights", "bernal heights"), ("lower pac hts", "lower pac heights"),
                        ("laurel hts / presidio", "laurel heights"), ("twin peaks / diamond hts", "diamond heights"), ("pacific heights", None), ("sunset / parkside", None)):
        assert nh.from_text(label, w) == name, label
    for lat, lon, name in ((37.7638, -122.4665, "inner sunset"), (37.7390, -122.4150, "bernal heights"), (37.7860, -122.4400, "lower pac heights"),
                           (37.7850, -122.4530, "laurel heights"), (37.7440, -122.4430, "diamond heights"), (37.7510, -122.4330, "noe valley"),
                           (37.7930, -122.4350, None), (37.7600, -122.4950, None)):  # Pacific Heights and the Outer Sunset stay out
        assert nh.from_coords(lat, lon, w) == name, name


def test_email_photos_skip_spacers_and_other_listings():
    from bot.email_alerts import parse_email_html
    card = lambda pic, price, place: f"""<table><tr><td>{pic}</td></tr><tr><td><img src="https://zillowstatic.com/s3/email-statics/images/dot.gif">
        <a href="https://click.mail.zillow.com/{price}">${price}/mo 2 bd | 1 ba {place}, San Francisco, CA</a></td></tr></table>"""
    a, b, c = parse_email_html("<html><body><div>" + card('<img src="https://photos.zillowstatic.com/fp/one.jpg">', "5,100", "12 Noe St") + card("", "5,200", "14 Noe St")
                               + card('<div style="background-image: url(https://photos.zillowstatic.com/fp/three.jpg)"></div>', "5,200", "16 Noe St") + "</div></body></html>", "Zillow")
    assert (a["images"], b["images"], c["images"]) == (["https://photos.zillowstatic.com/fp/one.jpg"], [], ["https://photos.zillowstatic.com/fp/three.jpg"])


def test_ambiguous_wording_is_never_turned_down():
    from bot.evaluate import cats, features, laundry, parking
    ad = lambda t, *attrs: {"title": "2BR", "body": t, "attrs": list(attrs)}
    for text, want in (("On-site laundry just a few blocks away from Dolores Park", "onsite"), ("laundry on premises, 2 blocks away from BART", "onsite"), ("Laundry: Shared", "onsite"),
                       ("No in-unit laundry, but coin-op downstairs", "onsite"), ("There is no laundry in the unit but there is one in the basement", "unknown"), ("No laundry in unit", "unknown"),
                       ("does not have laundry in unit; laundry in building", "onsite"), ("Stacked W&D", "yes"), ("W+D in unit", "yes"), ("Laundry available. Laundromat nearby", "unknown"),
                       ("Laundromat on the corner", "no"), ("Coin laundry one block away", "no"), ("Laundry nearby", "no"), ("No laundry", "no")):
        assert laundry(ad(text)) == want, text
    assert laundry(ad("Washer and dryer", "no laundry on site")) == "unknown" and laundry(ad("Sunny", "no laundry on site")) == "no"
    for text, want in (("No pets over 50 lbs", "unknown"), ("no pets fee", "unknown"), ("Sorry, no pets.", "no"), ("No pets, no smoking", "no")):
        assert cats(ad(text)) == want, text
    for text, want in (("Parking not included but available for $350/mo", "unknown"), ("No parking included", "unknown"), ("1 car parking", "yes"), ("Parking: 1 space", "yes"),
                       ("Parking can be rented for $250", "yes"), ("No parking", "no"), ("Street parking only", "street"), ("No parking available", "no")):
        assert parking(ad(text)) == want, text
    assert parking(ad("No parking included", "no parking")) == "no"
    for text in ("No Airbnb or subletting", "This is not a short-term rental", "Tenant may sublet with approval", "Deposit is 1-2 months rent", "Corporate housing welcome", "Subletting requires landlord approval"):
        assert not features(ad(text))["sublet"], text
    for text in ("Sublet until May", "3-6 month lease", "Short-term rental, fully equipped", "Room for rent"):
        assert features(ad(text))["sublet"], text
    assert not features(ad("Photos are of a similar furnished apartment."))["furnished"] and features(ad("Fully furnished with linens."))["furnished"]


def test_other_units_in_the_building_are_not_duplicates():
    from bot.evaluate import different_unit, same_unit
    a = {"source": "Craigslist", "price": 6590, "beds": 2, "title": "400 Duboce #219", "address": "400 Duboce Ave", "body": ""}
    assert different_unit(a, {**a, "title": "400 Duboce #412"}) and different_unit(a, {**a, "beds": 1}) and not different_unit(a, {**a, "title": "Sunny flat"})
    assert not different_unit(a, None) and same_unit({**a, "source": "Zumper", "title": "400 Duboce Ave", "sqft": 900}, [{**a, "sqft": 700}]) is None


def test_building_cards_without_beds():
    from bot.email_alerts import make_listing
    from bot.managers import find_building  # noqa: F401
    read = lambda t: make_listing(t, "http://x", "Zumper")
    l = read("$3,995 to $6,195 642 Alvarado, San Francisco View Listing Call")
    assert (l["title"], l["address"], l["price_to"]) == ("642 Alvarado", "642 Alvarado, San Francisco, CA", 6195)
    assert read("3D TOURS $4,247 to $4,950 Total Monthly Price One Henry Adams, San Francisco View Listing")["title"] == "One Henry Adams"
    assert read("$5,790 2 Beds 2 Baths View Listing")["address"] == ""


def test_bedrooms_from_the_title():
    from bot.craigslist import beds_in_title as b
    assert b("Updated Spacious 1BR/1BA") == 1 and b("Sunny 2 bedroom flat") == 2 and b("Large Studio, 1 bath") == 0 and b("$6600 / 1br - 1600ft") == 1


def test_location_is_checked_again_before_an_ad_is_turned_down(monkeypatch):
    from bot import craigslist as c
    w = CFG["neighborhoods"]
    monkeypatch.setattr(c, "geocode", lambda s, a: (37.788454, -122.440397) if a == "2038 Divisadero St., San Francisco, CA" else (None, None))
    ad = lambda **k: {"title": "Flat", "area_text": "pacific heights", "address": "", "approx": False, "lat": 37.79076, "lon": -122.426709, "neighborhood": None, **k}
    def look(**k):
        l = ad(**k)
        c.look_again(None, l, w)
        return l["neighborhood"], bool(l.get("location_unknown"))
    assert look(address="2038 Divisadero St. near California") == ("lower pac heights", False)  # pin left over from another ad
    assert look(address="2425 Buchanan St") == (None, False)
    assert look(approx=True, lat=None, lon=None) == (None, True) and look(approx=True, lat=38.07, lon=-122.15) == (None, False)
    assert look(approx=True, lat=None, lon=None, area_text="russian hill") == (None, False)


def test_buildings_that_rent_both_kinds():
    from bot.evaluate import furnished
    f = lambda t, *a: furnished({"title": t, "body": "", "attrs": list(a)})
    assert f("Furnished or Unfinished", "furnished") == "maybe" and f("Furnished Units Available", "furnished") == "maybe" and f("Furnished 2BR", "furnished") is True


def test_hotpads_emails_keep_their_name():
    from bot.email_alerts import _site_for
    assert _site_for("HotPads <alerts@mail.zillow.com>") == "HotPads"
    assert _site_for("Zillow <instant-updates@mail.zillow.com>") == "Zillow"


def test_building_shows_cheapest_home_in_range_per_bedroom_count():
    from bot import managers
    cfg = {"search": {**CFG["search"], "min_price": 3500, "max_price": 10000}}
    page = (r'x\"floorplans\":[{\"id\":\"1\",\"bathroomCount\":1,\"bedroomCount\":1},{\"id\":\"2\",\"bathroomCount\":2,\"bedroomCount\":2}],'
            r'\"y\":1,\"propertyUnits\":[{\"area\":650,\"floorPlanId\":\"1\",\"minPrice\":5000},{\"area\":600,\"floorPlanId\":\"1\",\"minPrice\":3000},'
            r'{\"area\":900,\"floorPlanId\":\"2\",\"minPrice\":7460},{\"area\":900,\"floorPlanId\":\"9\",\"minPrice\":1}]')
    units = managers.greystar_units(page)
    assert units == [(1, 1, 5000, 650), (1, 1, 3000, 600), (2, 2, 7460, 900)]
    one, two = managers._floors("Greystar", "gs:p_1", "https://x", "Alchemy", "200 Buchanan St", units, cfg)
    assert (one["price"], one["beds"], one["id"], two["price"]) == (5000, 1, "gs:p_1:1br", 7460)
    assert managers.greystar_units("no homes listed") == []


def test_from_prices_of_buildings():
    from bot.email_alerts import make_listing
    from bot.evaluate import reaches
    from bot.main import in_range
    a = make_listing("$3,985+/mo Studio to 2 beds The Madelon 2823 18th St, San Francisco, CA 94110 Contact View listing", "https://hotpads.com/a", "HotPads")
    assert (a["price"], a["beds_from"], a["beds"], a["price_from"], a["title"]) == (3985, 0, 2, True, "The Madelon, 2823 18th St")
    low = make_listing("$3,200+/mo Studio to 2 beds 12 Noe St, San Francisco, CA 94114 View listing", "https://hotpads.com/b", "HotPads")
    assert in_range(low, CFG["search"])
    assert run(**{**low, "neighborhood": "castro"})["status"] == "confirm"
    assert not reaches({"price": 1500, "price_from": True}, 3500) and not reaches({"price": 3200}, 3500)
    one = make_listing("$4,200 2 beds, 1 bath 14 Noe St, San Francisco, CA 94114", "https://hotpads.com/c", "HotPads")
    assert "price_from" not in one and "beds_from" not in one
    span = make_listing("$3,626 - $7,788 Studio - 3 Beds | 1 - 2 Baths 12 Noe St San Francisco, CA 94114 View Listing", "https://x", "Apartments.com")
    assert (span["price"], span["price_to"], span["beds"]) == (3626, 7788, 3) and "price_from" not in span


def test_real_hotpads_card_layout():
    from bot.email_alerts import parse_email_html
    def card(price, beds, name, photo):
        q = "?ref=savedSearch&nid=abc"
        return (f'<table><tr><td><a href="https://hotpads.com/{photo}/pad{q}"><img src="https://hotpads.com/photo/stream/{photo}.thumb{q}" width="1" height="1" alt="Rental property"></a></td>'
                f'<td><p>{price}/mo</p><p><img src="https://nodes3cdn.hotpads.com/static/media/total-price.png" width="14px" height="14px">Total price</p><p>{beds}</p><p>{name}</p>'
                f'<a href="https://hotpads.com/{photo}/pad{q}">View listing</a></td></tr></table>')
    html = "<html><body>" + card("$4,463+", "1 bed", "Vara 1600 15th St, San Francisco, CA 94103", "aa") + card("$6,095+", "Studio to 2 beds", "1320-1380 Lombard San Francisco, CA 94109", "bb") + "</body></html>"
    a, b = parse_email_html(html.replace("<p>Total price</p>", ""), "HotPads")
    assert (a["title"], a["images"], a["url"]) == ("Vara, 1600 15th St", ["https://hotpads.com/photo/stream/aa.medium"], "https://hotpads.com/aa/pad")
    assert (b["title"], b["price"], b["beds"], b["images"]) == ("1320-1380 Lombard", 6095, 2, ["https://hotpads.com/photo/stream/bb.medium"])


def test_hotpads_headings_are_not_listings_and_addresses_are_clean():
    from bot.email_alerts import make_listing, parse_email_html, place_listing
    card = '<table><tr><td><p>$3,800/mo</p><p>1 bed</p><p>3538 18th St</p><p>San Francisco, CA 94110</p><a href="https://hotpads.com/a/pad?nid=1">View listing</a></td></tr></table>'
    html = ('<html><body><div><p>New rentals that match your <a href="https://hotpads.com/s">saved search</a></p><p>San Francisco</p><p>$3500-$10000</p>'
            + card + '<a href="https://hotpads.com/all">See all homes</a></div></body></html>')
    one, = parse_email_html(html, "HotPads")
    assert (one["price"], one.get("price_to"), one["title"], one["url"]) == (3800, None, "3538 18th St", "https://hotpads.com/a/pad")

    def read(text):
        return make_listing(text + " Contact View listing", "https://hotpads.com/x", "HotPads")
    for text, title, address in (
            ("$4,984+/mo New! 1 to 3 beds The Landing 1395 22nd St, San Francisco, CA 94107", "The Landing, 1395 22nd St", "1395 22nd St, San Francisco, CA 94107"),
            ("$5,140+/mo 1 to 2 beds 500 Stanyan Street 500 Stanyan St, San Francisco, CA 94117", "500 Stanyan St", "500 Stanyan St, San Francisco, CA 94117"),
            ("$4,329+/mo Studio to 2 beds Potrero 1010 1010 16th St, San Francisco, CA 94107", "Potrero 1010, 1010 16th St", "1010 16th St, San Francisco, CA 94107"),
            ("$4,295/mo Studio to 3 beds 1369 Hyde San Francisco, CA 94109", "1369 Hyde", "1369 Hyde, San Francisco, CA 94109"),
            ("$5,000/mo 2 beds 12 Noe Street, #7 12 Noe St, San Francisco, CA 94114", "12 Noe Street, #7", "12 Noe St, San Francisco, CA 94114"),
            ("New rentals that match your saved search San Francisco $3500-$10000 $5,902+/mo New! 2 to 3 beds The Grid 1468 25th St, San Francisco, CA 94107", "The Grid, 1468 25th St", "1468 25th St, San Francisco, CA 94107")):
        l = read(text)
        assert (l["title"], l["address"], l.get("price_to")) == (title, address, None), text
    nowhere = lambda *a: (None, None)
    assert not place_listing(read("$4,395/mo 1 bed 4424 San Francisco, CA 94121"), ["castro"], nowhere)["location_unknown"]
    assert place_listing(read("$4,395/mo 1 bed 4424 San Francisco, CA 94114"), ["castro"], nowhere)["location_unknown"]


def test_location_misreads():
    from bot.email_alerts import is_banner, make_listing, place_listing
    from bot import neighborhoods as nh
    w = CFG["neighborhoods"]
    spots = {"700 Presidio, San Francisco, CA": (37.785321, -122.446339), "1212 Harrison St Seattle, WA 98109": (37.7709, -122.4098)}

    def read(text, site="Zumper"):
        return place_listing(make_listing(text, "https://x.com/a", site), w, lambda a: spots.get(a, (None, None)), lambda n: (None, None))
    l = read("$4,000 1 Bed | 1 Bath 096 (700 Presidio), San Francisco View Listing")
    assert (l["title"], l["neighborhood"]) == ("700 Presidio", "lower pac heights")
    l = read("$4,900 1 Bed | 1 Bath 700 Presidio, San Francisco View Listing")
    assert l["neighborhood"] == "lower pac heights"
    l = read("$3,626 - $7,788 Studio - 3 Beds | 1 - 2 Baths Highwater 1405 El Camino Real Redwood City, CA 94063 View Listing", "Apartments.com")
    assert l["neighborhood"] is None and not l["location_unknown"]
    assert read("$4,900 2 Beds | 2 Baths Avalon Dogpatch, San Francisco View Listing")["neighborhood"] == "potrero hill"
    # Without an address it is shown as "location not stated", and only once however many emails it is in.
    a, b = (place_listing(make_listing("$4,500 2 Beds | 1 Bath View Listing", f"https://x.com/{n}", "Zumper"), w, None, lambda n: (None, None)) for n in "ab")
    assert a["location_unknown"] and a["id"] == b["id"]
    c, d = (make_listing("$4,500 2 Beds | 1 Bath View Listing", "https://x.com/c", "Zumper", f"https://img.zumpercdn.com/{n}/1280x960?w=756") for n in (111, 222))
    assert c["id"] != d["id"]  # different photos: different homes
    assert is_banner("Check out these move-in ready places starting at $4,200 Explore new places in San Francisco that fit your moving timeline.")
    assert not is_banner("Check out these homes $4,295/mo Studio to 3 beds 1369 Hyde San Francisco, CA 94109")
    near = {"lat": 37.788066, "lon": -122.424817, "neighborhood": nh.from_coords(37.788066, -122.424817, w)}  # 1677 Bush
    assert near["neighborhood"] and nh.just_outside(near)


def test_cards_with_the_name_apart_from_the_price():
    from bot.email_alerts import parse_email_html
    def card(price, name):
        return f'<table><tr><td><h3>{name}, San Francisco</h3></td></tr><tr><td><div><p>{price}</p><p>2 Beds | 1 Bath</p><a href="https://z.com/{price[1:]}">View Listing</a></div></td></tr></table>'
    got = parse_email_html("<body>" + card("$4,500", "123 Noe St") + card("$5,100", "77 Fair Oaks St") + "</body>", "Zumper")
    assert len(got) == 2 and "123 Noe" in got[0]["body"] and "77 Fair Oaks" not in got[0]["body"]


def test_laundry_cats_parking_wording():
    from bot.evaluate import cats, laundry, parking
    ad = lambda body, *attrs: {"title": "Flat", "body": body, "attrs": list(attrs)}
    assert laundry(ad("Shared laundry room. The unit also comes with its own dedicated Washer and Dryer.")) == "yes"
    assert laundry(ad("Laundry: on-site washer/dryer")) == "onsite"
    assert cats(ad("Pet Fees: $0 Pets:  No View: Panoramic")) == "no"
    assert cats(ad("Pets: No dogs, cats considered")) != "no"
    assert parking(ad("There is ample street parking. Sorry no pets. Garage available.", "street parking")) == "yes"
    assert parking(ad("No garage parking available; Street parking only.")) == "street"
    assert parking(ad("Amenities: parking, laundry on site")) == "yes"
    assert parking(ad("Laundry \u2022 Garage \u2022 Storage \u2022 Motorcycle Parking", "no parking")) == "unknown"
    assert parking(ad("No parking. Lovely flat.", "no parking")) == "no"


def test_more_wording_from_real_ads():
    from bot.evaluate import is_sublet, laundry, parking
    ad = lambda body, *attrs: {"title": "Flat", "body": body, "attrs": list(attrs)}
    assert parking(ad("PARKING (Subcompact Only): $400/month MOTORCYCLE: $300/month", "no parking")) == "yes"
    assert laundry(ad("Oven Range - Electric, Dryer, Washer")) == "yes"
    assert laundry(ad("Laundry In Closet")) == "yes"
    assert laundry(ad("Separate coin-free laundry off the garage")) == "onsite"
    assert not is_sublet("Short-term rentals and commercial re-rental arrangements are not permitted.")
    assert is_sublet("Short-term rental, 3 months only. Pets are not allowed.")


def test_address_the_map_does_not_know_is_kept(monkeypatch):
    from bot import managers
    monkeypatch.setattr(managers, "geocode", lambda s, a: (None, None))
    item = managers._item("X", "x:1", "u", address="12 New Ln, San Francisco, CA")
    assert managers.locate(None, item, CFG) and item["location_unknown"]
    assert not managers.locate(None, managers._item("X", "x:1", "u", address="12 New Ln, San Francisco, CA"), CFG, "Marina")
