"""Read a listing's features, apply the requirements, rank it, and score scam risk.

Every listing ends up with a status:
  top         meets every requirement, priced at or under ideal_price -> instant alert
  match       meets every requirement
  confirm     wanted, but laundry or cat policy isn't stated -> check before applying
  suspicious  scam / AI-generated signals -> dashboard "Suspicious" tab only
  excluded    fails a hard requirement (reason recorded, not shown)
"""
import hashlib
import re


def _has(pattern, text):
    return re.search(pattern, text, re.I) is not None


# ---------- features ----------

IN_UNIT = r"(w/?d|washer\s*(/|&|and)\s*dryer|laundry)\s*(is\s*)?(in[\s-]*unit|inside the unit|in the unit|in apartment|in[\s-]*suite)|in[\s-]*unit\s*(w/?d|washer|laundry)|private (laundry|washer)"
SHARED_LAUNDRY = r"laundry (in|on) (bldg|building|site|premises)|shared laundry|coin[\s-]*(op|operated)? laundry|laundromat|w/d hookups|no laundry"


def laundry(listing):
    attrs = " | ".join(listing.get("attrs", []))
    text = listing.get("title", "") + "\n" + listing.get("body", "")
    if listing.get("from_saved_search"):
        return "yes"  # the site's saved-search filter already requires it
    if "w/d in unit" in attrs or _has(IN_UNIT, text):
        return "yes"
    if _has(r"laundry in bldg|laundry on site|w/d hookups|no laundry", attrs) or _has(SHARED_LAUNDRY, text):
        return "no"
    return "unknown"


def cats(listing):
    attrs = " | ".join(listing.get("attrs", []))
    text = listing.get("title", "") + "\n" + listing.get("body", "")
    if listing.get("from_saved_search"):
        return "yes"
    if _has(r"no (pets|cats|animals)|pets? (are )?not (allowed|permitted|accepted)|no pet policy|dogs only", text):
        return "no"
    if "cats are ok" in attrs or _has(r"cats? (ok|okay|allowed|welcome|friendly|considered)|pet[\s-]*friendly|pets? (ok|okay|allowed|welcome|considered)|cat[\s-]*friendly", text):
        return "yes"
    return "unknown"


def parking(listing):
    attrs = " | ".join(listing.get("attrs", []))
    text = listing.get("title", "") + "\n" + listing.get("body", "")
    if _has(r"attached garage|detached garage|carport|off-street parking|valet parking", attrs):
        return "yes"
    if _has(r"(garage|deeded|assigned|private|secured|off[\s-]*street|tandem|independent) parking|parking (space|spot|included|available)|1[\s-]*car garage|\bgarage\b", text) and not _has(r"no parking|parking not (included|available)", text):
        return "yes"
    return "no"


SUBLET = (
    r"\bsub[\s-]*(let|lease|letting|leasing)\b"
    r"|short[\s-]*term (rental|stay|sublet|housing|only)"
    r"|(month[\s-]*to[\s-]*month|short[\s-]*term) only"
    r"|temporary (housing|rental)|corporate (housing|rental)"
    r"|room (for rent|available)|private room|roommate (wanted|needed)|looking for (a )?roommate"
    r"|\bshared (apartment|house|flat)\b|\b\d\s*[-\u2013]\s*\d+\s*mo(nth)?s?\b"
)


def furnished(listing):
    attrs = " | ".join(listing.get("attrs", []))
    title, body = listing.get("title", ""), listing.get("body", "")
    if _has(r"(^| \| )furnished( \||$)", attrs):
        return True
    if _has(r"unfurnished|furnished or unfurnished|optional(ly)? furnished|can be furnished", title + " " + body):
        return False
    return _has(r"furnished", title) or _has(r"(fully|beautifully|completely|newly|tastefully) furnished|comes furnished|furnished (apartment|unit|flat|home|rental)", body)


def features(listing):
    text = listing.get("title", "") + "\n" + listing.get("body", "")
    return {
        "laundry": laundry(listing),
        "cats": cats(listing),
        "parking": parking(listing),
        "dishwasher": _has(r"dish\s*washer|\bdw\b", text),
        "sunny": _has(r"sunny|sun[\s-]*(filled|drenched|lit)|light[\s-]*(filled|flooded)|natural light|tons of light|abundant light|bright|south[\s-]*facing|west[\s-]*facing|skylights?|top floor|penthouse", text),
        "quiet": _has(r"\bquiet\b|rear (unit|of the building)|back of (the )?building|faces? (the )?(back|rear|garden|yard|courtyard)|garden[\s-]*facing|courtyard[\s-]*facing|not street[\s-]*facing|peaceful|tranquil", text),
        "noisy": _has(r"street[\s-]*facing|faces? (the )?street|above (a |the )?(bar|restaurant|cafe|store|shop)|busy (street|corner)|on (market|mission|valencia|divisadero|haight|castro|24th|church|fillmore|geary|van ness|cesar chavez|potrero) st(reet)?\b", text) and not _has(r"not street[\s-]*facing", text),
        "furnished": furnished(listing),
        "sublet": _has(SUBLET, text) or _has(r"rent period: (daily|weekly)", " | ".join(listing.get("attrs", []))),
    }


