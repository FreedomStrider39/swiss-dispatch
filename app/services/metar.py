"""METAR for the home base, cached from aviationweather.gov.

The raw report is kept for the ops boxes; a normalised ``weather`` block is
added for the top-bar weather tab (icon condition, temperature, wind,
visibility, QNH, dew point, clouds, flight category).
"""
from __future__ import annotations

import math
import re
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from .times import iso, now_utc, parse_iso

METAR_URL = "https://aviationweather.gov/api/data/metar"
CACHE_TTL_SEC = 300
SOURCE = "aviationweather.gov"

_cache: dict[str, tuple[float, dict]] = {}

_STATUTE_MILE_KM = 1.609344

CONDITION_LABELS = {
    "clear": "Clear",
    "partly_cloudy": "Partly cloudy",
    "cloudy": "Cloudy",
    "overcast": "Overcast",
    "fog": "Fog",
    "mist": "Mist",
    "haze": "Haze",
    "drizzle": "Drizzle",
    "rain": "Rain",
    "snow": "Snow",
    "thunderstorm": "Thunderstorm",
    "unknown": "Weather",
}

_COVER_RANK = {
    "SKC": 0,
    "CLR": 0,
    "NSC": 0,
    "NCD": 0,
    "CAVOK": 0,
    "FEW": 2,
    "SCT": 3,
    "BKN": 4,
    "OVC": 5,
    "VV": 6,
}

_WEATHER_TOKEN_RE = re.compile(
    r"^(?P<intensity>[+-]|VC)?(?P<descriptor>MI|PR|BC|DR|BL|SH|TS|FZ)?"
    r"(?P<weather>(?:DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS)+)$"
)
_TS_TOKEN_RE = re.compile(r"^(?:[+-]|VC)?TS")
_WIND_RE = re.compile(
    r"^(?P<dir>\d{3}|VRB)(?P<speed>\d{2,3})(?:G(?P<gust>\d{2,3}))?KT$"
)
_TEMP_RE = re.compile(r"^(?P<t>M?\d{2})/(?P<d>M?\d{2})$")
_QNH_RE = re.compile(r"^Q(?P<qnh>\d{4})$")
_ALTIM_RE = re.compile(r"^A(?P<altim>\d{4})$")
_VIS_M_RE = re.compile(r"^(?P<vis>\d{4})$")
_CLOUD_RE = re.compile(r"^(FEW|SCT|BKN|OVC|VV)(\d{3})(?:CB|TCU)?$")


class MetarError(RuntimeError):
    pass


def _observed_at(item: dict) -> str | None:
    report_time = item.get("reportTime")
    if report_time:
        try:
            return iso(parse_iso(report_time))
        except (TypeError, ValueError):
            pass
    obs_time = item.get("obsTime")
    if isinstance(obs_time, (int, float)):
        try:
            return iso(datetime.fromtimestamp(float(obs_time), UTC))
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _tidy_number(value: float | None) -> int | float | None:
    if value is None:
        return None
    return int(round(value)) if abs(value - round(value)) < 0.05 else round(value, 2)


def _signed_temp(token: str) -> int:
    return -int(token[1:]) if token.startswith("M") else int(token)


def _parse_raw(raw: str) -> dict:
    """Pull the primary observation out of the raw METAR string.

    Only the main body before TEMPO / BECMG / RMK / NOSIG is used, so a
    temporary shower in the forecast part does not drive the current icon.
    """
    tokens: list[str] = []
    for token in raw.replace("=", " ").split():
        if token in {"TEMPO", "BECMG", "RMK", "NOSIG", "INTER"}:
            break
        tokens.append(token)

    parsed: dict[str, Any] = {
        "phenomena": [],
        "clouds": [],
        "wind": None,
        "temperature_c": None,
        "dewpoint_c": None,
        "qnh_hpa": None,
        "visibility_m": None,
        "cavok": False,
        "clear_clouds": False,
    }
    for token in tokens:
        if token in {"METAR", "SPECI"}:
            continue
        if token == "CAVOK":
            parsed["cavok"] = True
            continue
        wind = _WIND_RE.match(token)
        if wind and parsed["wind"] is None:
            direction = wind.group("dir")
            parsed["wind"] = {
                "dir": direction if direction == "VRB" else int(direction),
                "speed": int(wind.group("speed")),
                "gust": int(wind.group("gust")) if wind.group("gust") else None,
            }
            continue
        temp = _TEMP_RE.match(token)
        if temp and parsed["temperature_c"] is None:
            parsed["temperature_c"] = _signed_temp(temp.group("t"))
            parsed["dewpoint_c"] = _signed_temp(temp.group("d"))
            continue
        qnh = _QNH_RE.match(token)
        if qnh:
            parsed["qnh_hpa"] = int(qnh.group("qnh"))
            continue
        altim = _ALTIM_RE.match(token)
        if altim and parsed["qnh_hpa"] is None:
            parsed["qnh_hpa"] = round(int(altim.group("altim")) / 100 * 33.8639, 1)
            continue
        vis = _VIS_M_RE.match(token)
        if vis and parsed["visibility_m"] is None:
            parsed["visibility_m"] = int(vis.group("vis"))
            continue
        cloud = _CLOUD_RE.match(token)
        if cloud:
            parsed["clouds"].append(
                {"cover": cloud.group(1), "base_ft": int(cloud.group(2)) * 100}
            )
            continue
        if token in {"NSC", "NCD", "SKC", "CLR"}:
            parsed["clear_clouds"] = True
            continue
        if _TS_TOKEN_RE.match(token):
            if token not in parsed["phenomena"]:
                parsed["phenomena"].append(token)
            continue
        if _WEATHER_TOKEN_RE.match(token):
            parsed["phenomena"].append(token)
    return parsed


