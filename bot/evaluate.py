"""Read a listing's features, apply the requirements, rank it, and score scam risk.

Every listing ends up with a status:
  top         meets every requirement, priced at or under ideal_price
  match       meets every requirement
  confirm     wanted, but laundry, cats, baths or location isn't stated -> check before applying
  suspicious  scam / AI-generated signals -> dashboard "Suspicious" tab only
  excluded    fails a hard requirement (reason recorded, not shown)
"""
import hashlib
import re

from . import neighborhoods as nh


def _has(pattern, text):
    return re.search(pattern, text, re.I) is not None


# ---------- features ----------

IN_UNIT = r"(w/?d|washer\s*(/|&|and)\s*dryer|laundry)\s*(is\s*)?(in[\s-]*unit|inside the unit|in the unit|in apartment|in[\s-]*suite)|in[\s-]*unit\s*(w/?d|washer|laundry)|private (laundry|washer)|washer\s*/\s*dryer:\s*in unit"
IN_UNIT += r"|in[\s-]*(unit|home|suite)\s+((?!dishwasher|shared|on)[\w-]+\s+)?(w/?d\b|washer|laundry)|(washer|dryer|w/d)\s*(is |are )?(located )?(in|inside) (the |your )?(unit|home|apartment|flat|condo)\b|laundry (room|closet) in (the |your )?(unit|apartment|flat|condo)"
IN_UNIT += r"|(its|your|their) own ([\w-]+ ){0,2}(w/d\b|washer|laundry)|\bdedicated (w/d\b|washer)|laundry in closet"
# Ads that simply list a washer and dryer mean the unit's own: Craigslist's tick box agreed every time this was checked.
LISTED = r"(?<!dish)(?<!dish )\bwashers?\b[\s,/&+]*(and\s+)?\bdryers?\b|\bdryers?\b[\s,/&+]*(and\s+)?\bwashers?\b|\bw/d\b"
ONSITE = r"(laundry|w/?d|washers?\s*(/|&|and)\s*dryers?)\s*(is |are )?(located )?(in|on)[\s-]*(the )?(bldg|building|site|premises|garage|basement)|(shared|communal|community|common[\s-]*area|on[\s-]*site)[\s,-]*(on[\s-]*site |coin[\s-]*(op\.?|operated)? ?)?(laundry|washer)|coin[\s-]*(op\.?|operated)?[\s-]*laundry|laundry (room|facilit)"
ONSITE += r"|(laundry|w/?d|washers?\s*(/|&|and)\s*dryers?)\s*[:\-]\s*(located )?(in|on)[\s-]*(the )?(bldg|building|site|premises|garage|basement)|laundry off the garage|laundry (area|room)? ?(is )?located in the (garage|basement|building)|(shared|communal|coin[\s-]*op\w*)\s+(w/?d\b|washer|dryer)"
NO_LAUNDRY = r"no laundry|no (washer|w/d)\b"
LAUNDRY_ELSEWHERE = r"laundry[^.\n]{0,25}\b(blocks?|away|nearby|near by|across|around the corner|down the street)\b"
# "On-site laundry just a few blocks from the park" is laundry in the building.
IN_BUILDING = r"\b(on[\s-]*site|shared|communal|common[\s-]*area|in[\s-]*building)\s+(coin[\s-]*(op\w*)?\s*)?(laundry|washer|w/d)|(laundry|w/d|washers?\s*(/|&|and)\s*dryers?)\s*:?\s*(is |are )?(located )?((in|on)[\s-]*(the )?(bldg|building|site|premises|garage|basement)|shared|common|downstairs)\b|coin[\s-]*op\w*\s*(is |are )?(downstairs|in the (garage|basement|building))"
NOT_IN_UNIT = r"\b(no|not|without|isn't|doesn't)( have)?( an?y?)? (in[\s-]*unit (laundry|w/?d|washer(\s*(/|&|and)\s*dryer)?)|(laundry|w/?d|washer(\s*(/|&|and)\s*dryer)?) (is )?(in|inside)[\s-]*(the |your )?(unit|apartment))"
HOOKUPS = r"(w/?d|washer\s*(/|&|and)\s*dryer|laundry)\s*hook[\s-]*ups?"


