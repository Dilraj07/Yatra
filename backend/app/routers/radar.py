import logging
import time
from typing import Any
import httpx
from fastapi import APIRouter, Query

from app.core.config import settings

logger = logging.getLogger("yatra.radar")

router = APIRouter(prefix="/api/radar", tags=["Live Real-Time Travel Radar (Zero-Auth)"])

# In-memory TTL Cache to avoid hammering open APIs and ensure sub-millisecond responses
_CACHE: dict[str, tuple[float, Any]] = {}
CACHE_TTL_SECS = 15.0

# Canonical Coordinates for popular travel hubs
DESTINATIONS = {
    "goa": {
        "name": "Goa",
        "lat": 15.2993,
        "lon": 74.1240,
        "bbox": (14.5, 73.5, 16.0, 74.5),
    },
    "agra": {
        "name": "Agra",
        "lat": 27.1767,
        "lon": 78.0081,
        "bbox": (26.8, 77.5, 27.6, 78.5),
    },
    "bengaluru": {
        "name": "Bengaluru",
        "lat": 12.9716,
        "lon": 77.5946,
        "bbox": (12.5, 77.0, 13.5, 78.0),
    },
    "delhi": {
        "name": "Delhi / NCR",
        "lat": 28.6139,
        "lon": 77.2090,
        "bbox": (28.2, 76.8, 29.0, 77.6),
    },
    "jaipur": {
        "name": "Jaipur",
        "lat": 26.9124,
        "lon": 75.7873,
        "bbox": (26.4, 75.2, 27.4, 76.4),
    },
    "jaipur": {
        "name": "Jaipur",
        "lat": 26.9124,
        "lon": 75.7873,
        "bbox": (26.5, 75.3, 27.3, 76.2),
        "typical_hotels": [
            {"name": "Rambagh Palace", "locality": "Bhawani Singh Rd, Jaipur", "stars": 5, "est_cost_inr": 26000, "lat": 26.8982, "lon": 75.8082},
            {"name": "ITC Rajputana", "locality": "Palace Rd, Jaipur", "stars": 5, "est_cost_inr": 8800, "lat": 26.9195, "lon": 75.7924},
            {"name": "Zostel Jaipur", "locality": "MI Rd, Jaipur", "stars": 3, "est_cost_inr": 1400, "lat": 26.9175, "lon": 75.8180},
        ],
    },
    "mumbai": {
        "name": "Mumbai",
        "lat": 19.0760,
        "lon": 72.8777,
        "bbox": (18.8, 72.7, 19.4, 73.1),
        "typical_hotels": [
            {"name": "The Taj Mahal Palace", "locality": "Colaba, Mumbai", "stars": 5, "est_cost_inr": 22000, "lat": 18.9217, "lon": 72.8332},
            {"name": "Trident Nariman Point", "locality": "Marine Drive, Mumbai", "stars": 5, "est_cost_inr": 14000, "lat": 18.9277, "lon": 72.8213},
        ],
    },
    "hampi": {
        "name": "Hampi",
        "lat": 15.3350,
        "lon": 76.4600,
        "bbox": (15.1, 76.2, 15.5, 76.7),
        "typical_hotels": [
            {"name": "Evolve Back Kamalapura Palace", "locality": "Kamalapura, Hampi", "stars": 5, "est_cost_inr": 18500, "lat": 15.2980, "lon": 76.4730},
            {"name": "Heritage Resort Hampi", "locality": "Hospet Rd, Hampi", "stars": 4, "est_cost_inr": 5200, "lat": 15.2910, "lon": 76.4180},
        ],
    },
    "udaipur": {
        "name": "Udaipur",
        "lat": 24.5854,
        "lon": 73.7125,
        "bbox": (24.3, 73.4, 24.9, 74.0),
        "typical_hotels": [
            {"name": "Taj Lake Palace", "locality": "Pichola, Udaipur", "stars": 5, "est_cost_inr": 32000, "lat": 24.5754, "lon": 73.6800},
            {"name": "Trident Udaipur", "locality": "Haridasji Ki Magri, Udaipur", "stars": 5, "est_cost_inr": 10500, "lat": 24.5740, "lon": 73.6660},
        ],
    },
    "kochi": {
        "name": "Kochi",
        "lat": 9.9312,
        "lon": 76.2673,
        "bbox": (9.7, 76.1, 10.2, 76.5),
        "typical_hotels": [
            {"name": "Brunton Boatyard", "locality": "Fort Kochi, Kochi", "stars": 5, "est_cost_inr": 11500, "lat": 9.9682, "lon": 76.2450},
            {"name": "Grand Hyatt Kochi Bolgatty", "locality": "Bolgatty Island, Kochi", "stars": 5, "est_cost_inr": 12500, "lat": 9.9922, "lon": 76.2690},
        ],
    },
    "manali": {
        "name": "Manali",
        "lat": 32.2432,
        "lon": 77.1892,
        "bbox": (32.0, 76.9, 32.5, 77.4),
        "typical_hotels": [
            {"name": "Span Resort and Spa", "locality": "Kullu Manali Hwy, Manali", "stars": 5, "est_cost_inr": 9800, "lat": 32.1422, "lon": 77.1755},
            {"name": "The Himalayan", "locality": "Hadimba Rd, Manali", "stars": 4, "est_cost_inr": 6400, "lat": 32.2410, "lon": 77.1835},
        ],
    },
    "varanasi": {
        "name": "Varanasi",
        "lat": 25.3176,
        "lon": 82.9739,
        "bbox": (25.1, 82.8, 25.5, 83.2),
        "typical_hotels": [
            {"name": "BrijRama Palace", "locality": "Darbhanga Ghat, Varanasi", "stars": 5, "est_cost_inr": 18000, "lat": 25.3068, "lon": 83.0103},
            {"name": "Taj Ganges Varanasi", "locality": "Nadesar Palace Grounds", "stars": 5, "est_cost_inr": 11000, "lat": 25.3324, "lon": 82.9896},
        ],
    },
    "hyderabad": {
        "name": "Hyderabad",
        "lat": 17.3850,
        "lon": 78.4867,
        "bbox": (17.1, 78.2, 17.7, 78.8),
        "typical_hotels": [
            {"name": "Taj Falaknuma Palace", "locality": "Engine Bowli, Hyderabad", "stars": 5, "est_cost_inr": 29000, "lat": 17.3314, "lon": 78.4675},
        ],
    },
    "chennai": {
        "name": "Chennai",
        "lat": 13.0827,
        "lon": 80.2707,
        "bbox": (12.8, 80.0, 13.3, 80.5),
        "typical_hotels": [
            {"name": "ITC Grand Chola", "locality": "Guindy, Chennai", "stars": 5, "est_cost_inr": 12000, "lat": 13.0108, "lon": 80.2206},
        ],
    },
}


