import yaml
from pathlib import Path
from bot.evaluate import evaluate

CFG = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text())
BASE = dict(id="t", source="Craigslist", url="https://x", price=6400, beds=2, baths=1,
            neighborhood="noe valley", attrs=[], image_count=8, address="24th near Castro", lat=37.75, lon=-122.43)


def run(**kw):
    return evaluate({**BASE, **kw}, CFG, {})


def test_good_listing_is_top():
    l = run(title="Sunny 2BR flat", body="Quiet rear unit with in-unit washer/dryer, dishwasher, garage parking. Cats OK. " * 3,
            attrs=["cats are ok - purrr", "w/d in unit"])
    assert l["status"] == "top", l
    assert l["parking"] == "yes" and l["dishwasher"] and l["sunny"] and l["quiet"]


def test_overseas_wire_scam_hidden():
    l = run(title="2BR Noe Valley", price=2500, attrs=["w/d in unit", "cats are ok - purrr"],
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
    assert run(title="2BR", body="laundry in building. no pets. " * 10)["status"] == "excluded"
    assert run(title="2BR", price=10200, body="x " * 50)["exclude_reason"] == "over $10,000"


def test_not_false_positives():
    l = run(title="Unfurnished 2BR", body="In-unit W/D. Cats OK. Great for roommates. Short Term Leases Available too. " * 3)
    assert l["status"] == "top", l.get("exclude_reason")


def test_bmr_not_called_scam():
    l = run(title="2BR BMR unit", price=2360, body="Below market rate unit, income limits apply (80% AMI). W/D in unit, cats ok. " * 3)
    assert l["status"] != "suspicious"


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
    assert run(title="2BR", body="Amenities: Onsite Coin Operated Laundry. ", trusted=True, facts={"cats": "yes"})["exclude_reason"] == "no in-unit laundry"
    assert run(title="2BR", body="W/D in unit. Cats not allowed, Dogs allowed. " * 5)["exclude_reason"] == "no cats"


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
    l = email("$4,695 2 Beds | 1 Bath 312 Baker, San Francisco View Listing Call (866) 350-6591")
    assert (l["title"], l["neighborhood"], l["status"]) == ("312 Baker", "nopa", "confirm")
    assert email("$4,500 2 Beds | 2 Baths 4242 Irving Street, San Francisco View Listing")["exclude_reason"] == "outside neighborhoods"
    assert email("SPECIALS $6,180 to $6,445 2 Beds | 2 Baths Avalon at Mission Bay View Listing")["exclude_reason"] == "outside neighborhoods"
    assert email("$5,580 2 Beds | 2 Baths Somewhere, San Francisco Dishwasher Furnished + View Listing")["exclude_reason"] == "furnished"
    l = email("$5,611 Total Monthly Price 2 Beds | 2 Baths Astella, San Francisco View Listing")
    assert l["title"] == "Astella" and l["status"] == "confirm" and l["location_unknown"]
    assert l["id"] == email("$5,700 2 Beds | 2 Baths Astella, San Francisco View Listing")["id"]


def test_duboce_triangle():
    from bot import neighborhoods as nh
    w = CFG["neighborhoods"]
    assert nh.from_text("castro / duboce triangle", w) == "duboce triangle"
    assert nh.from_coords(37.7665, -122.4320, w) == "duboce triangle"  # Noe & 14th
    assert nh.from_coords(37.7609, -122.4350, w) == "castro"  # 18th & Castro
    assert nh.from_coords(37.7720, -122.4310, w) == "lower haight"  # Haight & Fillmore
