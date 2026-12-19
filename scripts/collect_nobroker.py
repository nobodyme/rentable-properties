#!/usr/bin/env python3
"""Fetch 2BHK and 3BHK rentals around the origin from NoBroker's public search API.

Usage: python3 scripts/collect_nobroker.py OUT.json

Writes listings in the collection format (see UPDATING.md). Only basic
listing-level requirements are applied here (2/3BHK, full-home rent, car
parking, live); drive-time and move-in checks happen in update_data.py.
"""
import base64, http.client, json, math, re, sys, time, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import travel

IST = timezone(timedelta(hours=5, minutes=30))
RADIUS_KM = 9.0  # straight-line search radius (zone edge is ~8.85 km by road); road filter comes later
API = "https://www.nobroker.in/api/v3/multi/property/RENT/filter?searchParam={sp}&type=BHK2,BHK3&city=chennai&pageNo={page}&radius={r}"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
           "Accept": "application/json"}
LOCALITIES = Path(__file__).resolve().parent.parent / "data" / "localities.json"

BUILDING = {"AP": "apartment", "SB": "apartment", "IH": "independent-house", "IF": "independent-floor", "GC": "villa"}
FURNISHING = {"NOT_FURNISHED": "unfurnished", "SEMI_FURNISHED": "semi-furnished", "FULLY_FURNISHED": "fully-furnished"}
PARKING = {"BOTH": "car+bike", "FOUR_WHEELER": "car"}
BHK = {"BHK2": 2, "BHK3": 3}
# NoBroker drops listings with no geocoded address onto generic pins and then
# appends that pin's reverse-geocoded address to the owner's address.
PLACEHOLDER_PINS = [(13.0834478, 80.2685457), (13.0826802, 80.2707184), (13.0830589, 80.2690060),
                    (13.123573, 80.262455), (13.08441, 80.26928)]
SHARED_PIN_MIN = 3  # a pin used by this many listings with different localities is a placeholder too
SHARING = re.compile(r"\d+\s*(bachelors?|persons?|people|members|boys|girls)\s*(can|could|will)?\s*(stay|share)"
                     r"|\bsharing\b|per\s*(head|bed|person)", re.I)


def km(a, b, c, d):
    p1, p2 = math.radians(a), math.radians(c)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(d - b) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def ist_date(ms):
    return datetime.fromtimestamp(ms / 1000, IST).date() if ms else None


def fetch_all():
    sp = base64.b64encode(json.dumps([{"lat": travel.STANLEY[0], "lon": travel.STANLEY[1],
                                       "placeId": "stanley", "placeName": "stanley"}]).encode()).decode()
    seen = {}
    for page in range(1, 200):
        req = urllib.request.Request(API.format(sp=sp, page=page, r=RADIUS_KM), headers=HEADERS)
        for attempt in range(6):  # the API sometimes answers a single request with 403; connections also drop
            try:
                data = json.load(urllib.request.urlopen(req, timeout=60)).get("data") or []
                break
            except (OSError, http.client.HTTPException):
                if attempt == 5:
                    raise
                time.sleep(5 * (attempt + 1))
        if not data:
            break
        for x in data:
            seen[x["id"]] = x
        time.sleep(1)
    return list(seen.values())


def locality_from_text(text, names):
    text = text.lower()
    for n in sorted(names, key=len, reverse=True):
        if re.search(r"(?<![a-z])" + re.escape(n) + r"(?![a-z])", text):
            return n
    return None


