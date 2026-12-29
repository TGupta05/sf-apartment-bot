"""Decide which SF neighborhood a listing is in.

Craigslist posters type the neighborhood themselves, so the text is used first
(with aliases), and for vague text ("San Francisco", "western addition") the
listing's map pin is checked against rough neighborhood boxes.
"""
import re

# canonical name -> phrases that mean it
ALIASES = {
    "duboce triangle": ["duboce triangle"],
    "lower haight": ["lower haight", "duboce park"],
    "hayes valley": ["hayes valley"],
    "cole valley": ["cole valley", "ashbury hts", "ashbury heights", "parnassus"],
    "castro": ["castro", "upper market", "corona heights", "eureka valley", "dolores heights"],
    "noe valley": ["noe valley"],
    "nopa": ["nopa", "alamo square", "north panhandle", "panhandle"],
    "haight ashbury": ["haight ashbury", "haight-ashbury", "upper haight", "buena vista"],
    "japantown": ["japantown", "japan town", "j-town"],
    "mission": ["mission district", "mission dolores", "inner mission", "liberty hill", "the mission", "mission"],
    "potrero hill": ["potrero hill", "potrero", "portrero", "dogpatch"],  # its box reaches the Dogpatch waterfront
    # Craigslist files UCSF, Presidio Heights and Twin Peaks under the same labels as these.
    "inner sunset": ["inner sunset"],
    "bernal heights": ["bernal"],
    "lower pac heights": ["lower pac heights", "lower pac hts", "lower pacific heights", "lower pacific hts", "lower pac"],
    "laurel heights": ["laurel hts", "laurel heights", "laurel village"],
    "diamond heights": ["diamond hts", "diamond heights"],
}

# Rough (south, north, west, east) boxes. Approximate on purpose: they are only
# used when the poster's neighborhood text is vague.
BOXES = {
    "duboce triangle": (37.7640, 37.7692, -122.4355, -122.4285),
    "japantown": (37.7842, 37.7890, -122.4350, -122.4262),  # Geary to Pine; south is Western Addition
    "nopa": (37.7710, 37.7810, -122.4470, -122.4365),
    "lower haight": (37.7680, 37.7750, -122.4372, -122.4240),  # Divisadero to Octavia
    "hayes valley": (37.7720, 37.7780, -122.4296, -122.4215),  # Webster to Franklin, up to Fulton
    "haight ashbury": (37.7640, 37.7730, -122.4540, -122.4372),
    "cole valley": (37.7580, 37.7680, -122.4560, -122.4460),
    "castro": (37.7550, 37.7700, -122.4430, -122.4265),
    "noe valley": (37.7420, 37.7570, -122.4420, -122.4200),
    "mission": (37.7480, 37.7700, -122.4265, -122.4050),
    "potrero hill": (37.7490, 37.7680, -122.4050, -122.3880),
    "inner sunset": (37.7540, 37.7660, -122.4775, -122.4560),  # 19th Avenue to Mount Sutro, Lincoln to Noriega
    "bernal heights": (37.7325, 37.7482, -122.4245, -122.4050),  # south of Cesar Chavez
    "lower pac heights": (37.7835, 37.7897, -122.4470, -122.4262),  # Geary to California, Presidio Avenue to Laguna
    "laurel heights": (37.7815, 37.7890, -122.4592, -122.4465),  # Geary to California, Arguello to Presidio Avenue
    "diamond heights": (37.7370, 37.7480, -122.4480, -122.4395),
}

# NoPa beside the Panhandle, west to Stanyan; and Alamo Square, north to McAllister.
MORE_BOXES = [("nopa", (37.7710, 37.7772, -122.4545, -122.4470)),
              ("nopa", (37.7710, 37.7786, -122.4365, -122.4320)),
              ("potrero hill", (37.7680, 37.7699, -122.4050, -122.3970))]  # up to Division Street

NEARBY_KM = 0.25  # the boxes are rough, so a place within two or three blocks of one still counts

# Labels next door to a wanted neighborhood: worth opening to check the map pin.
ADJACENT = ["sunset", "ucsf", "pacific heights", "bernal", "richmond", "presidio", "twin peaks", "glen park"]

