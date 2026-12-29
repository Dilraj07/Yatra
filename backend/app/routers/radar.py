import logging
import time
from typing import Any
import httpx
from fastapi import APIRouter, Depends, Query

from app.core.config import settings
from app.core.exceptions import DomainError, NotFoundError
from app.core.security import get_current_user
from app.core.timeutil import ist_today, parse_day
from app.services import live_data, places

logger = logging.getLogger("yatra.radar")

router = APIRouter(prefix="/api/radar", tags=["Live Real-Time Travel Radar (Zero-Auth)"])

# In-memory TTL Cache to avoid hammering open APIs and ensure sub-millisecond responses
_CACHE: dict[str, tuple[float, Any]] = {}
CACHE_TTL_SECS = 15.0


# Searches cost money, so results are kept for ten minutes and only signed-in travelers can search.
PRICE_CACHE_SECS = 600.0


def _place(city: str) -> dict[str, Any]:
    found = places.resolve_destination(city)
    if not found:
        raise NotFoundError(f"I couldn't find '{city.strip()[:40]}' in India. Check the spelling or try a nearby city.")
    return found


def _future_day(value: str, label: str) -> str:
    day = parse_day(value)
    if not day or day < ist_today():
        raise DomainError(f"Choose a {label} from today onwards.")
    return day.isoformat()


def _search_failed(exc: Exception) -> str:
    """A message without the exception text, which can contain the search URL and its key."""
    code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
    logger.warning("Price search failed: %s", f"HTTP {code}" if code else type(exc).__name__)
    if code in (401, 403):
        return "Live prices are off: the search key was not accepted."
    if code == 429:
        return "The monthly limit for live price searches has been reached."
    return "Live prices could not be reached just now. Please try again in a minute."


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
    city: str = Query(..., min_length=2, max_length=60, description="City to track flights for"),
):
    """
    Live real-time aircraft radar powered by OpenSky Network.
    No key or sign-in needed.
    """
    cache_key = f"flights_{city.lower()}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    dest = _place(city)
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
        logger.warning("OpenSky fetch failed: %s", type(exc).__name__)

    result = {
        "city": dest["name"],
        "total_tracked": len(aircraft_list),
        "source": "OpenSky Network (Public Unauthenticated Airspace Telemetry)",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "available": available,
        "flights": aircraft_list,
    }
    _set_cached(cache_key, result)
    return result


@router.get("/hotels")
def get_live_hotels(
    city: str = Query(..., min_length=2, max_length=60, description="City to search hotels in"),
):
    """
    Live real hotels search powered by OpenStreetMap / Photon Geocoding.
    No key or sign-in needed.
    """
    cache_key = f"hotels_{city.lower()}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    dest = _place(city)
    city_name = dest["name"]
    hotels_list = []
    available = False

    # Photon / OpenStreetMap Query (No key required)
    url = "https://photon.komoot.io/api/"
    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(url, params={
                "q": f"hotel {city_name}", "limit": 30, "lat": dest["lat"], "lon": dest["lon"], "osm_tag": "tourism",
            }, headers={"User-Agent": "YatraRVCE/1.0"})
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
                    # The search matches names, so "Hotel Manali" in Delhi comes back too. Keep only places that are really here.
                    if places.distance_km(dest["lat"], dest["lon"], coords[1], coords[0]) > 40:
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
        logger.warning("Photon hotel lookup failed: %s", type(exc).__name__)

    result = {
        "city": city_name,
        "total_found": len(hotels_list),
        "source": "OpenStreetMap / Photon (Public Unauthenticated POI Data)",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "available": available,
        "hotels": hotels_list[:8],
    }
    _set_cached(cache_key, result)
    return result


@router.get("/weather")
def get_live_weather(
    city: str = Query(..., min_length=2, max_length=60, description="City to get live weather for"),
):
    """
    Live real-time weather powered by Open-Meteo.
    No key or sign-in needed.
    """
    dest = _place(city)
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
        logger.warning("Weather fetch failed: %s", type(exc).__name__)

    result = {
        "city": dest["name"],
        "coordinates": {"lat": dest["lat"], "lon": dest["lon"]},
        "available": weather_data is not None,
        "weather": weather_data,
    }
    _set_cached(cache_key, result)
    return result


@router.get("/flight-prices")
def get_live_flight_prices(
    origin: str = Query(..., min_length=2, max_length=60, description="City the traveler leaves from"),
    destination: str = Query(..., min_length=2, max_length=60, description="City to fly to"),
    outbound_date: str = Query(..., description="YYYY-MM-DD"),
    _user: dict[str, Any] = Depends(get_current_user),
):
    outbound_date = _future_day(outbound_date, "departure date")
    origin_code, dest_code = places.nearest_airport(_place(origin)), places.nearest_airport(_place(destination))
    if origin_code == dest_code:
        raise DomainError("Those two places share the same airport, so there is no flight to search for.")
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
            "message": "Live fares are off. Add SERPAPI_API_KEY to backend/.env to turn them on.",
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
        with httpx.Client(timeout=25.0) as client:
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
        return {
            "configured": True,
            "source": "serpapi_error",
            "origin": origin_code,
            "destination": dest_code,
            "outbound_date": outbound_date,
            "currency": "INR",
            "flights": [],
            "message": _search_failed(exc),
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
    _CACHE[cache_key] = (time.time() + PRICE_CACHE_SECS - CACHE_TTL_SECS, result)  # 10-min TTL for fare search
    return result


@router.get("/hotel-prices")
def get_live_hotel_prices(
    city: str = Query(..., min_length=2, max_length=60),
    check_in_date: str = Query(..., description="YYYY-MM-DD"),
    check_out_date: str = Query(..., description="YYYY-MM-DD"),
    _user: dict[str, Any] = Depends(get_current_user),
):
    check_in_date = _future_day(check_in_date, "check-in date")
    check_out_date = _future_day(check_out_date, "check-out date")
    if check_out_date <= check_in_date:
        raise DomainError("Check-out must be after check-in.")
    city_name = _place(city)["name"]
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
            "message": "Live hotel prices are off. Add SERPAPI_API_KEY to backend/.env to turn them on.",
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
        with httpx.Client(timeout=25.0) as client:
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
        return {
            "configured": True,
            "source": "serpapi_error",
            "city": city_name,
            "check_in_date": check_in_date,
            "check_out_date": check_out_date,
            "currency": "INR",
            "hotels": [],
            "message": _search_failed(exc),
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
    _CACHE[cache_key] = (time.time() + PRICE_CACHE_SECS - CACHE_TTL_SECS, result)  # 10-min TTL for hotel rates
    return result


@router.get("/places")
def get_live_places(
    city: str = Query(..., min_length=2, max_length=60),
    limit: int = Query(8, ge=1, le=20),
):
    """Sights near a city, from OpenStreetMap and Wikipedia."""
    dest = _place(city)
    return live_data.fetch_live_city_places(dest["name"], lat=dest["lat"], lon=dest["lon"], limit=limit)


@router.get("/fx")
def get_live_fx_rate(currency: str = Query("INR", pattern="^[A-Za-z]{3}$")):
    """How many rupees one unit of a currency is worth (European Central Bank daily rate)."""
    return live_data.fetch_live_fx_to_inr(currency)