def _resolve_destination(city: str) -> dict[str, Any]:
    """Resolve city to known hub or live Open-Meteo geocoded bbox."""
    raw = (city or "").strip()
    key = raw.lower()
    if not key:
        return DEFAULT_DEST
    if key in DESTINATIONS:
        return DESTINATIONS[key]
    for k, val in DESTINATIONS.items():
        if k in key or val["name"].lower() in key:
            return val

    cache_key = f"geo_{key}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    try:
        with httpx.Client(timeout=3.5) as client:
            resp = client.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": raw, "count": 1, "language": "en", "format": "json"},
            )
            if resp.status_code == 200:
                results = resp.json().get("results") or []
                if results:
                    r0 = results[0]
                    lat = float(r0["latitude"])
                    lon = float(r0["longitude"])
                    resolved = {
                        "name": r0.get("name") or raw.title(),
                        "lat": lat,
                        "lon": lon,
                        "bbox": (round(lat - 0.5, 3), round(lon - 0.5, 3), round(lat + 0.5, 3), round(lon + 0.5, 3)),
                        "typical_hotels": [],
                    }
                    _set_cached(cache_key, resolved)
                    return resolved
    except Exception as exc:
        logger.debug("Open-Meteo geocoding failed for %s: %s", raw, exc)

    return {
        "name": raw.title(),
        "lat": DEFAULT_DEST["lat"],
        "lon": DEFAULT_DEST["lon"],
        "bbox": DEFAULT_DEST["bbox"],
        "typical_hotels": DEFAULT_DEST["typical_hotels"],
    }


def _get_cached(key: str) -> Any | None:
    if key in _CACHE:
        ts, val = _CACHE[key]
        if time.time() - ts < CACHE_TTL_SECS:
            return val
    return None


