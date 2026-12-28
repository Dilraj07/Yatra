from html.parser import HTMLParser
import ipaddress
import logging
import re
import socket
import time
from typing import Any
from urllib.parse import quote, urlparse

import httpx

logger = logging.getLogger("yatra.live_scraper")

_SCRAPE_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL_SECS = 300.0


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in ("script", "style", "noscript", "svg"):
            self._skip_depth += 1
        elif lower == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in ("script", "style", "noscript", "svg") and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower == "title":
            self._in_title = False
        elif lower in ("p", "h1", "h2", "h3", "h4", "li", "br", "tr", "div"):
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = re.sub(r"\s+", " ", data).strip()
        if not cleaned:
            return
        if self._in_title:
            self.title_parts.append(cleaned)
        self.text_parts.append(cleaned)


def _get_cached(key: str) -> Any | None:
    item = _SCRAPE_CACHE.get(key)
    if not item:
        return None
    ts, val = item
    if time.time() - ts < _CACHE_TTL_SECS:
        return val
    _SCRAPE_CACHE.pop(key, None)
    return None


def _set_cached(key: str, val: Any) -> None:
    _SCRAPE_CACHE[key] = (time.time(), val)


def validate_public_url(raw_url: str) -> str:
    """Validate HTTP(S) URL and block loopback/private/link-local addresses (SSRF defense)."""
    url = (raw_url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ValueError("Enter a valid http:// or https:// URL.")
    host = parsed.hostname.strip().lower()
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or host.endswith(".local"):
        raise ValueError("Private or local network URLs cannot be scraped.")

    try:
        ip_literal = ipaddress.ip_address(host)
        if not ip_literal.is_global:
            raise ValueError("Private or reserved IP addresses cannot be scraped.")
        return url
    except ValueError as exc:
        if "cannot be scraped" in str(exc):
            raise

    try:
        addr_info = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve hostname '{host}'.") from exc

    for entry in addr_info:
        ip_str = entry[4][0].split("%")[0]
        ip_obj = ipaddress.ip_address(ip_str)
        if not ip_obj.is_global:
            raise ValueError("Target hostname resolves to a private or reserved network address.")
    return url


def _extract_html_summary(html_body: str) -> tuple[str, str]:
    parser = _HtmlTextExtractor()
    parser.feed(html_body)
    title = " ".join(parser.title_parts).strip()
    raw_lines = [line.strip() for line in " ".join(parser.text_parts).splitlines()]
    lines = [line for line in raw_lines if line]
    body = "\n".join(lines)[:4000]
    return title, body


def scrape_travel_url(raw_url: str) -> dict[str, Any]:
    """Scrape a public webpage cleanly via Jina Reader with direct HTML fallback."""
    url = validate_public_url(raw_url)
    cache_key = f"scrape:{url}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    headers = {"User-Agent": "YatraTravelBot/2.0 (+https://github.com/Dilraj07/Yatra)"}

    # Primary: Jina Reader converts JS-rendered & static public pages to clean Markdown
    try:
        with httpx.Client(timeout=8.0, follow_redirects=False) as client:
            jina_url = f"https://r.jina.ai/{url}"
            resp = client.get(jina_url, headers={**headers, "X-Return-Format": "markdown"})
            if resp.status_code == 200 and resp.text.strip():
                md = resp.text.strip()
                title = ""
                for line in md.splitlines():
                    if line.startswith("Title:"):
                        title = line.split(":", 1)[1].strip()
                        break
                    if line.startswith("# "):
                        title = line[2:].strip()
                        break
                result = {
                    "url": url,
                    "title": title or urlparse(url).hostname,
                    "source": "jina_reader_live",
                    "available": True,
                    "excerpt": md[:3500],
                    "char_count": len(md),
                }
                _set_cached(cache_key, result)
                return result
    except Exception as exc:
        logger.debug("Jina Reader fallback for %s: %s", url, exc)

    # Fallback: direct HTTP fetch + HTML text parser
    try:
        with httpx.Client(timeout=8.0, follow_redirects=False) as client:
            resp = client.get(url, headers=headers)
            if 300 <= resp.status_code < 400 and resp.headers.get("location"):
                next_url = validate_public_url(resp.headers["location"])
                resp = client.get(next_url, headers=headers)
            resp.raise_for_status()
            ctype = (resp.headers.get("content-type") or "").lower()
            if "json" in ctype:
                text_out = resp.text.strip()[:3500]
                title = urlparse(url).hostname or url
            else:
                title, text_out = _extract_html_summary(resp.text)
            result = {
                "url": url,
                "title": title or urlparse(url).hostname,
                "source": "direct_html_scraper",
                "available": bool(text_out),
                "excerpt": text_out,
                "char_count": len(text_out),
            }
            _set_cached(cache_key, result)
            return result
    except Exception as exc:
        return {
            "url": url,
            "title": urlparse(url).hostname or url,
            "source": "scraper_unavailable",
            "available": False,
            "excerpt": "",
            "error": str(exc),
        }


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

    with httpx.Client(timeout=5.0, headers=headers) as client:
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
            overpass_query = (
                f"[out:json][timeout:4];("
                f'node(around:6000,{lat},{lon})["tourism"~"attraction|museum|monument|viewpoint|castle|fort"]["name"];'
                f'node(around:5000,{lat},{lon})["historic"~"monument|fort|palace|temple"]["name"];'
                f'node(around:3000,{lat},{lon})["amenity"~"restaurant|cafe"]["name"];'
                f");out {limit * 2};"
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
                        if not name or len(name) < 3 or name.lower() in seen_names:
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
                            "cuisine": tags.get("cuisine") or "",
                            "source": "OpenStreetMap Overpass (Live)",
                        })
                        if len(places) >= limit:
                            break
            except Exception as exc:
                logger.debug("Overpass POI lookup failed for %s: %s", clean_city, exc)

        # 3) Fast Wikipedia Geosearch + OSM Photon fallback when Overpass is slow/empty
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
                        if not title or len(title) < 3 or title.lower() in seen_names:
                            continue
                        seen_names.add(title.lower())
                        places.append({
                            "name": title,
                            "category": "Landmark / Heritage",
                            "lat": float(item["lat"]) if item.get("lat") is not None else None,
                            "lon": float(item["lon"]) if item.get("lon") is not None else None,
                            "cuisine": "",
                            "source": "Wikipedia Geosearch (Live)",
                        })
                        if len(places) >= limit:
                            break
            except Exception as exc:
                logger.debug("Wikipedia geosearch failed for %s: %s", clean_city, exc)

        if len(places) < limit:
            seen_names = {p["name"].lower() for p in places}
            try:
                ph_resp = client.get(
                    "https://photon.komoot.io/api/",
                    params={"q": f"tourist attraction {clean_city}", "limit": limit},
                )
                if ph_resp.status_code == 200:
                    for f in ph_resp.json().get("features") or []:
                        props = f.get("properties") or {}
                        name = (props.get("name") or "").strip()
                        coords = (f.get("geometry") or {}).get("coordinates") or []
                        if not name or len(name) < 3 or name.lower() in seen_names:
                            continue
                        seen_names.add(name.lower())
                        places.append({
                            "name": name,
                            "category": str(props.get("osm_value") or "Attraction").replace("_", " ").title(),
                            "lat": float(coords[1]) if len(coords) >= 2 else None,
                            "lon": float(coords[0]) if len(coords) >= 2 else None,
                            "cuisine": "",
                            "source": "OpenStreetMap Photon (Live)",
                        })
                        if len(places) >= limit:
                            break
            except Exception as exc:
                logger.debug("Photon attraction fallback failed for %s: %s", clean_city, exc)

    result = {
        "city": clean_city,
        "summary": guide_summary,
        "guide_url": guide_url,
        "total_found": len(places),
        "available": bool(places or guide_summary),
        "source": "Wikipedia + OpenStreetMap Overpass (Zero-Key Real-Time)",
        "places": places,
    }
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
        return {
            "currency": code,
            "fx_to_inr": None,
            "source": "fx_unavailable",
            "available": False,
            "error": str(exc),
        }
