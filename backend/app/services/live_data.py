"""Free live lookups that need no key: sights near a city, and currency rates."""
import logging
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger("yatra.live_data")

_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL_SECS = 300.0


def _get_cached(key: str) -> Any | None:
    item = _CACHE.get(key)
    if not item:
        return None
    ts, val = item
    if time.time() - ts < _CACHE_TTL_SECS:
        return val
    _CACHE.pop(key, None)
    return None


def _set_cached(key: str, val: Any) -> None:
    _CACHE[key] = (time.time(), val)


# Wikipedia articles near a city that nobody would travel to see.
_NOT_A_SIGHT = re.compile(r"\b(?:constituency|railway|station|metro|district|taluka?|tehsil|division|school|college|university|hospital|airport|municipal\w*|corporation|election|company|battle|siege|bombings?|attacks?)\b", re.I)


def fetch_live_city_places(
    city_name: str,
    lat: float | None = None,
    lon: float | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """Fetch live destination summary + real attractions/restaurants via Wikipedia & OSM Overpass."""
    clean_city = (city_name or "").strip() or "Goa"
    cache_key = f"places:{clean_city.lower()}:{lat}:{lon}:{limit}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    headers = {"User-Agent": "YatraTravelBot/2.0"}
    guide_summary = ""
    guide_url = ""
    places: list[dict[str, Any]] = []

    with httpx.Client(timeout=9.0, headers=headers) as client:
        # 1) Wikipedia / Wikivoyage city summary (no API key)
        try:
            wiki_resp = client.get(
                f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(clean_city.replace(' ', '_'))}",
                follow_redirects=True,
            )
            if wiki_resp.status_code == 200:
                wdata = wiki_resp.json()
                guide_summary = (wdata.get("extract") or "").strip()[:500]
                guide_url = ((wdata.get("content_urls") or {}).get("desktop") or {}).get("page") or ""
                if lat is None and isinstance(wdata.get("coordinates"), dict):
                    lat = float(wdata["coordinates"].get("lat"))
                    lon = float(wdata["coordinates"].get("lon"))
        except Exception as exc:
            logger.debug("Wikipedia summary failed for %s: %s", clean_city, exc)

        # 2) OpenStreetMap Overpass API for live attractions, museums, monuments, restaurants
        if lat is not None and lon is not None:
            # Areas as well as points: big monuments are drawn as outlines. A wikidata tag marks the notable ones.
            overpass_query = (
                "[out:json][timeout:8];("
                f'nwr(around:9000,{lat},{lon})["tourism"~"^(attraction|museum)$"]["wikidata"]["name"];'
                f'nwr(around:9000,{lat},{lon})["historic"~"^(monument|fort|palace|castle|tomb|temple)$"]["wikidata"]["name"];'
                f");out tags center {limit * 3};"
            )
            try:
                ov_resp = client.post(
                    "https://overpass-api.de/api/interpreter",
                    data={"data": overpass_query},
                )
                if ov_resp.status_code == 200:
                    seen_names: set[str] = set()
                    for el in ov_resp.json().get("elements") or []:
                        tags = el.get("tags") or {}
                        name = (tags.get("name:en") or tags.get("name") or "").strip()
                        if len(name) < 3 or "statue" in name.lower() or name.lower() in seen_names:
                            continue
                        seen_names.add(name.lower())
                        center = el.get("center") or {}
                        plat = el.get("lat") or center.get("lat")
                        plon = el.get("lon") or center.get("lon")
                        cat = tags.get("tourism") or tags.get("historic") or tags.get("amenity") or "attraction"
                        places.append({
                            "name": name,
                            "category": str(cat).replace("_", " ").title(),
                            "lat": float(plat) if plat is not None else None,
                            "lon": float(plon) if plon is not None else None,
                            "source": "OpenStreetMap Overpass (Live)",
                        })
                        if len(places) >= limit:
                            break
            except Exception as exc:
                logger.debug("Overpass POI lookup failed for %s: %s", clean_city, exc)

        # 3) Wikipedia articles nearby, when Overpass is slow or finds little
        if len(places) < limit and lat is not None and lon is not None:
            seen_names = {p["name"].lower() for p in places}
            try:
                geo_resp = client.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "list": "geosearch",
                        "gscoord": f"{lat}|{lon}",
                        "gsradius": 10000,
                        "gslimit": limit * 2,
                        "format": "json",
                    },
                )
                if geo_resp.status_code == 200:
                    for item in (geo_resp.json().get("query") or {}).get("geosearch") or []:
                        title = (item.get("title") or "").strip()
                        if len(title) < 3 or title.lower() in seen_names or _NOT_A_SIGHT.search(title):
                            continue
                        seen_names.add(title.lower())
                        places.append({
                            "name": title,
                            "category": "Landmark / Heritage",
                            "lat": float(item["lat"]) if item.get("lat") is not None else None,
                            "lon": float(item["lon"]) if item.get("lon") is not None else None,
                            "source": "Wikipedia Geosearch (Live)",
                        })
                        if len(places) >= limit:
                            break
            except Exception as exc:
                logger.debug("Wikipedia geosearch failed for %s: %s", clean_city, exc)

    result = {
        "city": clean_city,
        "summary": guide_summary,
        "guide_url": guide_url,
        "total_found": len(places),
        "available": bool(places or guide_summary),
        "source": "Wikipedia + OpenStreetMap Overpass (Zero-Key Real-Time)",
        "places": places,
    }
    if result["available"]:  # an outage should not be remembered
        _set_cached(cache_key, result)
    return result


def fetch_live_fx_to_inr(currency: str) -> dict[str, Any]:
    """Fetch real-time currency conversion rate to INR using Frankfurter (ECB)."""
    code = (currency or "INR").strip().upper()
    if code == "INR":
        return {"currency": "INR", "fx_to_inr": 1.0, "source": "base_currency", "available": True}
    cache_key = f"fx:{code}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    try:
        with httpx.Client(timeout=4.0, follow_redirects=True) as client:
            resp = client.get(
                "https://api.frankfurter.dev/v1/latest",
                params={"from": code, "to": "INR"},
            )
            resp.raise_for_status()
            data = resp.json()
            rate = float((data.get("rates") or {})["INR"])
            res = {
                "currency": code,
                "fx_to_inr": round(rate, 4),
                "date": data.get("date"),
                "source": "Frankfurter ECB (Zero-Key Real-Time)",
                "available": True,
            }
            _set_cached(cache_key, res)
            return res
    except Exception as exc:
        logger.warning("Currency lookup failed: %s", type(exc).__name__)
        return {
            "currency": code,
            "fx_to_inr": None,
            "source": "fx_unavailable",
            "available": False,
        }
