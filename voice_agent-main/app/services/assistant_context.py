"""Lightweight virtual-assistant context: local clock/timezone and live weather forecasts.

Added to the system prompt right before the LLM runs, so both Gemini and local Ollama
models can answer questions about the current time, date, time zone, and weather
without requiring extra API keys or tool-calling loops.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime

import httpx

log = logging.getLogger("voice_agent.assistant_context")

_HTTP_TIMEOUT = httpx.Timeout(4.0, connect=3.0)
_IP_LOC_TTL_S = 1800.0
_ip_location_cache: tuple[float, dict | None] = (0.0, None)

_WEATHER_KEYWORDS = re.compile(
    r"\b("
    r"weather|forecast|temperature|temp|rain|raining|rainy|snow|snowing|sunny|cloudy|"
    r"humidity|wind|windy|storm|thunder|umbrella|climate|degrees|"
    r"hot outside|cold outside|warm outside|chilly|monsoon|drizzle|fog|foggy"
    r")\b",
    re.IGNORECASE,
)

# Capture a city/place name after common prepositions: "weather in Hyderabad", "forecast for New York tomorrow".
_PLACE_PATTERN = re.compile(
    r"\b(?:in|at|for|of|near|around)\s+([A-Za-z][A-Za-z .'-]{1,40}?)(?=\s+(?:today|tomorrow|tonight|now|right now|this|next|on|weather|forecast|temperature)\b|[?!.,]|$)",
    re.IGNORECASE,
)

_IGNORED_PLACES = {
    "the", "my", "our", "here", "there", "area", "city", "town", "place",
    "today", "tomorrow", "tonight", "now", "morning", "afternoon", "evening",
    "night", "weekend", "week", "me", "us", "outside", "this", "that",
}

_WMO_CODES: dict[int, str] = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "foggy",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "slight rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "slight snow",
    73: "moderate snow",
    75: "heavy snow",
    77: "snow grains",
    80: "slight rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "slight snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with slight hail",
    99: "thunderstorm with heavy hail",
}


def local_time_context() -> str:
    """Return a concise string describing the server's current local date, time, and time zone."""
    now = datetime.now().astimezone()
    tz_name = now.tzname() or "local time"
    offset = now.strftime("%z")  # e.g. "+0530"
    if len(offset) == 5:
        offset = f"UTC{offset[:3]}:{offset[3:]}"
    else:
        offset = "UTC"
    formatted = now.strftime("%A, %B %d, %Y at %I:%M %p").replace(" 0", " ")
    return (
        f"Current local date and time: {formatted} ({tz_name}, {offset}). "
        "Use this directly if the user asks for the current time, date, day, or local time zone."
    )


def _is_weather_question(text: str) -> bool:
    return bool(_WEATHER_KEYWORDS.search(text))


def _extract_place(text: str) -> str | None:
    match = _PLACE_PATTERN.search(text)
    if not match:
        return None
    candidate = " ".join(match.group(1).strip().split())
    if not candidate:
        return None
    first_word = candidate.lower().split()[0]
    if candidate.lower() in _IGNORED_PLACES or first_word in _IGNORED_PLACES:
        return None
    return candidate


async def _ip_location(client: httpx.AsyncClient) -> dict | None:
    """Approximate user location via public IP (cached for 30 minutes)."""
    global _ip_location_cache
    now = time.monotonic()
    cached_at, cached = _ip_location_cache
    if cached is not None and (now - cached_at) < _IP_LOC_TTL_S:
        return cached
    try:
        response = await client.get("https://ipwho.is/")
        response.raise_for_status()
        data = response.json()
        if not data.get("success", True):
            return None
        lat = data.get("latitude")
        lon = data.get("longitude")
        if lat is None or lon is None:
            return None
        city = data.get("city") or ""
        region = data.get("region") or ""
        country = data.get("country") or ""
        label = ", ".join(part for part in (city, region, country) if part) or "your current location"
        loc = {"lat": float(lat), "lon": float(lon), "label": label}
        _ip_location_cache = (now, loc)
        return loc
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("ip location lookup failed: %s", exc)
        return None


async def _geocode_place(client: httpx.AsyncClient, place: str) -> dict | None:
    """Resolve a city/place name to coordinates using Open-Meteo's free geocoding API."""
    try:
        response = await client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": place, "count": 1, "language": "en", "format": "json"},
        )
        response.raise_for_status()
        results = response.json().get("results") or []
        if not results:
            return None
        first = results[0]
        parts = [first.get("name"), first.get("admin1"), first.get("country")]
        label = ", ".join(p for p in parts if p)
        return {"lat": float(first["latitude"]), "lon": float(first["longitude"]), "label": label}
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        log.warning("geocoding failed for %r: %s", place, exc)
        return None


def _describe_code(code: int | None) -> str:
    if code is None:
        return "unknown conditions"
    return _WMO_CODES.get(code, f"weather code {code}")


async def _fetch_weather(client: httpx.AsyncClient, loc: dict) -> str | None:
    try:
        response = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": loc["lat"],
                "longitude": loc["lon"],
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "forecast_days": 3,
                "timezone": "auto",
            },
        )
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("weather fetch failed for %s: %s", loc.get("label"), exc)
        return None

    current = data.get("current") or {}
    daily = data.get("daily") or {}
    lines = [
        f"Live weather for {loc['label']}:",
        (
            f"Now: {current.get('temperature_2m')}°C (feels like {current.get('apparent_temperature')}°C), "
            f"{_describe_code(current.get('weather_code'))}, "
            f"humidity {current.get('relative_humidity_2m')}%, "
            f"wind {current.get('wind_speed_10m')} km/h."
        ),
    ]

    dates = daily.get("time") or []
    highs = daily.get("temperature_2m_max") or []
    lows = daily.get("temperature_2m_min") or []
    codes = daily.get("weather_code") or []
    rain = daily.get("precipitation_probability_max") or []
    for i, day in enumerate(dates[:3]):
        hi = highs[i] if i < len(highs) else "?"
        lo = lows[i] if i < len(lows) else "?"
        cond = _describe_code(codes[i] if i < len(codes) else None)
        pop = rain[i] if i < len(rain) else "?"
        label = "Today" if i == 0 else ("Tomorrow" if i == 1 else day)
        lines.append(f"{label} ({day}): {cond}, high {hi}°C, low {lo}°C, rain chance {pop}%.")

    lines.append("Use this weather data directly to answer the user's question concisely.")
    return "\n".join(lines)


async def maybe_weather_context(user_text: str, client: httpx.AsyncClient | None = None) -> str | None:
    """If `user_text` asks about the weather or forecast, fetch live data from Open-Meteo."""
    if not _is_weather_question(user_text):
        return None

    own_client = client is None
    client = client or httpx.AsyncClient(timeout=_HTTP_TIMEOUT)
    try:
        place = _extract_place(user_text)
        loc = await _geocode_place(client, place) if place else await _ip_location(client)
        if not loc:
            if place:
                return f"Weather lookup failed: could not find a location named '{place}'."
            return "Weather lookup is temporarily unavailable (could not determine current location)."
        report = await _fetch_weather(client, loc)
        return report or f"Weather lookup for {loc['label']} is temporarily unavailable."
    finally:
        if own_client:
            await client.aclose()
