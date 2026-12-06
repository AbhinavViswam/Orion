"""
Actions/WeatherReport.py — the weather as real numbers, for the model to say.

This used to open a Google search for "weather in X" and answer "Showing the weather". The browser opened behind
Orion and the model had no number at all, so it made the weather up. A tool that answers a factual question must
hand back the facts (the lesson of Mark LVIII, which switched to a forecast service for the same reason).

Numbers come from Open-Meteo (free, no key, the same service Ryu uses on the phone); the place from Open-Meteo's own
geocoder. No city given means where the user lives (memory identity/city), else the tool asks.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

from Brain import Outcome

_GEO = "https://geocoding-api.open-meteo.com/v1/search?name={q}&count=1&format=json"
_FORECAST = (
    "https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
    "&current=temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m"
    "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max,sunrise,sunset"
    "&timezone=auto&forecast_days=4"
)
_TIMEOUT_S = 10

# WMO weather codes, as words the model can say.
_CODES = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "violent showers", 85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Orion-assistant"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _remembered_city() -> str:
    try:
        from Brain.Memory import LoadMemory, EntryValue
        entry = (LoadMemory().get("identity") or {}).get("city")
        return str(EntryValue(entry) or "").strip() if entry else ""
    except Exception:
        return ""


def _word(code) -> str:
    try:
        return _CODES.get(int(code), "unknown")
    except (TypeError, ValueError):
        return "unknown"


def _rain(mm) -> str:
    return "no rain" if not mm else f"{mm} mm rain"


def Facts(city: str, when: str = "") -> str:
    """The weather as one block of facts for the model. Raises on failure."""
    found = (_get(_GEO.format(q=urllib.parse.quote(city))).get("results") or [])
    if not found:
        raise LookupError(f"no place called {city!r} was found")
    place = found[0]
    name = ", ".join(x for x in (place.get("name"), place.get("admin1"), place.get("country")) if x)
    fc = _get(_FORECAST.format(lat=place["latitude"], lon=place["longitude"]))
    now, daily = fc.get("current") or {}, fc.get("daily") or {}
    lines = [
        f"Weather for {name}, from Open-Meteo.",
        f"NOW: {_word(now.get('weather_code'))}, {now.get('temperature_2m')}°C "
        f"(feels {now.get('apparent_temperature')}°C), humidity {now.get('relative_humidity_2m')}%, "
        f"wind {now.get('wind_speed_10m')} km/h, {_rain(now.get('precipitation'))} now.",
    ]
    days = list(zip(daily.get("time", []), daily.get("weather_code", []), daily.get("temperature_2m_min", []),
                    daily.get("temperature_2m_max", []), daily.get("precipitation_sum", []),
                    daily.get("precipitation_probability_max", []), daily.get("sunrise", []), daily.get("sunset", [])))
    for i, (date, code, lo, hi, mm, pct, rise, sset) in enumerate(days):
        head = "TODAY" if i == 0 else date
        chance = f" ({pct}% chance)" if pct is not None else ""
        sun = f", sunrise {str(rise)[-5:]}, sunset {str(sset)[-5:]}" if i == 0 and rise else ""
        lines.append(f"{head}: {_word(code)}, {lo}..{hi}°C, {_rain(mm)}{chance}{sun}.")
    lines.append(
        f"The user asked about: {when or 'now'}. Say it briefly in the user's language from these numbers only — "
        "never add weather that is not here. This holds the weather and the sun's rise and set, nothing else: "
        "anything else is web_search, never an estimate from these numbers."
    )
    return "\n".join(lines)


def WeatherAction(parameters: dict, player=None, session_memory=None) -> str:
    params = parameters or {}
    city = str(params.get("city") or "").strip() or _remembered_city()
    when = str(params.get("time") or "").strip()
    if not city:
        return Outcome.ask("weather_report", "which city the user wants the weather for")
    try:
        text = Facts(city, when)
    except Exception as e:
        reason = str(e) or type(e).__name__
        _log(f"The weather for {city} could not be fetched: {reason}", player)
        return Outcome.failed("weather_report", f"the weather for {city} could not be fetched ({reason}); say so — do not guess the weather")
    _log(f"Weather for {city} fetched.", player)
    if session_memory:
        try:
            session_memory.set_last_search(query=f"weather {city} {when}".strip(), response=text)
        except Exception:
            pass
    return text


def _log(message: str, player=None) -> None:
    print(f"[Weather] {message}")
    if player:
        try:
            player.WriteLog(f"ORION: {message}")
        except Exception:
            pass


# ── Tool declaration (auto-discovered by System/ActionLoader.py) ─────────────
TOOL = {
    "name": "weather_report",
    "description": (
        "The real weather — now, today and the next three days — for a city, from a weather service. Call it for ANY "
        "question about weather, temperature, rain, wind or the forecast, and answer only from what it returns; never "
        "state the weather without it. Without a city it uses the city the user lives in, if known. It holds the "
        "weather and the sun's rise and set only: any other time or schedule is web_search."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "city": {"type": "STRING", "description": "City name, in any language (optional)"},
            "time": {"type": "STRING", "description": "What the user asked about: now, today, tomorrow, weekend, a date"},
        },
        "required": [],
    },
    "handler": WeatherAction,
}
