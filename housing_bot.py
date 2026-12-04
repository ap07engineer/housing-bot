"""
Ottawa student housing bot.
Scrapes Kijiji and Rentals.ca, filters against criteria near uOttawa,
scores legitimacy, and posts new matches to a Discord webhook.
Run: python housing_bot.py            (normal run)
     python housing_bot.py --debug    (prints what was found, no Discord posts)
"""
import json, math, os, re, sys, time
from pathlib import Path
import requests
from bs4 import BeautifulSoup

# ----------------------------- CRITERIA ---------------------------------
MAX_PER_PERSON = 900
ALLOWED_BEDROOMS = {2, 3}          # whole units; split rent by bedrooms
ALSO_ACCEPT_ROOMS = False          # has roommates, so whole units only
MAX_WALK_KM = 1.6                  # ~20 min walk to campus
STATION_RADIUS_KM = 0.8            # ~10 min walk to an allowed O-Train stop

UOTTAWA = (45.4231, -75.6831)
# Line 1 stations from Pimisi (west limit) to Hurdman (east)
STATIONS = {
    "Pimisi": (45.4136, -75.7135), "Lyon": (45.4189, -75.7040),
    "Parliament": (45.4215, -75.6985), "Rideau": (45.4265, -75.6918),
    "uOttawa": (45.4205, -75.6805), "Lees": (45.4165, -75.6695),
    "Hurdman": (45.4125, -75.6645),
}
# Elgin St corridor (Gladstone to Wellington), for a score bonus
ELGIN_LINE = [(45.4135, -75.6890), (45.4240, -75.6950)]

REJECT_AREA = re.compile(r"gatineau|\bhull\b|aylmer|\bQC\b|qu[eé]bec", re.I)
REJECT_SHARED_ROOM = re.compile(r"shared room|share (a|the) room|bunk", re.I)
# Lease must start Sep 1: drop listings clearly starting earlier
WRONG_START = re.compile(r"available (immediately|now|asap)|move.in (immediately|now|asap)|"
                         r"available (as of |from |on )?(dec|jan|feb|mar|apr|may|jun|jul)[a-z]*\b", re.I)
SEPT_START = re.compile(r"sept(ember)?\.? ?1|sep(t)?(ember)? (1st|first)|fall 2027|sept(ember)? 2027", re.I)
# Areas with a rougher reputation (lat_min, lat_max, lon_min, lon_max)
AVOID_BOXES = {
    "Lowertown/Market east (shelter area)": (45.4285, 45.4370, -75.6880, -75.6780),
    "Vanier": (45.4280, 45.4480, -75.6720, -75.6450),
}
NO_KITCHEN = re.compile(r"no kitchen|kitchen not (included|available)", re.I)

SCAM_PATTERNS = [
    (r"western union|moneygram|wire transfer|bitcoin|crypto|gift card", 4, "unusual payment method"),
    (r"out of (the )?country|overseas|abroad|missionary|working offshore", 4, "landlord says they are abroad"),
    (r"(deposit|e-?transfer|pay).{0,40}before (viewing|seeing|showing)", 4, "payment before viewing"),
    (r"keys? (will be )?(mailed|shipped|couriered)", 4, "keys by mail"),
    (r"no viewing|can'?t (show|view)", 3, "no viewing"),
    (r"@(gmail|yahoo|hotmail|outlook)\.com", 1, "personal email in listing"),
    (r"whats ?app|text me at", 1, "off-platform contact"),
    (r"god bless|kindly|urgent(ly)?", 1, "scam-style phrasing"),
]

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept-Language": "en-CA,en;q=0.9"}

SEARCH_URLS = {
    "kijiji": [
        "https://www.kijiji.ca/b-apartments-condos/ottawa/c37l1700185?sort=dateDesc",
        "https://www.kijiji.ca/b-room-rental-roommate/ottawa/c36l1700185?sort=dateDesc",
    ],
    "rentals.ca": [
        "https://rentals.ca/ottawa/sandy-hill",
        "https://rentals.ca/ottawa/centretown",
        "https://rentals.ca/ottawa/lowertown",
        "https://rentals.ca/ottawa/the-glebe",
    ],
}

STATE_FILE = Path(__file__).with_name("seen.json")
GEO_CACHE_FILE = Path(__file__).with_name("geocache.json")
WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "")
DEBUG = "--debug" in sys.argv

# ----------------------------- HELPERS ----------------------------------
def km(a, b):
    r = 6371
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))

def dist_to_segment_km(p, a, b):
    # flat approximation, fine at this scale
    kx = 111.32 * math.cos(math.radians(p[0])); ky = 110.57
    px, py = p[1] * kx, p[0] * ky
    ax, ay, bx, by = a[1] * kx, a[0] * ky, b[1] * kx, b[0] * ky
    dx, dy = bx - ax, by - ay
    t = max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))