# ---------- scam / AI-generated signals ----------

SCAM_PATTERNS = [
    (5, r"western union|money ?gram|wire (the )?(money|funds|deposit|transfer)|gift ?cards?|bitcoin|crypto|cashier'?s check", "asks for wire/gift card/crypto payment"),
    (4, r"(i am|i'm|we are|we're) (currently )?(out of (the )?(country|state|town)|overseas|abroad|away)|missionary|mission trip|deployed|relocated (for|due to) work|transferred (to|for) (a )?(new )?(job|work)", "owner claims to be away/overseas"),
    (5, r"keys? (will be|can be|are) (mailed|shipped|sent|delivered)|mail (you )?the keys|(can'?t|cannot|unable to) (show|meet)|drive by (only|the (property|outside))|view (it )?from (the )?outside", "can't show the unit / will mail keys"),
    (4, r"deposit (before|prior to) (viewing|showing|seeing)|pay (the )?(deposit|first month).{0,40}(before|to hold|to reserve)|holding (fee|deposit) (via|through) (zelle|venmo|cash ?app|paypal)", "deposit before viewing"),
    (3, r"airbnb (will|to) (handle|process|hold)|through airbnb|via airbnb|zillow (will|to) (handle|hold)|ebay|escrow (service|agent)", "fake third-party 'escrow' payment"),
    (3, r"(text|email|contact) me (only )?(at|on)\s*\S*@|\b[a-z0-9._%+-]+@(gmail|yahoo|outlook|hotmail|aol|icloud)\.com\b", "pushes you to a personal email off-platform"),
    (2, r"god bless|honest (and|&) (god[\s-]*fearing|trustworthy)|tenant who will (take|treat) (good |great )?care|my late (husband|wife|mother|father)", "classic scam phrasing"),
    (2, r"\bfill out (the|this) (application|form) (at|on|via)\s*(https?://|www\.|bit\.ly)|bit\.ly|tinyurl|forms\.gle", "sends you to an outside form/short link"),
]

AI_PHRASES = [
    r"nestled", r"boasts?", r"vibrant", r"embrace", r"elevate", r"oasis", r"sanctuary",
    r"seamless(ly)?", r"meticulously", r"unparalleled", r"exquisite", r"tapestry",
    r"look no further", r"don'?t miss (out|this)", r"perfect blend", r"perfect balance",
    r"discover (the|your)", r"experience (the|urban|modern|luxury)", r"welcome (to|home to) your",
    r"dream home", r"modern living", r"urban living", r"effortless(ly)?",
    r"whether you'?re", r"in the heart of", r"thoughtfully (designed|curated)",
    r"bathed in", r"retreat", r"haven", r"stunning", r"immerse", r"delve",
    r"awaits", r"unwind", r"elevated living", r"truly (a )?(gem|unique)", r"rare opportunity",
]
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def scam_check(listing, cfg):
    text = (listing.get("title", "") + "\n" + listing.get("body", "")).lower()
    score, reasons = 0, []

    for pts, pat, why in SCAM_PATTERNS:
        if re.search(pat, text, re.I):
            score += pts
            reasons.append(why)

    price, beds = listing.get("price"), listing.get("beds") or 2
    bmr = re.search(r"\bbmr\b|below[\s-]*market[\s-]*rate|income[\s-]*(restricted|limits?|qualif)|\b\d{2,3}% (of )?ami\b|area median income|affordable housing", text, re.I)
    listing["income_restricted"] = bool(bmr)
    if price and not bmr:
        # SF 2BRs in these neighborhoods rarely list below ~$3,500.
        floor_hard = 1400 * beds
        floor_soft = 1750 * beds
        if price < floor_hard:
            score += 5
            reasons.append(f"price ${price:,} is far below market for {beds}BR")
        elif price < floor_soft:
            score += 3
            reasons.append(f"price ${price:,} is unusually low for {beds}BR")

    ai_hits = sorted({p for p in AI_PHRASES if re.search(r"\b" + p, text, re.I)})
    emojis = len(EMOJI.findall(listing.get("body", "")))
    if len(ai_hits) >= 6:
        score += 5
        reasons.append(f"reads AI-generated ({len(ai_hits)} stock phrases)")
    elif len(ai_hits) >= 4:
        score += 3
        reasons.append(f"reads AI-generated ({len(ai_hits)} stock phrases)")
    elif len(ai_hits) >= 2:
        score += 1
    if emojis >= 8:
        score += 1
        reasons.append("emoji-heavy")

    if not listing.get("from_saved_search"):
        if listing.get("image_count") == 0:
            score += 2
            reasons.append("no photos")
        if len(listing.get("body", "")) < 150:
            score += 1
            reasons.append("very short description")
        if not listing.get("address") and listing.get("lat") is None:
            score += 1
            reasons.append("no address or map location")

    listing["ai_phrases"] = len(ai_hits)
    return score, reasons


