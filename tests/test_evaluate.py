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
    assert run(title="2BR", price=8200, body="x " * 50)["exclude_reason"] == "over $8,000"


def test_not_false_positives():
    l = run(title="Unfurnished 2BR", body="In-unit W/D. Cats OK. Great for roommates. Short Term Leases Available too. " * 3)
    assert l["status"] == "top", l.get("exclude_reason")


def test_bmr_not_called_scam():
    l = run(title="2BR BMR unit", price=2360, body="Below market rate unit, income limits apply (80% AMI). W/D in unit, cats ok. " * 3)
    assert l["status"] != "suspicious"
