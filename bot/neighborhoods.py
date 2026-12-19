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
    "cole valley": ["cole valley", "ashbury hts", "ashbury heights", "parnassus"],
    "castro": ["castro", "upper market", "corona heights", "eureka valley", "dolores heights"],
    "noe valley": ["noe valley"],
    "nopa": ["nopa", "alamo square", "north panhandle", "panhandle"],
    "haight ashbury": ["haight ashbury", "haight-ashbury", "upper haight", "buena vista"],
    "japantown": ["japantown", "japan town", "j-town"],
    "mission": ["mission district", "mission dolores", "inner mission", "the mission", "mission"],
    "potrero hill": ["potrero hill", "potrero", "portrero"],
}

# Rough (south, north, west, east) boxes. Approximate on purpose: they are only
# used when the poster's neighborhood text is vague.
BOXES = {
    "duboce triangle": (37.7640, 37.7692, -122.4355, -122.4285),
    "japantown": (37.7820, 37.7890, -122.4360, -122.4240),
    "nopa": (37.7710, 37.7810, -122.4470, -122.4320),
    "lower haight": (37.7680, 37.7750, -122.4360, -122.4240),
    "haight ashbury": (37.7640, 37.7730, -122.4540, -122.4360),
    "cole valley": (37.7580, 37.7680, -122.4560, -122.4460),
    "castro": (37.7550, 37.7700, -122.4430, -122.4280),
    "noe valley": (37.7420, 37.7570, -122.4420, -122.4200),
    "mission": (37.7480, 37.7700, -122.4265, -122.4050),
    "potrero hill": (37.7490, 37.7680, -122.4050, -122.3880),
}

# Craigslist area names that are clearly NOT wanted; skipped without opening.
KNOWN_OTHER = [
    "pacific heights", "downtown", "civic", "van ness", "richmond", "seacliff",
    "nob hill", "marina", "cow hollow", "sunset", "parkside", "ingleside",
    "portola", "soma", "south beach", "hayes valley", "bernal", "russian hill",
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


def from_coords(lat, lon, wanted):
    if lat is None or lon is None:
        return None
    for name in wanted:
        box = BOXES.get(name)
        if box and box[0] <= lat <= box[1] and box[2] <= lon <= box[3]:
            return name
    return None