# Craigslist area names that are clearly NOT wanted; skipped without opening.
KNOWN_OTHER = [
    "pacific heights", "downtown", "civic", "van ness", "richmond", "seacliff",
    "nob hill", "marina", "cow hollow", "sunset", "parkside", "ingleside",
    "portola", "soma", "south beach", "bernal", "russian hill",
    "laurel hts", "presidio", "bayview", "excelsior", "outer mission",
    "north beach", "telegraph hill", "twin peaks", "diamond hts", "tenderloin",
    "glen park", "inner sunset", "ucsf", "financial district", "chinatown",
    "treasure island", "visitacion", "west portal", "forest hill", "lakeshore",
    "mission bay", "dogpatch", "candlestick", "bayview", "oakland", "berkeley",
    "san jose", "daly city", "san mateo", "mountain view", "palo alto",
    "citrus heights", "usf", "lone mountain", "anza vista", "jordan park",
]


def _norm(text):
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def from_text(text, wanted):
    """Wanted neighborhood named in text, else None."""
    t = _norm(text)
    if not t:
        return None
    # "outer mission" / "mission bay" are different places.
    t_clean = re.sub(r"outer mission|mission bay|mission st(reet)? ?(&|and)? ?\w*", " ", t)
    for name in wanted:
        for alias in ALIASES.get(name, [name]):
            if re.search(r"(?<![a-z])" + re.escape(alias) + r"(?![a-z])", t_clean):
                return name
    return None


def is_known_other(text):
    t = _norm(text)
    return any(o in t for o in KNOWN_OTHER)


# Apartment buildings that ads and emails give by name only (none is certain to be on the map by name).
BUILDINGS = {
    "fifteen fifty": "1550 Mission St", "one henry adams": "1 Henry Adams St", "potrero 1010": "1010 16th St",
    "the fitzgerald": "2095 Bryant St", "alta potrero": "1301 16th St", "sage at potrero": "1301 16th St",
    "avalon hayes valley": "325 Octavia St", "avalon dogpatch": "800 Indiana St", "the landing": "1395 22nd St",
    "brick + iron lofts at dogpatch": "2235 3rd St", "windsor at dogpatch": "2660 3rd St", "the grid potrero hill": "1468 25th St",
    "alchemy": "200 Buchanan St", "the madelon": "2823 18th St", "konrad on the park": "971 Eddy St", "vara": "1600 15th St",
    "delphine on diamond": "5285 Diamond Heights Blvd", "sunset towers": "8 Locksley Ave",
    "park west": "1201 Funston Ave", "the sutherland": "915 Minna St",
}


# Areas to block: words posters use, and rough (lat, lon) outlines.
BLOCKED_WORDS = {
    "soma": r"soma|south of market|south beach|yerba buena|rincon hill|mid[\s-]*market",
    "civic center": r"civic cent(?:er|re)|civic",
    "tenderloin": r"tenderloin|tendernob|little saigon",
    "western addition": r"western addition|fillmore district",
}
BLOCKED_AREAS = {
    "soma": [(37.7940, -122.3945), (37.7752, -122.4192), (37.7699, -122.4178), (37.7699, -122.4050),
             (37.7765, -122.3945), (37.7795, -122.3880), (37.7880, -122.3870)],
    "civic center": [(37.7752, -122.4192), (37.7752, -122.4214), (37.7782, -122.4216), (37.7790, -122.4224), (37.7825, -122.4231), (37.7832, -122.4165),
                     (37.7800, -122.4130)],
    "tenderloin": [(37.7800, -122.4130), (37.7832, -122.4165), (37.7828, -122.4222), (37.7875, -122.4230),
                   (37.7890, -122.4110), (37.7848, -122.4070)],
    "western addition": [(37.7740, -122.4390), (37.7740, -122.4245), (37.7790, -122.4224), (37.7825, -122.4231), (37.7825, -122.4223),
                         (37.7862, -122.4229), (37.7862, -122.4268), (37.7845, -122.4405)],
}


def _inside(lat, lon, outline):
    hit = False
    for (a, b), (c, d) in zip(outline, outline[1:] + outline[:1]):
        if (b > lon) != (d > lon) and lat < (c - a) * (lon - b) / (d - b) + a:
            hit = not hit
    return hit