def _set_cached(key: str, val: Any) -> None:
    _CACHE[key] = (time.time(), val)


def _detect_airline(callsign: str) -> dict[str, str]:
    cs = (callsign or "").strip().upper()
    if cs.startswith("IGO") or cs.startswith("6E"):
        return {"airline": "IndiGo", "code": "6E", "color": "#1e40af"}
    if cs.startswith("AIC") or cs.startswith("AI"):
        return {"airline": "Air India", "code": "AI", "color": "#dc2626"}
    if cs.startswith("AXB") or cs.startswith("IX"):
        return {"airline": "Air India Express", "code": "IX", "color": "#ea580c"}
    if cs.startswith("SEJ") or cs.startswith("SG"):
        return {"airline": "SpiceJet", "code": "SG", "color": "#c2410c"}
    if cs.startswith("AKJ") or cs.startswith("QP"):
        return {"airline": "Akasa Air", "code": "QP", "color": "#f97316"}
    if cs.startswith("VTI") or cs.startswith("UK"):
        return {"airline": "Vistara", "code": "UK", "color": "#581c87"}
    return {"airline": "Commercial Airliner", "code": cs[:3] or "FLT", "color": "#475569"}


@router.get("/flights")
def get_live_flights(
    city: str = Query("goa", description="City to track flights for"),
):
    """
    Live real-time aircraft radar powered by OpenSky Network.
    Requires ZERO API keys, ZERO login, and is completely free.
    """
    cache_key = f"flights_{city.lower()}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    dest = _resolve_destination(city)
    lamin, lomin, lamax, lomax = dest["bbox"]

    # OpenSky Network live query (No key required)
    url = f"https://opensky-network.org/api/states/all?lamin={lamin}&lomin={lomin}&lamax={lamax}&lomax={lomax}"
    aircraft_list = []
    available = False

    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(url, headers={"User-Agent": "YatraRVCE/1.0 (academic demo)"})
            if resp.status_code == 200:
                raw_states = resp.json().get("states") or []
                available = True
                for s in raw_states[:12]:
                    icao24, cs, country, _, _, lon, lat, baro_alt, on_ground, velocity, heading, vert_rate = s[:12]
                    callsign = (cs or "").strip()
                    if not callsign:
                        continue
                    carrier = _detect_airline(callsign)
                    alt_m = baro_alt or 0
                    speed_kmh = int((velocity or 0) * 3.6)
                    status_text = "Cruising"
                    if (vert_rate or 0) > 1.5:
                        status_text = "Climbing"
                    elif (vert_rate or 0) < -1.5:
                        status_text = "Descending"
                    elif on_ground:
                        status_text = "On Ground / Taxi"

                    aircraft_list.append({
                        "icao24": icao24,
                        "callsign": callsign,
                        "airline": carrier["airline"],
                        "airline_code": carrier["code"],
                        "badge_color": carrier["color"],
                        "origin_country": country,
                        "lat": lat,
                        "lon": lon,
                        "altitude_feet": int(alt_m * 3.28084),
                        "altitude_meters": int(alt_m),
                        "speed_kmh": speed_kmh,
                        "heading_deg": int(heading or 0),
                        "status": status_text,
                        "live_source": "OpenSky Network (Live Radar)",
                    })
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        logger.warning("OpenSky fetch failed: %s", exc)

    result = {
        "city": dest["name"],
        "total_tracked": len(aircraft_list),
        "source": "OpenSky Network (Public Unauthenticated Airspace Telemetry)",
        "auth_required": False,
        "cost": "100% Free Open API",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "available": available,
        "flights": aircraft_list,
    }
    _set_cached(cache_key, result)
    return result


