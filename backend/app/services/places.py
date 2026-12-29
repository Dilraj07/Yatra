"""Where places are, how far apart they are, and what getting between them roughly costs."""
import logging
import math
import re
from typing import Any

import httpx

logger = logging.getLogger("yatra.places")

DESTINATIONS = {
    "goa": {
        "name": "Goa",
        "iata": "GOI",
        "lat": 15.4989,  # Panaji, near the beaches; the middle of the state is hills
        "lon": 73.8278,
        "bbox": (14.5, 73.5, 16.0, 74.5),
    },
    "agra": {
        "name": "Agra",
        "iata": "AGR",
        "lat": 27.1767,
        "lon": 78.0081,
        "bbox": (26.8, 77.5, 27.6, 78.5),
    },
    "bengaluru": {
        "name": "Bengaluru",
        "iata": "BLR",
        "lat": 12.9716,
        "lon": 77.5946,
        "bbox": (12.5, 77.0, 13.5, 78.0),
    },
    "delhi": {
        "name": "Delhi",
        "iata": "DEL",
        "lat": 28.6139,
        "lon": 77.2090,
        "bbox": (28.2, 76.8, 29.0, 77.6),
    },
    "jaipur": {
        "name": "Jaipur",
        "iata": "JAI",
        "lat": 26.9124,
        "lon": 75.7873,
        "bbox": (26.5, 75.3, 27.3, 76.2),
    },
    "mumbai": {
        "name": "Mumbai",
        "iata": "BOM",
        "lat": 19.0760,
        "lon": 72.8777,
        "bbox": (18.8, 72.7, 19.4, 73.1),
    },
    "hampi": {
        "name": "Hampi",
        "iata": "HBX",
        "lat": 15.3350,
        "lon": 76.4600,
        "bbox": (15.1, 76.2, 15.5, 76.7),
    },
    "udaipur": {
        "name": "Udaipur",
        "iata": "UDR",
        "lat": 24.5854,
        "lon": 73.7125,
        "bbox": (24.3, 73.4, 24.9, 74.0),
    },
    "kochi": {
        "name": "Kochi",
        "iata": "COK",
        "lat": 9.9312,
        "lon": 76.2673,
        "bbox": (9.7, 76.1, 10.2, 76.5),
    },
    "manali": {
        "name": "Manali",
        "iata": "KUU",
        "lat": 32.2432,
        "lon": 77.1892,
        "bbox": (32.0, 76.9, 32.5, 77.4),
    },
    "varanasi": {
        "name": "Varanasi",
        "iata": "VNS",
        "lat": 25.3176,
        "lon": 82.9739,
        "bbox": (25.1, 82.8, 25.5, 83.2),
    },
    "hyderabad": {
        "name": "Hyderabad",
        "iata": "HYD",
        "lat": 17.3850,
        "lon": 78.4867,
        "bbox": (17.1, 78.2, 17.7, 78.8),
    },
    "chennai": {
        "name": "Chennai",
        "iata": "MAA",
        "lat": 13.0827,
        "lon": 80.2707,
        "bbox": (12.8, 80.0, 13.3, 80.5),
    },
    "mysuru": {
        "name": "Mysuru",
        "iata": "MYQ",
        "lat": 12.2958,
        "lon": 76.6394,
        "bbox": (12.1, 76.4, 12.5, 76.9),
    },
    "shimla": {
        "name": "Shimla",
        "iata": "IXC",
        "lat": 31.1048,
        "lon": 77.1734,
        "bbox": (30.9, 76.9, 31.3, 77.4),
    },
    "rishikesh": {
        "name": "Rishikesh",
        "iata": "DED",
        "lat": 30.0869,
        "lon": 78.2676,
        "bbox": (29.9, 78.0, 30.3, 78.5),
    },
    "pune": {
        "name": "Pune",
        "iata": "PNQ",
        "lat": 18.5204,
        "lon": 73.8567,
        "bbox": (18.3, 73.6, 18.8, 74.1),
    },
    "kolkata": {
        "name": "Kolkata",
        "iata": "CCU",
        "lat": 22.5726,
        "lon": 88.3639,
        "bbox": (22.3, 88.1, 22.8, 88.6),
    },
}