def _best_cover(layers: list[dict]) -> str:
    best = ""
    best_rank = -1
    for layer in layers:
        cover = str(layer.get("cover") or "").upper()
        rank = _COVER_RANK.get(cover, 1)
        if rank > best_rank:
            best, best_rank = cover, rank
    return best


def _condition_from(
    phenomena: list[str], cover: str, layers: list[dict], cavok: bool
) -> str:
    codes = " ".join(str(p).lstrip("+-") for p in phenomena)
    if "TS" in codes:
        return "thunderstorm"
    if any(code in codes for code in ("SN", "SG", "PL", "IC", "GS")):
        return "snow"
    if any(code in codes for code in ("RA", "SH")):
        return "rain"
    if "DZ" in codes:
        return "drizzle"
    if "FG" in codes:
        return "fog"
    if "BR" in codes:
        return "mist"
    if any(code in codes for code in ("HZ", "FU", "DU", "SA", "VA", "PY")):
        return "haze"

    cover = (cover or "").upper()
    if not cover and layers:
        cover = _best_cover(layers)
    if cavok or cover in {"SKC", "CLR", "NSC", "NCD", "CAVOK"}:
        return "clear"
    if cover in {"FEW", "SCT"}:
        return "partly_cloudy"
    if cover == "BKN":
        return "cloudy"
    if cover in {"OVC", "VV"}:
        return "overcast"
    if not layers:
        return "clear"
    return "unknown"


def _humidity(temp_c: float | None, dewpoint_c: float | None) -> int | None:
    if temp_c is None or dewpoint_c is None:
        return None
    try:
        t, d = float(temp_c), float(dewpoint_c)
        rh = 100.0 * math.exp((17.625 * d) / (243.04 + d)) / math.exp(
            (17.625 * t) / (243.04 + t)
        )
    except (ZeroDivisionError, OverflowError, ValueError):
        return None
    return max(0, min(100, int(round(rh))))


def _visibility_km(item: dict, raw_parsed: dict) -> float | None:
    value = item.get("visib")
    if isinstance(value, str):
        match = re.match(r"^\s*(\d+(?:\.\d+)?)", value)
        value = match.group(1) if match else None
    number = _number(value)
    if number is not None:
        return round(number * _STATUTE_MILE_KM, 2)
    raw_m = raw_parsed.get("visibility_m")
    if raw_m is not None:
        return 10.0 if raw_m >= 9999 else round(raw_m / 1000, 2)
    if raw_parsed.get("cavok"):
        return 10.0
    return None


def _flight_category(
    value: Any, visibility_km: float | None, layers: list[dict]
) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip().upper()
    ceiling_ft: int | None = None
    for layer in layers:
        cover = str(layer.get("cover") or "").upper()
        base = layer.get("base_ft")
        if cover in {"BKN", "OVC", "VV"} and isinstance(base, (int, float)):
            ceiling_ft = int(base) if ceiling_ft is None else min(ceiling_ft, int(base))
    vis_sm = visibility_km / _STATUTE_MILE_KM if visibility_km is not None else None
    if (ceiling_ft is not None and ceiling_ft < 500) or (vis_sm is not None and vis_sm < 1):
        return "LIFR"
    if (ceiling_ft is not None and ceiling_ft < 1000) or (vis_sm is not None and vis_sm < 3):
        return "IFR"
    if (ceiling_ft is not None and ceiling_ft < 3000) or (vis_sm is not None and vis_sm < 5):
        return "MVFR"
    if vis_sm is not None or ceiling_ft is not None:
        return "VFR"
    return None