def laundry(listing):
    if listing.get("facts", {}).get("laundry"):
        return listing["facts"]["laundry"]  # stated in a field on the manager's site
    attrs = " | ".join(listing.get("attrs", []))
    text = listing.get("title", "") + "\n" + listing.get("body", "")
    text = re.sub(r"\bw\s?[&+]\s?d\b", "w/d", text.replace("\u2019", "'"), flags=re.I)
    not_in_unit = _has(NOT_IN_UNIT, text)
    text = re.sub(NOT_IN_UNIT + "|" + HOOKUPS, " ", text, flags=re.I)  # says nothing about the building: worth asking
    if "w/d in unit" in attrs or _has(IN_UNIT, text):
        return "yes"
    if _has(IN_BUILDING, re.sub(r"\bno laundry\b[^.\n]*", " ", text, flags=re.I)):
        return "onsite"
    outside = _has(LAUNDRY_ELSEWHERE + r"|(?<!no )(?<!no more )laundromat", text)  # laundry outside the building is no laundry
    text = re.sub(LAUNDRY_ELSEWHERE, " ", text, flags=re.I)
    if _has(NO_LAUNDRY, attrs):
        # Some posters tick "no laundry on site" and then describe the laundry room.
        if _has(NO_LAUNDRY, text):
            return "no"
        return "onsite" if _has(ONSITE, text) else "unknown" if _has(LISTED, text) else "no"
    if _has(r"laundry in bldg|laundry on site", attrs) or _has(ONSITE, re.sub(r"no laundry\b[^.\n]*", " ", text, flags=re.I)):
        return "onsite"
    if _has(NO_LAUNDRY, text):
        return "no"
    if _has(LISTED, text):
        return "unknown" if not_in_unit else "yes"
    # A laundromat nearby doesn't cancel out some other mention of laundry in the ad.
    return "no" if outside and not _has(r"\blaundry\b|\bwashers?\b|\bdryers?\b", text) else "unknown"


_SF_UNIT = r"(?:sq\.?\s*-?\s*f(?:ee|oo)?t\b|sqft\b|sf\b|square\s*-?\s*f(?:ee|oo)t|ft\s?2\b|ft²)"


def square_feet(text):
    """The unit's size from an ad's text, or None. Skips lots, yards and the like."""
    text = text or ""
    for m in re.finditer(r"(?<![\d,.$])(\d{1,2},\d{3}|\d{3,4})\s*\+?\s*" + _SF_UNIT + r"(?=(.{0,40}))", text, re.I | re.S):
        n = int(m.group(1).replace(",", ""))
        if 300 <= n <= 6000 and not _has(r"^[\s.,]*(of )?(private |shared |outdoor |back ?|front ?)?(lot|yard|garden|deck|patio|garage|roof|building|gym|storage|commercial|retail)\b", m.group(2)):
            return n
    m = re.search(r"square\s*(?:feet|footage)\s*:?\s*(\d{1,2},\d{3}|\d{3,4})\b", text, re.I)
    n = int(m.group(1).replace(",", "")) if m else 0
    return n if 300 <= n <= 6000 else None


def cats(listing):
    if listing.get("facts", {}).get("cats"):
        return listing["facts"]["cats"]
    attrs = " | ".join(listing.get("attrs", []))
    text = listing.get("title", "") + "\n" + listing.get("body", "")
    said_no = _has(r"no (pets|cats|animals)\b(?! (over|above|larger|bigger|fees?|deposit|rent)\b)|pets? (are )?not (allowed|permitted|accepted)|cats? (are )?not (allowed|permitted|accepted)|no pet policy|dogs only|\bpets?( allowed| policy)?\s*:\s*(no|none|not allowed)\b(?!\s*(dogs|large|limit|fee|deposit|breed|restrict))", text)
    cat_ok = "cats are ok" in attrs or _has(r"(?<!no )\bcats?:? *(are |is )?(ok|okay|allowed|welcome|friendly|considered|negotiable)|cat[\s-]*friendly|cats? only", text)
    if said_no:
        return "unknown" if cat_ok else "no"  # the ad contradicts itself, or bars other pets: ask
    if cat_ok or _has(r"pet[\s-]*friendly|pets?:? *(are |is )?(ok|okay|allowed|welcome|considered|negotiable)", text):
        return "yes"
    return "unknown"


