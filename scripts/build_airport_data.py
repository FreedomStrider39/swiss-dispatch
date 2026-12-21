"""Build the bundled worldwide airport + runway dataset.

Sources (both public):
  * airportsdata (PyPI) - worldwide ICAO/IATA airports with IANA timezones
  * OurAirports data (https://davidmegginson.github.io/ourairports-data/) -
    airport type/scheduled-service metadata and runway records

Run manually when refreshing the data:
    .\\.venv\\Scripts\\python.exe scripts\\build_airport_data.py
Output: app/data/airports.json.gz
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import math
from pathlib import Path

import airportsdata
import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "app" / "data" / "airports.json.gz"
OURAIRPORTS_BASE = "https://davidmegginson.github.io/ourairports-data"
DATA_VERSION = "2026-12-19"


def fetch_csv(name: str) -> list[dict]:
    response = httpx.get(f"{OURAIRPORTS_BASE}/{name}", timeout=120, follow_redirects=True)
    response.raise_for_status()
    return list(csv.DictReader(io.StringIO(response.text)))


def as_float(value) -> float | None:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def as_int(value) -> int | None:
    number = as_float(value)
    return int(round(number)) if number is not None else None


def clean(value) -> str:
    return str(value or "").strip()


def main() -> None:
    base = airportsdata.load()  # {icao: {icao, iata, name, city, subd, country, elevation, lat, lon, tz, lid}}
    oa_airports = fetch_csv("airports.csv")
    oa_runways = fetch_csv("runways.csv")

    by_icao: dict[str, dict] = {}
    by_gps: dict[str, dict] = {}
    by_ident: dict[str, dict] = {}
    for raw in oa_airports:
        for key, target in (("icao_code", by_icao), ("gps_code", by_gps), ("ident", by_ident)):
            value = clean(raw.get(key)).upper()
            if value and value not in target:
                target[value] = raw

    airports: dict[str, dict] = {}
    for raw_icao, rec in base.items():
        icao = clean(raw_icao).upper()
        if not icao:
            continue
        oa = by_icao.get(icao) or by_gps.get(icao) or by_ident.get(icao)
        lat = as_float(rec.get("lat"))
        lon = as_float(rec.get("lon"))
        if lat is None or lon is None:
            continue
        iata = clean(rec.get("iata")).upper()
        oa_iata = clean((oa or {}).get("iata_code")).upper()
        oa_type = clean((oa or {}).get("type")).lower()
        elevation = as_int((oa or {}).get("elevation_ft"))
        if elevation is None:
            elevation = as_int(rec.get("elevation"))
        tz = clean(rec.get("tz")) or "UTC"
        try:
            from zoneinfo import ZoneInfo

            ZoneInfo(tz)
        except Exception:
            tz = "UTC"
        scheduled = 1 if clean((oa or {}).get("scheduled_service")).lower() == "yes" else 0
        if not oa and iata:
            # airportsdata entries without an OurAirports match: IATA airports are
            # normally scheduled-service airports.
            scheduled = 1
        airports[icao] = {
            "icao": icao,
            "iata": iata or oa_iata,
            "name": clean(rec.get("name")) or clean((oa or {}).get("name")) or icao,
            "city": clean(rec.get("city")) or clean((oa or {}).get("municipality")),
            "country": clean(rec.get("country")).upper()
            or clean((oa or {}).get("iso_country")).upper(),
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "tz": tz,
            "elevation_ft": elevation,
            "airport_type": oa_type
            or ("medium_airport" if (iata or oa_iata) else "small_airport"),
            "scheduled_service": scheduled,
        }

    # Spatial grid for nearest-timezone lookup of OurAirports-only ICAO airports.
    cell = 2.0
    grid: dict[tuple[int, int], list[dict]] = {}
    for rec in airports.values():
        key = (int(math.floor(rec["lat"] / cell)), int(math.floor(rec["lon"] / cell)))
        grid.setdefault(key, []).append(rec)

    def nearest_tz(lat: float, lon: float) -> str:
        cos_lat = math.cos(math.radians(lat))
        best: tuple[float, str] | None = None
        base_i = int(math.floor(lat / cell))
        base_j = int(math.floor(lon / cell))
        for radius in range(0, 40):
            for di in range(-radius, radius + 1):
                for dj in range(-radius, radius + 1):
                    if max(abs(di), abs(dj)) != radius:
                        continue
                    for rec in grid.get((base_i + di, base_j + dj), ()):
                        dlat = rec["lat"] - lat
                        dlon = (rec["lon"] - lon) * cos_lat
                        dist = dlat * dlat + dlon * dlon
                        if best is None or dist < best[0]:
                            best = (dist, rec["tz"])
            if best is not None and (radius >= 2 or best[0] < 1.0):
                return best[1]
        return best[1] if best else "UTC"

    extras = 0
    for raw in oa_airports:
        icao = clean(raw.get("icao_code")).upper()
        if not icao or icao in airports:
            continue
        lat = as_float(raw.get("latitude_deg"))
        lon = as_float(raw.get("longitude_deg"))
        if lat is None or lon is None:
            continue
        airport_type = clean(raw.get("type")).lower() or "small_airport"
        # Keep properly coded ICAO airports (including heliports/seaplane bases)
        # but skip non-ICAO placeholder idents.
        if not (len(icao) == 4 and icao.isalnum()):
            continue
        airports[icao] = {
            "icao": icao,
            "iata": clean(raw.get("iata_code")).upper(),
            "name": clean(raw.get("name")) or icao,
            "city": clean(raw.get("municipality")),
            "country": clean(raw.get("iso_country")).upper(),
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "tz": nearest_tz(lat, lon),
            "elevation_ft": as_int(raw.get("elevation_ft")),
            "airport_type": airport_type,
            "scheduled_service": 1 if clean(raw.get("scheduled_service")) == "yes" else 0,
        }
        extras += 1

    # Map OurAirports airport ident -> canonical ICAO used in our airport table.
    ident_to_code: dict[str, str] = {}
    for raw in oa_airports:
        ident = clean(raw.get("ident")).upper()
        if not ident:
            continue
        for candidate in (
            clean(raw.get("icao_code")).upper(),
            clean(raw.get("gps_code")).upper(),
            ident,
        ):
            if candidate and candidate in airports:
                ident_to_code[ident] = candidate
                break

    runways: dict[str, list[list]] = {}
    seen: set[tuple[str, str, str]] = set()
    dropped_closed = 0
    dropped_unmatched = 0
    for raw in oa_runways:
        code = ident_to_code.get(clean(raw.get("airport_ident")).upper())
        if not code:
            dropped_unmatched += 1
            continue
        if clean(raw.get("closed")) == "1":
            dropped_closed += 1
            continue
        le = clean(raw.get("le_ident")).upper()
        he = clean(raw.get("he_ident")).upper()
        if not le and not he:
            continue
        key = (code, le, he)
        if key in seen:
            continue
        seen.add(key)
        le_heading = as_float(raw.get("le_heading_degT"))
        he_heading = as_float(raw.get("he_heading_degT"))
        runways.setdefault(code, []).append(
            [
                le,
                he,
                as_int(raw.get("length_ft")),
                as_int(raw.get("width_ft")),
                clean(raw.get("surface")).upper()[:24] or None,
                1 if clean(raw.get("lighted")) == "1" else 0,
                round(le_heading, 1) if le_heading is not None else None,
                round(he_heading, 1) if he_heading is not None else None,
            ]
        )

    for code, items in runways.items():
        items.sort(key=lambda item: (-(item[2] or 0), item[0] or "", item[1] or ""))
    runways = {code: items for code, items in sorted(runways.items()) if items}

    airport_rows = [
        [
            a["icao"],
            a["iata"],
            a["name"],
            a["city"],
            a["country"],
            a["lat"],
            a["lon"],
            a["tz"],
            a["elevation_ft"],
            a["airport_type"],
            a["scheduled_service"],
        ]
        for a in (airports[k] for k in sorted(airports))
    ]

    payload = {"version": DATA_VERSION, "airports": airport_rows, "runways": runways}
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(OUT_PATH, "wt", encoding="utf-8", compresslevel=9) as handle:
        json.dump(payload, handle, separators=(",", ":"), ensure_ascii=False)
    size_mb = OUT_PATH.stat().st_size / (1024 * 1024)
    print(f"airports: {len(airport_rows)} (OurAirports-only ICAO additions: {extras})")
    print(f"runways: {sum(len(v) for v in runways.values())} across {len(runways)} airports")
    print(f"dropped runways: closed={dropped_closed}, unmatched={dropped_unmatched}")
    print(f"wrote {OUT_PATH} ({size_mb:.2f} MB)")
    for code in ("LSZH", "EDDF", "EDDB", "LSGG", "EGLL"):
        print(code, airports.get(code, {}).get("name"), runways.get(code))


if __name__ == "__main__":
    main()