# Real sights for the plan made without a model: (name, hours, rough entry fee per person in INR).
SIGHTS: dict[str, list[tuple[str, float, int]]] = {
    "agra": [("Mehtab Bagh garden and Taj view", 1.5, 50), ("Itimad-ud-Daulah tomb", 1.5, 30), ("Fatehpur Sikri", 3, 50), ("Akbar's Tomb, Sikandra", 1.5, 30), ("Kinari Bazaar", 1.5, 0)],
    "delhi": [("Qutub Minar", 2, 40), ("Humayun's Tomb", 2, 40), ("Lodhi Garden", 1.5, 0), ("Chandni Chowk food walk", 2, 400), ("India Gate", 1, 0)],
    "jaipur": [("Hawa Mahal", 1.5, 50), ("Jantar Mantar", 1.5, 50), ("Nahargarh Fort", 2, 50), ("Johari Bazaar", 1.5, 0), ("Jal Mahal lakeside", 1, 0)],
    "goa": [("Basilica of Bom Jesus, Old Goa", 1.5, 0), ("Fontainhas quarter walk, Panaji", 2, 0), ("Calangute Beach", 2, 0), ("Chapora Fort", 1.5, 0), ("Anjuna Beach", 2, 0)],
    "mumbai": [("Gateway of India", 1, 0), ("Marine Drive", 1.5, 0), ("Chhatrapati Shivaji Maharaj Museum", 2, 150), ("Sanjay Gandhi National Park", 3, 100), ("Bandra Fort", 1, 0)],
    "bengaluru": [("Lalbagh Botanical Garden", 2, 30), ("Bangalore Palace", 1.5, 250), ("Cubbon Park", 1.5, 0), ("Tipu Sultan's Summer Palace", 1, 20), ("VV Puram food street", 1.5, 300)],
    "hampi": [("Lotus Mahal and Elephant Stables", 1.5, 40), ("Matanga Hill", 2, 0), ("Achyutaraya Temple", 1.5, 0), ("Hemakuta Hill", 1.5, 0), ("Queen's Bath", 1, 0)],
    "udaipur": [("Jagdish Temple", 1, 0), ("Saheliyon ki Bari", 1.5, 50), ("Lake Pichola ghats", 1.5, 0), ("Sajjangarh Monsoon Palace", 2, 150), ("Bagore ki Haveli", 1.5, 100)],
    "kochi": [("Fort Kochi Chinese fishing nets", 1.5, 0), ("Mattancherry Palace", 1.5, 10), ("Paradesi Synagogue", 1, 10), ("St. Francis Church", 1, 0), ("Marine Drive, Kochi", 1.5, 0)],
    "manali": [("Hidimba Devi Temple", 1.5, 0), ("Old Manali walk", 2, 0), ("Vashisht hot springs", 1.5, 0), ("Solang Valley", 3, 0), ("Naggar Castle", 2, 50)],
    "varanasi": [("Kashi Vishwanath Temple", 2, 0), ("Assi Ghat", 1.5, 0), ("Ramnagar Fort", 2, 50), ("Banaras Hindu University campus", 2, 0), ("Manikarnika to Dashashwamedh ghat walk", 1.5, 0)],
    "hyderabad": [("Charminar", 1.5, 25), ("Salar Jung Museum", 2, 50), ("Chowmahalla Palace", 1.5, 100), ("Hussain Sagar lakefront", 1.5, 0), ("Qutb Shahi Tombs", 1.5, 40)],
    "chennai": [("Marina Beach", 1.5, 0), ("Kapaleeshwarar Temple", 1.5, 0), ("Government Museum, Egmore", 2, 15), ("Fort St. George", 1.5, 15), ("San Thome Basilica", 1, 0)],
    "mysuru": [("Chamundi Hill", 2, 0), ("St. Philomena's Cathedral", 1, 0), ("Brindavan Gardens", 2, 50), ("Devaraja Market", 1.5, 0), ("Jaganmohan Palace", 1.5, 120)],
    "shimla": [("The Ridge and Mall Road", 2, 0), ("Jakhoo Temple", 2, 0), ("Viceregal Lodge", 1.5, 50), ("Kufri", 3, 0), ("Christ Church", 1, 0)],
    "rishikesh": [("Laxman Jhula area", 1.5, 0), ("Beatles Ashram", 2, 150), ("Triveni Ghat evening aarti", 1.5, 0), ("Neer Garh Waterfall", 2, 30), ("Ram Jhula", 1, 0)],
    "pune": [("Shaniwar Wada", 1.5, 25), ("Aga Khan Palace", 1.5, 25), ("Sinhagad Fort", 3, 50), ("Raja Dinkar Kelkar Museum", 1.5, 100), ("Parvati Hill", 1.5, 0)],
    "kolkata": [("Victoria Memorial", 2, 30), ("Howrah Bridge and flower market", 1.5, 0), ("Indian Museum", 2, 50), ("Dakshineswar Kali Temple", 2, 0), ("Prinsep Ghat", 1.5, 0)],
}