NO_PARKING = (
    r"\bno (garage |on[\s-]*site |off[\s-]*street |dedicated |assigned |reserved |deeded )?parking( (is )?(included|available|provided|spot|space))?"
    r"|(garage |on[\s-]*site )?parking (is |are )?not (included|available|provided|offered)"
    r"|(?<!off-)(?<!off )street parking( only)?|parking:?\s*\n?\s*(no|none|street)\b"
)
PARKING = (
    r"(garage|deeded|assigned|private|secured|gated|covered|off[\s-]*street|on[\s-]*site|tandem|independent|reserved?) parking"
    r"|parking (is )?(space|spot|included|available|garage)|\b(\d|one|two)[\s-]*car (garage|parking|driveway)|parking:?\s*(1|one|2|two|yes)\b|parking (can be |is |are )?(rented|for rent|for \$)|(free|driveway) parking|\bgarage\b|\bcarport\b"
)


NOT_INCLUDED = r"\bno (\w+ )?parking (is )?included|parking (is |are )?not included"  # may still be for rent: ask


def parking_in(attrs, text):
    """"yes", "street" (street only), "no" or "unknown" when the ad doesn't say."""
    if _has(r"attached garage|detached garage|carport|off-street parking|valet parking", attrs):
        return "yes"
    # Take out the "no" phrases first, so "no garage parking available" isn't read as a yes.
    rest = re.sub(NO_PARKING + r"|(motorcycle|bike|bicycle|scooter) parking|parking[^.\n]{0,20}nearby", " ", text, flags=re.I)
    none = _has(r"no parking|street parking", attrs)
    # A bare "Garage" among the amenities doesn't outweigh the ad's own "no parking" field.
    if _has(r"\bgarage (is |also )?available|amenities:[^\n]*\bparking\b|parking( \([^)\n]*\))?:?\s*\$\s?[1-9]", rest) or _has(PARKING.replace(r"|\bgarage\b", "") if none else PARKING, rest) or _has(r"\bparking\b", rest.split("\n")[0]):
        return "yes"
    if _has(r"street parking", attrs) or _has(r"(?<!off-)(?<!off )street parking|parking:?\s*\n?\s*street\b", text):
        return "street"
    if none and _has(r"\bgarage\s*[•|,\n]|(leased|paid|monthly|rental) parking (is )?(available|nearby)", rest + "\n") and not _has(r"\bno parking", text):
        return "unknown"  # the "no parking" box is ticked but the ad lists a garage: ask
    if none or _has(NO_PARKING, re.sub(NOT_INCLUDED, " ", text, flags=re.I)):
        return "no"
    return "unknown"


def parking(listing):
    return parking_in(" | ".join(listing.get("attrs", [])), listing.get("title", "") + "\n" + listing.get("body", ""))


def restate(listing):
    """Read a saved listing's text again after a change to the rules above. Only fills in
    what was unclear: a clear answer may have come from a field that isn't saved."""
    for field, read in (("laundry", laundry), ("cats", cats), ("parking", parking)):
        said = read(listing)
        if listing.get(field) in (None, "unknown") or (field == "parking" and listing[field] == "no" and said == "street"):
            listing[field] = said


# ---------- filling in what an ad leaves out ----------

UNCLEAR = ("laundry", "cats", "parking")


def share(listing, other, why, same_home=False):
    """Note what another ad says about something this one leaves out. It is kept apart from
    the listing's own facts and shown as "likely", or as a fact when it is the same home."""
    for f in UNCLEAR:
        if listing.get(f, "unknown") == "unknown" and other.get(f, "unknown") != "unknown":
            listing.setdefault("likely", {})[f] = [other[f], why, same_home]