@router.get("/hotels")
def get_live_hotels(
    city: str = Query("goa", description="City to search hotels in"),
):
    """
    Live real hotels search powered by OpenStreetMap / Photon Geocoding.
    Requires ZERO API keys, ZERO login, and is completely free.
    """
    cache_key = f"hotels_{city.lower()}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    dest = _resolve_destination(city)
    city_name = dest["name"]
    hotels_list = []
    available = False

    # Photon / OpenStreetMap Query (No key required)
    url = "https://photon.komoot.io/api/"
    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(url, params={"q": f"hotel {city_name}", "limit": 6}, headers={"User-Agent": "YatraRVCE/1.0"})
            if resp.status_code == 200:
                features = resp.json().get("features") or []
                available = True
                for f in features:
                    props = f.get("properties") or {}
                    name = props.get("name")
                    if not name or len(name) < 3:
                        continue
                    coords = f.get("geometry", {}).get("coordinates") or []
                    if len(coords) < 2 or props.get("countrycode") not in (None, "IN"):
                        continue
                    if props.get("osm_value") not in ("hotel", "guest_house", "hostel", "motel", "resort", "apartment"):
                        continue
                    locality = props.get("city") or props.get("district") or props.get("state") or city_name
                    
                    hotels_list.append({
                        "name": name,
                        "locality": f"{locality}, India",
                        "lat": coords[1],
                        "lon": coords[0],
                        "live_source": "OpenStreetMap / Photon",
                    })
    except (httpx.HTTPError, ValueError, TypeError, IndexError) as exc:
        logger.warning("Photon hotel lookup failed: %s", exc)

    result = {
        "city": city_name,
        "total_found": len(hotels_list),
        "source": "OpenStreetMap / Photon (Public Unauthenticated POI Data)",
        "auth_required": False,
        "cost": "100% Free Open API",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "available": available,
        "hotels": hotels_list,
    }
    _set_cached(cache_key, result)
    return result


@router.get("/weather")
def get_live_weather(
    city: str = Query("goa", description="City to get live weather for"),
):
    """
    Live real-time weather powered by Open-Meteo.
    Requires ZERO API keys, ZERO login, and is completely free.
    """
    dest = _resolve_destination(city)
    cache_key = f"weather_{city.lower()}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    url = f"https://api.open-meteo.com/v1/forecast?latitude={dest['lat']}&longitude={dest['lon']}&current_weather=true"
    weather_data = None

    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(url)
            cw = resp.raise_for_status().json().get("current_weather") or {}
            if all(cw.get(field) is not None for field in ("temperature", "windspeed", "weathercode")):
                temp = cw["temperature"]
                wind = cw["windspeed"]
                code = cw["weathercode"]
                cond = "Clear Skies" if code == 0 else "Partly Cloudy" if code in (1, 2, 3) else "Overcast / Light Rain"
                weather_data = {
                    "temperature_c": temp,
                    "windspeed_kmh": wind,
                    "condition": cond,
                    "time": cw.get("time"),
                    "source": "Open-Meteo",
                }
    except Exception as exc:
        logger.warning("Open-Meteo weather fetch timed out: %s", exc)

    result = {
        "city": dest["name"],
        "coordinates": {"lat": dest["lat"], "lon": dest["lon"]},
        "available": weather_data is not None,
        "weather": weather_data,
        "auth_required": False,
        "cost": "100% Free Open API",
    }
    _set_cached(cache_key, result)
    return result


@router.get("/flight-prices")
def get_live_flight_prices(
    origin: str = Query("DEL", min_length=3, max_length=3),
    destination: str = Query("GOI", min_length=3, max_length=3),
    outbound_date: str = Query(..., description="YYYY-MM-DD"),
):
    origin_code = origin.strip().upper()
    dest_code = destination.strip().upper()
    cache_key = f"flight_prices_{origin_code}_{dest_code}_{outbound_date}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    if not settings.serpapi_api_key:
        return {
            "configured": False,
            "source": "unconfigured",
            "origin": origin_code,
            "destination": dest_code,
            "outbound_date": outbound_date,
            "currency": "INR",
            "flights": [],
            "message": "Set SERPAPI_API_KEY in backend/.env to fetch live Indian flight fares.",
        }

    params = {
        "engine": "google_flights",
        "departure_id": origin_code,
        "arrival_id": dest_code,
        "outbound_date": outbound_date,
        "currency": "INR",
        "hl": "en",
        "type": "2",
        "api_key": settings.serpapi_api_key,
    }
    flights: list[dict[str, Any]] = []
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get("https://serpapi.com/search.json", params=params)
            resp.raise_for_status()
            data = resp.json()
            for bucket in (data.get("best_flights") or []) + (data.get("other_flights") or []):
                segs = bucket.get("flights") or []
                if not segs:
                    continue
                first, last = segs[0], segs[-1]
                flights.append({
                    "airline": first.get("airline") or "Carrier",
                    "flight_number": first.get("flight_number") or "",
                    "departure_airport": (first.get("departure_airport") or {}).get("id") or origin_code,
                    "departure_time": (first.get("departure_airport") or {}).get("time") or "",
                    "arrival_airport": (last.get("arrival_airport") or {}).get("id") or dest_code,
                    "arrival_time": (last.get("arrival_airport") or {}).get("time") or "",
                    "duration_min": bucket.get("total_duration"),
                    "stops": max(0, len(segs) - 1),
                    "price_inr": bucket.get("price"),
                    "airline_logo": bucket.get("airline_logo") or first.get("airline_logo"),
                    "source": "serpapi_google_flights",
                })
    except Exception as exc:
        logger.warning("SerpApi Google Flights fetch failed: %s", exc)
        return {
            "configured": True,
            "source": "serpapi_error",
            "origin": origin_code,
            "destination": dest_code,
            "outbound_date": outbound_date,
            "currency": "INR",
            "flights": [],
            "message": f"Live fare lookup failed: {exc}",
        }

    result = {
        "configured": True,
        "source": "serpapi_google_flights",
        "origin": origin_code,
        "destination": dest_code,
        "outbound_date": outbound_date,
        "currency": "INR",
        "flights": flights,
    }
    _CACHE[cache_key] = (time.time() + 585.0, result)  # 10-min TTL for fare search
    return result