def parse_weather(item: dict, raw: str) -> dict:
    """Normalise an aviationweather.gov METAR record for the weather tab."""
    raw_parsed = _parse_raw(raw)

    def pick(key: str, raw_key: str | None = None) -> Any:
        value = item.get(key)
        if value is None and raw_key:
            value = raw_parsed.get(raw_key)
        return value

    temp_c = _tidy_number(_number(pick("temp", "temperature_c")))
    dewpoint_c = _tidy_number(_number(pick("dewp", "dewpoint_c")))

    raw_wind = raw_parsed.get("wind") or {}
    wind_dir: Any = item.get("wdir")
    if wind_dir is None:
        wind_dir = raw_wind.get("dir")
    elif isinstance(wind_dir, str):
        wind_dir = wind_dir.strip().upper() or None
    elif isinstance(wind_dir, (int, float)):
        wind_dir = int(wind_dir)
    wind_speed = _tidy_number(_number(item.get("wspd")))
    if wind_speed is None and raw_wind:
        wind_speed = raw_wind.get("speed")
    gust = _tidy_number(_number(item.get("wgst")))
    if gust is None and raw_wind:
        gust = raw_wind.get("gust")
    if isinstance(gust, (int, float)) and gust <= 0:
        gust = None
    if isinstance(wind_speed, (int, float)) and wind_speed <= 0 and not gust:
        wind_speed = 0
        wind_dir = wind_dir if isinstance(wind_dir, str) else 0

    layers: list[dict] = []
    for layer in item.get("clouds") or []:
        if not isinstance(layer, dict):
            continue
        cover = str(layer.get("cover") or "").strip().upper()
        base = _number(layer.get("base"))
        layers.append(
            {
                "cover": cover,
                "base_ft": int(round(base)) if base is not None else None,
            }
        )
    if not layers:
        layers = raw_parsed["clouds"]

    cover = str(item.get("cover") or "").strip().upper()
    if not cover:
        cover = "CAVOK" if raw_parsed.get("cavok") else ""
    if not cover and layers:
        cover = _best_cover(layers)
    if not cover and raw_parsed.get("clear_clouds"):
        cover = "CLR"

    condition = _condition_from(
        raw_parsed["phenomena"], cover, layers, bool(raw_parsed.get("cavok"))
    )
    visibility = _visibility_km(item, raw_parsed)
    qnh = _tidy_number(_number(pick("altim", "qnh_hpa")))

    return {
        "condition": condition,
        "label": CONDITION_LABELS.get(condition, CONDITION_LABELS["unknown"]),
        "temperature_c": temp_c,
        "dewpoint_c": dewpoint_c,
        "humidity_pct": _humidity(
            _number(temp_c) if temp_c is not None else None,
            _number(dewpoint_c) if dewpoint_c is not None else None,
        ),
        "wind_dir": wind_dir,
        "wind_speed_kt": wind_speed,
        "wind_gust_kt": gust,
        "visibility_km": visibility,
        "qnh_hpa": qnh,
        "cloud_cover": cover or None,
        "clouds": layers,
        "flight_category": _flight_category(item.get("fltCat"), visibility, layers),
        "phenomena": raw_parsed["phenomena"],
    }


def _from_item(item: dict, station: str) -> dict:
    raw = str(item.get("rawOb") or "").strip()
    if not raw:
        raise MetarError(f"No raw METAR in the report for {station}")
    return {
        "station": str(item.get("icaoId") or station).upper(),
        "raw": raw,
        "observed_at": _observed_at(item),
        "flight_category": item.get("fltCat"),
        "weather": parse_weather(item, raw),
        "source": SOURCE,
        "fetched_at": iso(now_utc()),
        "stale": False,
        "error": None,
    }


async def fetch_metar(station: str = "LSZH", force: bool = False) -> dict:
    """Latest METAR for one station; cached for five minutes, stale-on-error."""
    station = (station or "LSZH").strip().upper()
    now_mono = time.monotonic()
    cached = _cache.get(station)
    if cached and not force and now_mono - cached[0] < CACHE_TTL_SEC:
        return cached[1]

    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=True) as client:
            response = await client.get(
                METAR_URL,
                params={"ids": station, "format": "json", "taf": "false", "hours": "3"},
                headers={"Accept": "application/json"},
            )
        if response.status_code >= 400:
            raise MetarError(f"METAR service returned {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise MetarError("METAR service returned non-JSON") from exc
        if not isinstance(payload, list) or not payload:
            raise MetarError(f"No METAR available for {station}")
        result = _from_item(payload[0], station)
        _cache[station] = (now_mono, result)
        return result
    except (httpx.HTTPError, MetarError) as exc:
        if cached:
            return {**cached[1], "stale": True, "error": f"METAR refresh failed: {exc}"}
        return {
            "station": station,
            "raw": None,
            "observed_at": None,
            "flight_category": None,
            "weather": None,
            "source": SOURCE,
            "fetched_at": iso(now_utc()),
            "stale": False,
            "error": f"METAR unavailable: {exc}",
        }