# What the larger buildings' own pages and listings say, for emails that say nothing.
# Checked December 2026. (number, start of the street name) -> facts
KNOWN_BUILDINGS = {
    (325, "octavia"): {"laundry": "yes", "cats": "yes", "parking": "yes"},   # Avalon Hayes Valley
    (1010, "16th"): {"laundry": "yes", "cats": "yes", "parking": "yes"},     # Potrero 1010
    (1301, "16th"): {"laundry": "yes", "cats": "yes"},                       # Alta Potrero
    (1699, "market"): {"laundry": "yes", "cats": "yes", "parking": "yes"},   # Ansel / The Rise
    (2175, "market"): {"laundry": "yes", "cats": "yes", "parking": "yes"},
    (2100, "market"): {"laundry": "yes"},
    (2095, "bryant"): {"laundry": "yes", "cats": "yes", "parking": "yes"},   # The Fitzgerald
    (1, "henry"): {"laundry": "yes", "cats": "yes", "parking": "yes"},       # One Henry Adams
    (200, "buchanan"): {"laundry": "yes", "cats": "yes", "parking": "yes"},  # Alchemy
    (800, "indiana"): {"laundry": "yes", "cats": "yes", "parking": "yes"},   # Avalon Dogpatch
    (971, "eddy"): {"laundry": "yes", "cats": "yes", "parking": "yes"},      # Konrad on the Park
    (2235, "3rd"): {"laundry": "yes", "cats": "yes", "parking": "yes"},      # Brick + Iron Lofts
    (1468, "25th"): {"laundry": "onsite", "cats": "yes", "parking": "yes"},  # The Grid
    (2000, "post"): {"laundry": "onsite", "cats": "yes", "parking": "yes"},
    (2823, "18th"): {"laundry": "yes", "cats": "yes", "parking": "yes"},     # The Madelon ("pet friendly")
    (1600, "15th"): {"laundry": "yes", "cats": "yes", "parking": "yes"},     # Vara ("pet friendly")
    (1395, "22nd"): {"laundry": "yes", "cats": "yes"},                       # The Landing ("pet friendly")
    (8, "locksley"): {"laundry": "onsite", "parking": "yes"},                # Sunset Towers: some homes have their own
    (8, "octavia"): {"laundry": "yes"},                                      # condos: pets and parking vary
}


def share_by_building(listings):
    """Places at the same street address usually have the same laundry, pet and parking rules."""
    listings = [(l, where(l)[0]) for l in listings]
    for l, at in listings:
        for f in UNCLEAR:
            likely = l.get("likely", {})
            if not at or l.get(f, "unknown") != "unknown" or (f in likely and likely[f][1] != "building"):
                continue
            likely.pop(f, None)
            said = {o[f] for o, there in listings if o is not l and o.get(f, "unknown") != "unknown" and same_address(at, there)}
            said = said or {facts[f] for (n, street), facts in KNOWN_BUILDINGS.items() if f in facts and same_address(at, (n, n, street))}
            if len(said) == 1:
                l.setdefault("likely", {})[f] = [said.pop(), "building", False]


SUBLET = (
    r"\bsub[\s-]*(let|lease|letting|leasing)\b"
    r"|short[\s-]*term (rental|stay|sublet|housing|only)"
    r"|(month[\s-]*to[\s-]*month|short[\s-]*term) only"
    r"|temporary (housing|rental)|corporate (housing|rental)(?! (is |are )?(ok|okay|welcome|considered))"
    r"|(?<!laundry )(?<!storage )(?<!bike )(?<!package )\broom (for rent|available)|private (bed)?room (to rent|in (a|an|my|our|the)? ?(\w+ )?(shared|house|home|apartment|flat|condo))|roommate (wanted|needed|replacement)|looking for (a )?roommate"
    r"|\bshared (apartment|house|flat)\b|\b\d\s*[-\u2013]\s*\d\s*mo(nth)?s?\b (lease|term|stay|rental|min|max|only)|\b(lease|term|stay|rent(al|ed)?|available)( is| of| for)?:? \d\s*[-\u2013]\s*\d\s*mo(nth)?s?\b(?! free)"  # "3-6 months", not "6-12 month lease"
)


