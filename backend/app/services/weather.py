"""Weather for a trip's actual dates: a forecast when it is close enough, last year's records otherwise."""
import logging
import re
from datetime import date, timedelta
from typing import Any

import httpx

from app.core.timeutil import fmt_day, ist_today
from app.services.places import resolve_destination

logger = logging.getLogger("yatra.weather")

FORECAST_DAYS = 15
_CACHE: dict[tuple[str, date, date], tuple[date, dict[str, Any]]] = {}

_WEATHER_WORDS = re.compile(
    r"\b(weather|rain|raining|rainy|forecast|temperature|temp|cold|hot|warm|sunny|climate|monsoon|pack|wear|clothes|jacket|umbrella)\b", re.I
)


def is_weather_question(text: str) -> bool:
    return bool(_WEATHER_WORDS.search(text or ""))


def trip_weather(city: str, start: date, end: date) -> dict[str, Any] | None:
    place = resolve_destination(city)
    if not place:
        return None
    today = ist_today()
    cached = _CACHE.get((place["name"], start, end))
    if cached and cached[0] == today:
        return cached[1]
    forecast = end <= today + timedelta(days=FORECAST_DAYS)
    from_day, to_day = max(start, today), end
    if not forecast:
        from_day = start
        while to_day >= today - timedelta(days=5):  # the archive runs a few days behind
            from_day, to_day = from_day - timedelta(days=364), to_day - timedelta(days=364)
    if to_day < from_day:
        return None
    url = "https://api.open-meteo.com/v1/forecast" if forecast else "https://archive-api.open-meteo.com/v1/archive"
    try:
        with httpx.Client(timeout=6.0) as client:
            res = client.get(url, params={
                "latitude": place["lat"], "longitude": place["lon"], "timezone": "Asia/Kolkata",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
                "start_date": from_day.isoformat(), "end_date": to_day.isoformat(),
            })
            daily = res.raise_for_status().json()["daily"]
        highs = [v for v in daily["temperature_2m_max"] if v is not None]
        lows = [v for v in daily["temperature_2m_min"] if v is not None]
        rain = sum(v or 0 for v in daily["precipitation_sum"])
        if not highs or not lows:
            return None
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        logger.info("Weather lookup failed: %s", type(exc).__name__)
        return None
    basis = "forecast" if forecast else "what was recorded on the same dates in an earlier year (too early for a forecast)"
    result = {
        "city": place["name"], "is_forecast": forecast, "low_c": round(min(lows)), "high_c": round(max(highs)),
        "rain_mm": round(rain, 1),
        "text": (
            f"{place['name']}, {fmt_day(start)} to {fmt_day(end)}: {round(min(lows))}-{round(max(highs))} C, "
            f"{round(rain, 1)} mm rain in total. Based on {basis}."
        ),
    }
    _CACHE[(place["name"], start, end)] = (today, result)
    return result