def convert(x, today, names, shared_pins):
    if x.get("type") not in BHK or x.get("propertyType") != "RENT" or not x.get("active"):
        return None
    if x.get("accomodationType") or x.get("sharedAccomodation") or SHARING.search(x.get("ownerDescription") or ""):
        return None  # room / per-head sharing, not a whole home
    if x.get("parking") not in PARKING or x.get("buildingType") not in BUILDING:
        return None
    if not x.get("rent") or x.get("forLease") or "lease" in (x.get("propertyTitle") or "").lower():
        return None  # lease listings quote a lump sum, not monthly rent

    lat, lon = x.get("latitude"), x.get("longitude")
    address = (x.get("address") or x.get("secondaryTitle") or "").strip(" ,") or None
    locality = x.get("nbLocality") or x.get("locality")
    if not lat or (round(lat, 4), round(lon, 4)) in shared_pins or any(km(lat, lon, a, b) < 0.25 for a, b in PLACEHOLDER_PINS):
        # Unreliable pin, and the address may carry the pin's address too, so only
        # trust the owner-entered locality/street fields.
        found = locality_from_text(" ".join(str(x.get(k) or "") for k in ("locality", "street", "society")), names)
        if not found:
            return None
        lat = lon = None
        address = ", ".join(v for v in (x.get("society"), x.get("street")) if v) or None
        locality = found.title()

    af = ist_date(x.get("availableFrom"))
    fl, tf = x.get("floor"), x.get("totalFloor")
    lease = x.get("leaseTypeNew") or ([x["leaseType"]] if x.get("leaseType") else [])
    notes = []
    if x.get("negotiable"):
        notes.append("Rent negotiable")
    if x.get("maintenanceIncluded"):
        notes.append("Maintenance included")
    if x.get("lift") is not None:
        notes.append("Lift" if x["lift"] else "No lift")
    if x.get("propertyAge") is not None:
        notes.append(f"{x['propertyAge']} yrs old")
    if x.get("facingDesc") and "know" not in x["facingDesc"].lower():
        notes.append(f"{x['facingDesc']} facing")
    if lat is None:
        notes.append("Location approximate (locality only)")

    photos = [ph["imagesMap"]["medium"] for ph in x.get("photos") or [] if (ph.get("imagesMap") or {}).get("medium")]
    return {
        "source": "nobroker",
        "photo": f"https://assets.nobroker.in/images/{x['id']}/{photos[0]}" if photos else None,
        "photo_count": len(photos),
        "source_url": "https://www.nobroker.in" + x["detailUrl"],
        "source_key": x["id"],
        "title": x.get("propertyTitle") or x.get("title"),
        "type": BUILDING[x["buildingType"]],
        "bhk": BHK[x["type"]],
        "rent": int(x["rent"]),
        "maintenance": int(x["maintenanceAmount"]) if x.get("maintenanceAmount") not in (None, "", 0) else None,
        # Owners sometimes type junk deposits (e.g. ₹1 crore); drop implausible ones.
        "deposit": int(x["deposit"]) if x.get("deposit") and x["deposit"] <= 24 * x["rent"] else None,
        "stated_locality": x.get("locality"),  # owner-entered; checked against the pin in update_data.py
        "locality": locality,
        "address": address,
        "lat": lat,
        "lon": lon,
        "area_sqft": int(x["propertySize"]) if x.get("propertySize") else None,
        "furnishing": FURNISHING.get(x.get("furnishing")),
        "parking": PARKING[x["parking"]],
        "available_from": "immediate" if af is None or af <= today else af.isoformat(),
        "posted_on": ist_date(x.get("activationDate")).isoformat() if x.get("activationDate") else None,
        "posted_at": datetime.fromtimestamp(x["activationDate"] / 1000, IST).isoformat(timespec="minutes") if x.get("activationDate") else None,
        "posted_by": "owner",  # NoBroker is owner-listed only
        "floor": None if fl is None else ("Ground" if fl == 0 else str(fl)) + (f" of {tf}" if tf is not None else ""),
        "bathrooms": x.get("bathroom"),
        "preferred_tenants": "any" if "ANYONE" in lease else "family" if lease == ["FAMILY"] else
                             "bachelors" if lease and all(t.startswith("BACHELOR") for t in lease) else None,
        "notes": " · ".join(notes) or None,
    }


def main(out):
    names = list(json.loads(LOCALITIES.read_text()).keys())
    today = datetime.now(IST).date()
    raw = fetch_all()
    by_pin = {}
    for x in raw:
        if x.get("latitude"):
            by_pin.setdefault((round(x["latitude"], 4), round(x["longitude"], 4)), set()).add((x.get("locality") or "").lower())
    shared_pins = {pin for pin, locs in by_pin.items() if len(locs) >= SHARED_PIN_MIN}
    rows = [r for r in (convert(x, today, names, shared_pins) for x in raw) if r]
    Path(out).write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    print(f"nobroker: {len(raw)} fetched, {len(rows)} pass listing checks -> {out}")


if __name__ == "__main__":
    main(sys.argv[1])