# House rules like "Subletting is strictly prohibited" don't make it a sublet.
_SUB = r"(sub[\s-]*(lets?|leases?|letting|leasing)|short[\s-]*term (rentals?|stays?|sublets?|leases?))"
SUBLET_RULE = (
    rf"\b(no|not|never|cannot|can't|without)\b[^.\n]{{0,40}}?{_SUB}(\s*(or|and|/|,)\s*{_SUB})*"
    rf"|\b{_SUB}(\s*(or|and|/|,)\s*{_SUB})*\s+(is |are )?(strictly |absolutely )?(not (allowed|permitted|accepted)|prohibited|forbidden)"
    rf"|\b{_SUB}[^.\n]{{0,90}}\b(not (be )?(allowed|permitted|accepted)|prohibited|forbidden)"
    rf"|\b(may|can) {_SUB}|\b{_SUB}[^.\n]{{0,40}}(approval|consent|permission)"
    rf"|(come across|encounter) (a |any )?{_SUB}(\s*(or|and|/)\s*{_SUB})*"
)


def is_sublet(text):
    return _has(SUBLET, re.sub(SUBLET_RULE, " ", text, flags=re.I))


def furnished(listing):
    attrs = " | ".join(listing.get("attrs", []))
    title, body = listing.get("title", ""), listing.get("body", "")
    if _has(r"\bblueground\b", title + " " + body):
        return True  # Blueground only rents furnished places
    if _has(r"unfurnished|furnished or unfurnished|optional(ly)? furnished|can be furnished", title + " " + body):
        return False
    if _has(r"(^| \| )furnished( \||$)", attrs):
        if _has(r"furnished (units?|apartments?|homes?|options?) (are |also )?available|furnished or unf|furnished (is )?optional|furnished option", title + " " + body):
            return "maybe"  # the building rents both kinds
        # The box is sometimes ticked by mistake: with no word of it in the ad, show it and ask.
        return True if _has(r"\bfurnish(ed|ings?)\b|\bfurniture", title + " " + body) else "maybe"
    if listing.get("from_email") and _has(r"\bfurnished\b", body):
        return True  # listed among the amenities
    # "Photos are of a similar furnished unit" describes the pictures.
    body = re.sub(r"[^.\n]*\b(photos?|pictures?|pics?|images?|staged|staging|virtual(ly)?|model|similar)\b[^.\n]*", " ", body, flags=re.I)
    return _has(r"furnished", title) or _has(r"(fully|beautifully|completely|newly|tastefully) furnished|comes furnished|furnished (apartment|unit|flat|home|rental)\b(?! available)", body)


def features(listing):
    text = listing.get("title", "") + "\n" + listing.get("body", "")
    return {
        "laundry": laundry(listing),
        "sqft": square_feet(" | ".join(listing.get("attrs", []))) or square_feet(text),
        "cats": cats(listing),
        "parking": parking(listing),
        "dishwasher": _has(r"dish\s*washer|\bdw\b", text),
        "sunny": _has(r"sunny|sun[\s-]*(filled|drenched|lit)|light[\s-]*(filled|flooded)|natural light|tons of light|abundant light|bright|south[\s-]*facing|west[\s-]*facing|skylights?|top floor|penthouse", text),
        "quiet": _has(r"\bquiet\b|rear (unit|of the building)|back of (the )?building|faces? (the )?(back|rear|garden|yard|courtyard)|garden[\s-]*facing|courtyard[\s-]*facing|not street[\s-]*facing|peaceful|tranquil", text),
        "noisy": _has(r"street[\s-]*facing|faces? (the )?street|above (a |the )?(bar|restaurant|cafe|store|shop)|busy (street|corner)|on (market|mission|valencia|divisadero|haight|castro|24th|church|fillmore|geary|van ness|cesar chavez|potrero) st(reet)?\b", text) and not _has(r"not street[\s-]*facing", text),
        "furnished": furnished(listing),
        "sublet": is_sublet(text) or (
            # Posters sometimes pick "weekly" by mistake on a normal monthly rent.
            (listing.get("price") or 0) < 3000 and _has(r"rent period: (daily|weekly)", " | ".join(listing.get("attrs", [])))),
    }


# ---------- scam / AI-generated signals ----------