_ALIASES = {
    "old goa": "goa", "panaji": "goa", "panjim": "goa", "new delhi": "delhi", "ncr": "delhi",
    "bangalore": "bengaluru", "blr": "bengaluru", "mysore": "mysuru", "bombay": "mumbai", "cochin": "kochi",
    "madras": "chennai", "calcutta": "kolkata", "banaras": "varanasi", "kashi": "varanasi", "poona": "pune",
}

_GEOCODED: dict[str, dict[str, Any]] = {}


def find_known_city(text: str) -> str | None:
    """The key of the first known city named in the text, or None."""
    lower = (text or "").lower()
    best: tuple[int, str] | None = None
    for needle, key in [*_ALIASES.items(), *((k, k) for k in DESTINATIONS)]:
        match = re.search(rf"\b{re.escape(needle)}\b", lower)
        if match and (best is None or match.start() < best[0]):
            best = (match.start(), key)
    return best[1] if best else None


def known_cities(text: str) -> set[str]:
    """Every known city named in the text."""
    lower = (text or "").lower()
    return {key for needle, key in [*_ALIASES.items(), *((k, k) for k in DESTINATIONS)] if re.search(rf"\b{re.escape(needle)}\b", lower)}


# Holiday names the place search doesn't know, or puts somewhere else: the town to look up instead.
_LOOK_UP_AS = {
    "coorg": "Madikeri", "kodagu": "Madikeri", "alleppey": "Alappuzha", "wayanad": "Kalpatta", "pondicherry": "Puducherry",
    "kutch": "Bhuj", "rann of kutch": "Bhuj", "spiti": "Spiti", "spiti valley": "Spiti",
}


def resolve_destination(city: str) -> dict[str, Any] | None:
    """Coordinates for a place in India: a known hub, else a live lookup. None when it can't be found."""
    raw = (city or "").strip()
    if not raw:
        return None
    known = find_known_city(raw)
    if known:
        return DESTINATIONS[known]
    key = raw.lower()
    if key in _GEOCODED:
        return _GEOCODED[key]
    try:
        with httpx.Client(timeout=3.5) as client:
            resp = client.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": _LOOK_UP_AS.get(key, raw), "count": 1, "language": "en", "format": "json", "countryCode": "IN"},
            )
            results = (resp.json().get("results") or []) if resp.status_code == 200 else []
        if results:
            lat, lon = float(results[0]["latitude"]), float(results[0]["longitude"])
            _GEOCODED[key] = {
                "name": raw.title() if key in _LOOK_UP_AS else results[0].get("name") or raw.title(),
                "lat": lat,
                "lon": lon,
                "bbox": (round(lat - 0.5, 3), round(lon - 0.5, 3), round(lat + 0.5, 3), round(lon + 0.5, 3)),
            }
            return _GEOCODED[key]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.info("Could not look up %s: %s", raw, type(exc).__name__)
    return None


def same_place(a: str, b: str) -> bool:
    key_a, key_b = find_known_city(a) or (a or "").strip().lower(), find_known_city(b) or (b or "").strip().lower()
    return bool(key_a) and key_a == key_b


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def nearest_airport(place: dict[str, Any]) -> str:
    """The code of the place's own airport, else the closest one we know."""
    if place.get("iata"):
        return place["iata"]
    hubs = [d for d in DESTINATIONS.values() if d.get("iata")]
    return min(hubs, key=lambda d: distance_km(place["lat"], place["lon"], d["lat"], d["lon"]))["iata"]


# mode: (average km/h door to door, extra hours, fixed INR per person, INR per km per person)
_TRAVEL = {
    "FLIGHT": (650, 1.0, 2600, 2.4),
    "TRAIN": (55, 0.5, 150, 1.3),
    "BUS": (45, 0.5, 100, 1.7),
    "CAR": (52, 0.5, 200, 4.5),
}
UNKNOWN_DISTANCE_KM = 500.0


def travel_estimate(origin: str, destination: str, mode: str) -> dict[str, Any]:
    """Distance-based time and fare for one person. An estimate, and labelled as one wherever it is shown."""
    a, b = resolve_destination(origin), resolve_destination(destination)
    km = distance_km(a["lat"], a["lon"], b["lat"], b["lon"]) if a and b else UNKNOWN_DISTANCE_KM
    travelled = km if mode == "FLIGHT" else km * 1.3  # roads and rails wind
    speed, extra, fixed, per_km = _TRAVEL[mode]
    hours = max(1.0, round((travelled / speed + extra) * 4) / 4)
    return {
        "distance_km": round(travelled), "hours": hours, "fare_inr": float(round((fixed + per_km * travelled) / 50) * 50),
        "distance_known": bool(a and b),
    }