def blocked(listing, wanted, unwanted):
    """The blocked area a listing is in, going by its map position, then by the
    neighborhood and title the poster typed. A mention in the description
    ("10 minutes to SoMa") doesn't count."""
    lat, lon = listing.get("lat"), listing.get("lon")
    if listing.get("approx"):
        lat = lon = None  # the middle of a zip code says nothing about the area
    in_wanted = from_coords(lat, lon, wanted)
    if lat is not None and lon is not None:
        for name in unwanted:
            if name == "western addition" and in_wanted:
                continue  # the outline covers parts of NoPa, Japantown and Lower Haight
            if name in BLOCKED_AREAS and _inside(lat, lon, BLOCKED_AREAS[name]):
                return name
    for name in unwanted:
        words = r"(?<![a-z])(?:" + BLOCKED_WORDS.get(name, re.escape(name)) + r")(?![a-z])"
        if re.search(words, _norm(listing.get("area_text"))) and not in_wanted:
            return name
        # Titles also say "steps to ..." and "near ..."
        title = re.sub(r"\b(near|close to|steps (to|from)|walk(ing distance)? (to|from)|min(ute)?s? (to|from)|next to|views? of)\b.*", "", _norm(listing.get("title")))
        if re.search(words, title) and not in_wanted:
            return name
    return None


def km_from(lat, lon, name):
    """Distance from a map position to the edge of a neighborhood's box."""
    def gap(box):
        s, n, w, e = box
        dy = max(s - lat, 0, lat - n) * 111
        dx = max(w - lon, 0, lon - e) * 88
        return (dx * dx + dy * dy) ** 0.5
    return min(gap(box) for box in [BOXES[name]] + [b for n, b in MORE_BOXES if n == name])


def pin_problem(lat, lon, name):
    """Why the map pin contradicts the claimed neighborhood, or None."""
    if lat is None or lon is None or name not in BOXES:
        return None
    if not (37.70 <= lat <= 37.84 and -122.52 <= lon <= -122.35):
        return "map pin is outside San Francisco"
    km = km_from(lat, lon, name)
    return f"map pin is {km:.1f} km from {name.title()}" if km > 1.5 else None


def from_coords(lat, lon, wanted):
    if lat is None or lon is None:
        return None
    for name in wanted:
        box = BOXES.get(name)
        if box and box[0] <= lat <= box[1] and box[2] <= lon <= box[3]:
            return name
    for name, box in MORE_BOXES:
        if name in wanted and box[0] <= lat <= box[1] and box[2] <= lon <= box[3]:
            return name
    if "western addition" in wanted and _inside(lat, lon, BLOCKED_AREAS["western addition"]):
        return "western addition"  # last: its outline overlaps its neighbors
    if any(_inside(lat, lon, outline) for name, outline in BLOCKED_AREAS.items() if name not in wanted):
        return None
    km, name = min(((km_from(lat, lon, n), n) for n in wanted if n in BOXES), default=(9, None))
    return name if km <= NEARBY_KM else None


def just_outside(listing):
    """True when an exact position is a block or more past the edge: shown as "near Japantown"."""
    lat, lon, name = listing.get("lat"), listing.get("lon"), listing.get("neighborhood")
    if lat is None or name not in BOXES or listing.get("approx"):
        return False
    return 0.1 < km_from(lat, lon, name) <= NEARBY_KM


def settle(listing, wanted):
    """Posters pick the neighborhood themselves, so an exact map position well away
    from it wins. Western Addition is often advertised as NoPa or Japantown (and the
    reverse), so there the position always decides."""
    lat, lon, name = listing.get("lat"), listing.get("lon"), listing.get("neighborhood")
    here = None if listing.get("approx") else from_coords(lat, lon, wanted)
    if here and "western addition" in (here, name):
        listing["neighborhood"] = here
    elif lat is not None and name in BOXES and not listing.get("approx"):
        km = km_from(lat, lon, name)
        if here and km > 0.8:
            listing["neighborhood"] = here
        elif not here and km > 1.5:
            listing["neighborhood"] = None