SCAM_PATTERNS = [
    (5, r"western union|money ?gram|wire (the )?(money|funds|deposit|transfer)|gift ?cards?|bitcoin|crypto|cashier'?s check", "asks for wire/gift card/crypto payment"),
    (4, r"(i am|i'm|we are|we're) (currently )?(out of (the )?(country|state|town)|overseas|abroad|away)|missionary|mission trip|deployed|relocated (for|due to) work|transferred (to|for) (a )?(new )?(job|work)", "owner claims to be away/overseas"),
    (5, r"keys? (will be|can be|are) (mailed|shipped|sent|delivered)|mail (you )?the keys|(can'?t|cannot|unable to) (show|meet)|drive by (only|the (property|outside))|view (it )?from (the )?outside", "can't show the unit / will mail keys"),
    (4, r"deposit (before|prior to) (viewing|showing|seeing)|pay (the )?(deposit|first month).{0,40}(before|to hold|to reserve)|holding (fee|deposit) (via|through) (zelle|venmo|cash ?app|paypal)", "deposit before viewing"),
    (3, r"airbnb (will|to) (handle|process|hold)|through airbnb|via airbnb|zillow (will|to) (handle|hold)|ebay|escrow (service|agent)", "fake third-party 'escrow' payment"),
    (3, r"(text|email|contact) me (only )?(at|on)\s*\S*@|\b[a-z0-9._%+-]+@(gmail|yahoo|outlook|hotmail|aol|icloud)\.com\b", "pushes you to a personal email off-platform"),
    (4, r"whats ?app|telegram( app)?\b|signal app", "wants to talk on WhatsApp/Telegram"),
    (4, r"(full )?name:?.{0,80}(occupation|marital status|reason for (moving|leaving)).{0,200}(move[\s-]*in date|how (soon|long)|phone)", "asks for personal details up front"),
    (4, r"(social security|ssn|photo of your (id|license)|copy of your (id|license)).{0,60}(before|prior|to (schedule|view|hold|reserve))", "asks for ID or SSN before a viewing"),
    (4, r"(application|background|screening|viewing|showing) fee.{0,40}(before|prior to) (the |a |any )?(view|show|tour|see)", "fee before a viewing"),
    (3, r"refundable (application|viewing|holding|showing) fee|(zelle|venmo|cash ?app|paypal|apple pay).{0,40}(deposit|hold|reserve|secure)|(deposit|hold|reserve|secure).{0,40}(zelle|venmo|cash ?app|paypal|apple pay)", "deposit through a payment app"),
    (3, r"[a-z0-9._]+\s*[\(\[]\s*at\s*[\)\]]\s*[a-z]+|\b(gmail|yahoo|outlook|hotmail)\s*(\(dot\)|\[dot\]| dot )\s*com|\b(two|three|four|five|six|seven|eight|nine)[\s-]+(one|two|three|four|five|six|seven|eight|nine|zero|oh)[\s-]+(one|two|three|four|five|six|seven|eight|nine|zero|oh)[\s-]+(one|two|three|four|five|six|seven|eight|nine|zero|oh)\b", "contact details disguised from filters"),
    (3, r"rent[\s-]*to[\s-]*own|no (credit|background) check", "rent-to-own / no-credit-check bait"),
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
    if listing.get("trusted"):  # on the property manager's own website
        listing["ai_phrases"] = 0
        return score, reasons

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

        typical = (cfg.get("market") or {}).get(beds)
        if typical and price < 0.6 * typical and price >= floor_soft:
            score += 3
            reasons.append(f"${price:,} is far below the ${typical:,} typical for {beds}BR here")
        elif typical and price < 0.7 * typical and price >= floor_soft:
            score += 1
            reasons.append(f"${price:,} is below the ${typical:,} typical for {beds}BR here")

    pin = nh.pin_problem(listing.get("lat"), listing.get("lon"), listing.get("neighborhood"))
    if pin:
        score += 3
        reasons.append(pin)
    if listing.get("copied_photos"):
        score += listing["copied_photos"][0]
        reasons.append(listing["copied_photos"][1])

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

    if not listing.get("from_email"):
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
    f = features(listing)
    listing.update(f)
    score, reasons = scam_check(listing, cfg)

    # The same description reposted at a different price or place is a common scam.
    fp = body_fingerprint(listing)
    listing["fingerprint"] = fp
    if fp and fp in fingerprints and fingerprints[fp].get("id") != listing["id"]:
        prev = fingerprints[fp]
        if listing.get("trusted"):
            pass  # managers reuse a building's description across units
        elif prev.get("neighborhood") == listing.get("neighborhood") and prev.get("price") != listing.get("price"):
            score += 1  # usually two units in one building
        elif prev.get("neighborhood") != listing.get("neighborhood"):
            score += 4
            reasons.append(f"same text posted before at ${prev.get('price') or '?'} in {prev.get('neighborhood') or '?'}")
        else:
            listing["duplicate_of"] = prev.get("id")

    listing["scam_score"] = score
    listing["scam_reasons"] = reasons
    switch_off(listing, cfg)
    return decide(listing, cfg)


def switch_off(listing, cfg):
    """Ignore the scam score when the filter is turned off in config.yaml."""
    if not cfg["scam_filter"].get("enabled", True):
        listing["scam_score"], listing["scam_reasons"] = 0, []


def recheck(listing, cfg):
    """Apply changed settings or scam rules to a listing that was kept earlier."""
    score, reasons = scam_check(listing, cfg)
    old = listing.get("scam_reasons") or []
    listing["scam_reasons"] = reasons + [r for r in old if r.startswith("same text") and r not in reasons]
    listing["scam_score"] = max(score, listing.get("scam_score", 0))
    if listing.get("sqft") is None:
        listing["sqft"] = square_feet(listing.get("title", "") + "\n" + listing.get("body", ""))
    switch_off(listing, cfg)
    return decide(listing, cfg)


def reaches(listing, floor):
    """True when the rent, or any part of a building's range, is at least the minimum. A building
    "from $3,200" has dearer homes too, so it counts when it starts within 30% of the minimum."""
    price = listing["price"]
    return (listing.get("price_to") or price) >= floor or bool(listing.get("price_from") and price >= 0.7 * floor)


def decide(listing, cfg):
    """Status and rank, from the features and scam score already on the listing."""
    s, f, score = cfg["search"], listing, listing["scam_score"]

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
    if not reaches(listing, s.get("min_price", 0)):
        return exclude(f"under ${s['min_price']:,}")
    if listing.get("beds") is not None and listing["beds"] < s["min_bedrooms"]:
        return exclude("too few bedrooms")
    if listing.get("baths") is not None and listing["baths"] < s["min_bathrooms"]:
        return exclude("too few bathrooms")
    nh.settle(listing, cfg["neighborhoods"])
    listing["near"] = nh.just_outside(listing)
    area = nh.blocked(listing, cfg["neighborhoods"], cfg.get("exclude_neighborhoods") or [])
    if area:
        return exclude(f"in {area}")
    if not listing.get("neighborhood") and not listing.get("location_unknown"):
        return exclude("outside neighborhoods")
    if s.get("exclude_furnished") and f["furnished"] is True:
        return exclude("furnished")
    if s.get("exclude_sublets") and f["sublet"]:
        return exclude("sublet / short-term / room")
    if s.get("require_laundry") and f["laundry"] == "no":
        return exclude("no laundry")
    if not s.get("allow_onsite_laundry") and f["laundry"] == "onsite":
        return exclude("no in-unit laundry")
    if s.get("require_cats_ok") and f["cats"] == "no":
        return exclude("no cats")

    if score >= cfg["scam_filter"]["hide_at_score"]:
        listing["status"] = "suspicious"
    elif f["laundry"] == "unknown" or f["cats"] == "unknown" or listing.get("location_unknown") or listing.get("baths") is None:
        listing["status"] = "confirm"
    elif price <= s["ideal_price"] and f["laundry"] == "yes" and f["cats"] == "yes":
        listing["status"] = "top"
    else:
        listing["status"] = "match"

    listing["rank"] = rank(listing, cfg)
    return listing


def rank(listing, cfg):
    """Higher is better. Breaks ties on the dashboard."""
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
    r -= 8 if listing.get("laundry") == "onsite" else 0
    r -= 12 if listing.get("cats") == "unknown" else 0
    r -= 30 if listing.get("cats") == "no" else 0
    r -= 8 if listing.get("beds") == 1 else 0
    r -= 12 if listing.get("location_unknown") else 0
    r -= 3 * listing.get("scam_score", 0)
    if (listing.get("beds") or 0) >= 3:
        r += 4
    if (listing.get("baths") or 0) >= 2:
        r += 4
    return round(r, 1)


# ---------- the same unit on two sites ----------

NOT_A_STREET = r"(bed(room)?s?|bath(room)?s?|bds?|brs?|ba|sq|sqft|square|units?|months?|mos?|cars?|mins?|minutes?|blocks?|feet|foot|story|stories|weeks?|days?|years?|yrs?|large|big|huge|private|full|new|open|levels?|decks?|parking|miles?|hours?|and|for|the)\b"


def where(listing):
    """((lowest number, highest number, street name), unit number) from the address or title.
    Sites write one building differently: "409 Laguna St", "405-413 Laguna St", "158A Clinton Park"."""
    title = listing.get("title") or ""
    for text in (listing.get("address"), nh.BUILDINGS.get(title.lower().strip()), title):
        text = text or ""
        m = re.search(r"\b(\d{1,5})[a-z]?(?:\s*[-\u2013]\s*(\d{1,5})[a-z]?)?[\s-]+(\d+(?:st|nd|rd|th)\b|[a-z]{3,})", text, re.I)
        # "Rhode Island Street - 1143-1145"
        back = re.match(r"([a-z]{3,})[a-z ]*\s-\s(\d{1,5})(?:\s*-\s*(\d{1,5}))?$", text.strip(), re.I)
        if back:
            low, high, street = back.group(2), back.group(3), back.group(1)
        elif m and not re.match(NOT_A_STREET, m.group(3), re.I) and (len(m.group(1)) > 1 or text is not title):
            low, high, street = m.groups()
        else:
            continue
        low, high = int(low), int(high or low)
        if not low <= high <= low + 60:
            high = low
        u = re.search(r"(?:#|\bunit\b\s*|\bapt\b\.?\s*)\s*#?([a-z]?-?\d+[a-z]?|[a-z])\b", text, re.I)
        return (low, high, street.lower()), (u.group(1).lower().replace("-", "").lstrip("0") if u else None)
    return None, None


def same_address(a, b):
    return bool(a and b) and a[2] == b[2] and a[0] <= b[1] and b[0] <= a[1]


def unit_of(l):
    """The unit number an ad gives in its address, title or opening lines."""
    unit = where(l)[1]
    if not unit:
        m = re.search(r"(?<!\w)#\s?([a-z]?-?\d+[a-z]?|[a-z])\b|\b(?:unit|apt\.?) #?([a-z]?-?\d+[a-z]?)\b", (l.get("title") or "") + "\n" + (l.get("body") or "")[:250], re.I)
        unit = m and (m.group(1) or m.group(2)).lower().replace("-", "").lstrip("0")
    return unit or None


def different_unit(a, b):
    """Two ads that can't be the same home, however alike: big buildings reuse photos and text."""
    if not a or not b:
        return False
    if a.get("beds") and b.get("beds") and a["beds"] != b["beds"]:
        return True
    if a.get("sqft") and b.get("sqft") and abs(a["sqft"] - b["sqft"]) > 0.05 * a["sqft"]:
        return True
    u, v = unit_of(a), unit_of(b)
    return bool(u and v and u != v)


def same_unit(listing, known):
    """A listing from another site that is the same unit at the same price."""
    def words(l):
        return re.sub(r"[^a-z0-9]+", " ", (l.get("title") or "").lower()).strip()

    at, unit = where(listing)
    title = words(listing)
    for other in known:
        if other.get("source") == listing.get("source") or different_unit(listing, other):
            continue
        if other.get("price") != listing.get("price"):
            # A price cut often shows on one site first: same address, headline and nearly the same rent.
            close = abs((other.get("price") or 0) - (listing.get("price") or 0)) <= 0.05 * (listing.get("price") or 0)
            if close and same_address(at, where(other)[0]) and other.get("beds") == listing.get("beds") and len(title) >= 25 and words(other)[:25] == title[:25]:
                return other
            continue
        # Same headline, e.g. "Sunny flat with yard" / "Sunny flat with yard ~ J.Wavro"
        a, b = sorted((title, words(other)), key=len)
        if len(a) >= 25 and b.startswith(a) and other.get("beds") == listing.get("beds"):
            return other
        there, u2 = where(other)
        if same_address(at, there) and other.get("beds") == listing.get("beds") and (unit is None or u2 is None or unit == u2):
            return other
    return None