def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default

GEO = load_json(GEO_CACHE_FILE, {})

def geocode(address):
    if not address:
        return None
    if address in GEO:
        return GEO[address]
    try:
        time.sleep(1.1)  # Nominatim usage policy: max 1 req/sec
        r = requests.get("https://nominatim.openstreetmap.org/search",
                         params={"q": f"{address}, Ottawa, ON, Canada", "format": "json", "limit": 1},
                         headers={"User-Agent": "student-housing-bot/1.0"}, timeout=15)
        res = r.json()
        GEO[address] = [float(res[0]["lat"]), float(res[0]["lon"])] if res else None
    except Exception:
        GEO[address] = None
    return GEO[address]

def to_int(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return int(x)
    m = re.search(r"\d[\d,]*", str(x))
    return int(m.group().replace(",", "")) if m else None

def walk(obj):
    """Yield every dict inside a nested JSON structure."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)

def first(d, *keys):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None

# ----------------------------- SCRAPERS ---------------------------------
def embedded_json(html):
    soup = BeautifulSoup(html, "html.parser")
    blobs = []
    for s in soup.find_all("script"):
        t = s.string or ""
        if s.get("id") == "__NEXT_DATA__" or s.get("type") in ("application/json", "application/ld+json"):
            try:
                blobs.append(json.loads(t))
            except Exception:
                pass
        else:
            m = re.search(r"=\s*(\{.*\})\s*;?\s*$", t.strip(), re.S)
            if m and len(m.group(1)) > 500:
                try:
                    blobs.append(json.loads(m.group(1)))
                except Exception:
                    pass
    return blobs

def normalize(d, source, base):
    title = first(d, "title", "name", "headline")
    url = first(d, "url", "seoUrl", "path", "link")
    if not title or not url or not isinstance(title, str):
        return None
    price = first(d, "price", "rent", "amount", "rent_range", "priceAmount")
    if isinstance(price, dict):
        price = first(price, "amount", "value", "min")
        if price and to_int(price) and to_int(price) > 100000:  # cents
            price = to_int(price) / 100
    if isinstance(price, list) and price:
        price = price[0]
    price = to_int(price)
    if not price:
        return None
    url = url if str(url).startswith("http") else base + str(url)
    loc = d.get("location") or d.get("geo") or d.get("address") or {}
    lat = first(d, "latitude", "lat") or (first(loc, "latitude", "lat") if isinstance(loc, dict) else None)
    lng = first(d, "longitude", "lng", "lon") or (first(loc, "longitude", "lng", "lon") if isinstance(loc, dict) else None)
    address = first(d, "address", "streetAddress", "address1")
    if isinstance(address, dict):
        address = first(address, "streetAddress", "address", "name")
    if not address and isinstance(loc, dict):
        address = first(loc, "address", "name")
    desc = first(d, "description", "summary", "body") or ""
    beds = to_int(first(d, "beds", "bedrooms", "numberOfBedrooms", "beds_range"))
    attrs = json.dumps(d.get("attributes", ""))[:2000]
    lid = str(first(d, "id", "adId", "listingId") or url)
    return {"id": f"{source}:{lid}", "source": source, "title": title.strip(), "url": url,
            "price": price, "beds": beds, "address": address if isinstance(address, str) else None,
            "coords": [float(lat), float(lng)] if lat and lng else None,
            "text": f"{title} {desc} {attrs}"}

def scrape(source, urls):
    base = {"kijiji": "https://www.kijiji.ca", "rentals.ca": "https://rentals.ca"}[source]
    found = {}
    for u in urls:
        try:
            r = requests.get(u, headers=HEADERS, timeout=25)
            r.raise_for_status()
        except Exception as e:
            print(f"[{source}] failed {u}: {e}")
            continue
        n = 0
        for blob in embedded_json(r.text):
            for d in walk(blob):
                item = normalize(d, source, base)
                if item and item["id"] not in found:
                    found[item["id"]] = item; n += 1
        print(f"[{source}] {u} -> {n} listings")
        time.sleep(2)
    return list(found.values())

# ----------------------------- FILTER + SCORE ---------------------------
def infer_beds(item):
    if item["beds"]:
        return item["beds"]
    m = re.search(r"(\d)\s*(bed|br|bdr|bedroom)", item["text"], re.I)
    return int(m.group(1)) if m else None

def evaluate(item):
    t = item["text"]
    if REJECT_AREA.search(t) or REJECT_SHARED_ROOM.search(t) or NO_KITCHEN.search(t) or WRONG_START.search(t):
        return None
    is_room = item["source"] == "kijiji" and "room" in item["url"] or re.search(r"room for rent|private room", t, re.I)
    beds = infer_beds(item)
    if is_room:
        if not ALSO_ACCEPT_ROOMS or item["price"] > MAX_PER_PERSON:
            return None
        per_person, beds_label = item["price"], "private room"
    else:
        if beds not in ALLOWED_BEDROOMS:
            return None
        per_person = item["price"] / beds
        if per_person > MAX_PER_PERSON:
            return None
        beds_label = f"{beds} bed"

    coords = item["coords"] or geocode(item["address"])
    if not coords:
        return None
    if coords[0] > 45.432 and coords[1] < -75.695:  # north of the river = Gatineau
        return None
    for la0, la1, lo0, lo1 in AVOID_BOXES.values():
        if la0 <= coords[0] <= la1 and lo0 <= coords[1] <= lo1:
            return None
    walk_km = km(coords, UOTTAWA)
    near_station = min(STATIONS, key=lambda s: km(coords, STATIONS[s]))
    station_km = km(coords, STATIONS[near_station])
    if walk_km > MAX_WALK_KM and station_km > STATION_RADIUS_KM:
        return None

    score, perks = 0, []
    if dist_to_segment_km(coords, *ELGIN_LINE) < 0.35:
        score += 3; perks.append("Elgin St area")
    if re.search(r"furnished", t, re.I) and not re.search(r"unfurnished|not furnished", t, re.I):
        score += 2; perks.append("furnished")
    if re.search(r"utilities (are )?included|all.inclusive|incl(uding|udes)? (heat|hydro|utilities)", t, re.I):
        score += 2; perks.append("utilities incl.")
    if re.search(r"8.month|eight.month|sept.*april|short.term", t, re.I):
        score += 1; perks.append("8-month mentioned")
    if walk_km <= MAX_WALK_KM:
        score += 2
    if SEPT_START.search(t):
        score += 3; perks.append("Sep 1 start")

    risk, flags = 0, []
    for pat, w, label in SCAM_PATTERNS:
        if re.search(pat, t, re.I):
            risk += w; flags.append(label)
    if per_person < 550:
        risk += 3; flags.append("price far below market")
    if not item["address"] and not item["coords"]:
        risk += 1; flags.append("no address")

    return {**item, "per_person": round(per_person), "beds_label": beds_label,
            "walk_min": round(walk_km / 0.08), "station": near_station,
            "station_min": round(station_km / 0.08), "score": score, "perks": perks,
            "risk": risk, "flags": flags}

# ----------------------------- NOTIFY -----------------------------------
def notify(m):
    risk_txt = "Looks normal" if m["risk"] == 0 else ("Caution: " if m["risk"] < 4 else "LIKELY SCAM: ") + ", ".join(m["flags"])
    color = 0x2ecc71 if m["risk"] == 0 else (0xf1c40f if m["risk"] < 4 else 0xe74c3c)
    embed = {
        "title": m["title"][:250], "url": m["url"], "color": color,
        "fields": [
            {"name": "Price", "value": f"${m['price']} total, ${m['per_person']}/person ({m['beds_label']})", "inline": False},
            {"name": "Location", "value": f"{m['address'] or 'see listing'}\n~{m['walk_min']} min walk to uOttawa, "
                                          f"~{m['station_min']} min to {m['station']} station", "inline": False},
            {"name": "Perks", "value": ", ".join(m["perks"]) or "none detected", "inline": True},
            {"name": "Legit check", "value": risk_txt, "inline": True},
        ],
        "footer": {"text": f"{m['source']} | score {m['score']}"},
    }
    if DEBUG or not WEBHOOK:
        print(json.dumps(embed, indent=1)); return
    requests.post(WEBHOOK, json={"embeds": [embed]}, timeout=15)
    time.sleep(1)

# ----------------------------- MAIN -------------------------------------
def main():
    seen = set(load_json(STATE_FILE, []))
    first_run = not seen
    listings = []
    for src, urls in SEARCH_URLS.items():
        listings += scrape(src, urls)
    matches = []
    for item in listings:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        m = evaluate(item)
        if m and m["risk"] < 8:
            matches.append(m)
    matches.sort(key=lambda m: (-m["score"], m["per_person"]))
    print(f"{len(listings)} scraped, {len(matches)} new matches")
    for m in matches[:10 if first_run else 25]:
        notify(m)
    STATE_FILE.write_text(json.dumps(sorted(seen)[-5000:]))
    GEO_CACHE_FILE.write_text(json.dumps(GEO))

if __name__ == "__main__":
    main()