def body_fingerprint(listing):
    words = re.sub(r"[^a-z0-9 ]", " ", (listing.get("body") or "").lower()).split()
    if len(words) < 25:
        return None
    return hashlib.sha1(" ".join(words[:200]).encode()).hexdigest()[:16]


# ---------- requirements + ranking ----------

def evaluate(listing, cfg, fingerprints):
    s = cfg["search"]
    f = features(listing)
    listing.update(f)
    score, reasons = scam_check(listing, cfg)

    # The same description reposted at a different price or place is a common scam.
    fp = body_fingerprint(listing)
    listing["fingerprint"] = fp
    if fp and fp in fingerprints:
        prev = fingerprints[fp]
        if prev.get("price") != listing.get("price") or prev.get("neighborhood") != listing.get("neighborhood"):
            score += 4
            reasons.append(f"same text posted before at ${prev.get('price') or '?'} in {prev.get('neighborhood') or '?'}")
        else:
            listing["duplicate_of"] = prev.get("id")

    listing["scam_score"] = score
    listing["scam_reasons"] = reasons

    def exclude(why):
        listing["status"] = "excluded"
        listing["exclude_reason"] = why
        return listing

    if listing.get("duplicate_of"):
        return exclude("repost of a listing already found")
    price = listing.get("price")
    if price is None:
        return exclude("no price")
    if price > s["max_price"]:
        return exclude(f"over ${s['max_price']:,}")
    if listing.get("beds") is not None and listing["beds"] < s["min_bedrooms"]:
        return exclude("too few bedrooms")
    if listing.get("baths") is not None and listing["baths"] < s["min_bathrooms"]:
        return exclude("too few bathrooms")
    if not listing.get("neighborhood") and not listing.get("from_saved_search"):
        return exclude("outside neighborhoods")
    if s.get("exclude_furnished") and f["furnished"]:
        return exclude("furnished")
    if s.get("exclude_sublets") and f["sublet"]:
        return exclude("sublet / short-term / room")
    if s.get("require_in_unit_laundry") and f["laundry"] == "no":
        return exclude("no in-unit laundry")
    if s.get("require_cats_ok") and f["cats"] == "no":
        return exclude("no cats")

    if score >= cfg["scam_filter"]["hide_at_score"]:
        listing["status"] = "suspicious"
    elif f["laundry"] == "unknown" or f["cats"] == "unknown":
        listing["status"] = "confirm"
    elif price <= s["ideal_price"]:
        listing["status"] = "top"
    else:
        listing["status"] = "match"

    listing["rank"] = rank(listing, cfg)
    return listing


def rank(listing, cfg):
    """Higher is better. Used to order the dashboard and the digest."""
    s = cfg["search"]
    lo, hi = s["sweet_spot"]
    p = listing["price"]
    r = 50
    if p <= hi:
        r += 20
    else:  # between ideal and max: fades out
        r += 20 * max(0.0, (s["max_price"] - p) / max(1, s["max_price"] - hi)) - 10
    if p < lo:
        r += 5
    r += 12 if listing.get("parking") == "yes" else 0
    r += 8 if listing.get("dishwasher") else 0
    r += 8 if listing.get("sunny") else 0
    r += 8 if listing.get("quiet") else 0
    r -= 10 if listing.get("noisy") else 0
    r -= 12 if listing.get("laundry") == "unknown" else 0
    r -= 12 if listing.get("cats") == "unknown" else 0
    r -= 3 * listing.get("scam_score", 0)
    if (listing.get("beds") or 0) >= 3:
        r += 4
    if (listing.get("baths") or 0) >= 2:
        r += 4
    return round(r, 1)