@router.get("/hotel-prices")
def get_live_hotel_prices(
    city: str = Query("Goa", min_length=2, max_length=60),
    check_in_date: str = Query(..., description="YYYY-MM-DD"),
    check_out_date: str = Query(..., description="YYYY-MM-DD"),
):
    city_name = city.strip().title()
    cache_key = f"hotel_prices_{city_name.lower()}_{check_in_date}_{check_out_date}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    if not settings.serpapi_api_key:
        return {
            "configured": False,
            "source": "unconfigured",
            "city": city_name,
            "check_in_date": check_in_date,
            "check_out_date": check_out_date,
            "currency": "INR",
            "hotels": [],
            "message": "Set SERPAPI_API_KEY in backend/.env to fetch live Indian hotel prices.",
        }

    params = {
        "engine": "google_hotels",
        "q": f"{city_name} hotels",
        "check_in_date": check_in_date,
        "check_out_date": check_out_date,
        "currency": "INR",
        "hl": "en",
        "api_key": settings.serpapi_api_key,
    }
    hotels: list[dict[str, Any]] = []
    try:
        with httpx.Client(timeout=12.0) as client:
            resp = client.get("https://serpapi.com/search.json", params=params)
            resp.raise_for_status()
            data = resp.json()
            for prop in data.get("properties") or []:
                rate = prop.get("rate_per_night") or {}
                total = prop.get("total_rate") or {}
                gps = prop.get("gps_coordinates") or {}
                price_inr = rate.get("extracted_lowest") or rate.get("extracted_display_price")
                total_inr = total.get("extracted_lowest") or total.get("extracted_display_price")
                hotels.append({
                    "name": prop.get("name") or "Hotel",
                    "hotel_class": prop.get("hotel_class") or prop.get("type") or "",
                    "rating": prop.get("overall_rating"),
                    "reviews": prop.get("reviews"),
                    "price_per_night_inr": price_inr,
                    "total_rate_inr": total_inr,
                    "lat": gps.get("latitude"),
                    "lon": gps.get("longitude"),
                    "link": prop.get("link") or "",
                    "source": "serpapi_google_hotels",
                })
    except Exception as exc:
        logger.warning("SerpApi Google Hotels fetch failed: %s", exc)
        return {
            "configured": True,
            "source": "serpapi_error",
            "city": city_name,
            "check_in_date": check_in_date,
            "check_out_date": check_out_date,
            "currency": "INR",
            "hotels": [],
            "message": f"Live hotel lookup failed: {exc}",
        }

    result = {
        "configured": True,
        "source": "serpapi_google_hotels",
        "city": city_name,
        "check_in_date": check_in_date,
        "check_out_date": check_out_date,
        "currency": "INR",
        "hotels": hotels,
    }
    _CACHE[cache_key] = (time.time() + 585.0, result)  # 10-min TTL for hotel rates
    return result

