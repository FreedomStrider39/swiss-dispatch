"""Manually filed flights, coordinate turnarounds, SimBrief prefill and countdowns."""
from __future__ import annotations

import base64
import json
import math
import os
import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .. import config
from ..db import row, rows
from . import chain
from . import network
from . import opsmeta
from . import settings as runtime_settings
from .simbrief import (
    SIMBRIEF_EXTRA_KEYS,
    build_ofp_url,
    build_prefill_url,
    normalize_fl,
    static_id_for,
)
from .times import (
    countdown,
    iso,
    local_to_utc,
    milestones_from_settings,
    minutes_between,
    now_utc,
    parse_iso,
)

PAX_SEATS = 180
MIN_BLOCK_MIN = 10
MAX_BLOCK_MIN = 720
CRUISE_KMH = 780.0
TAXI_OVERHEAD_MIN = 18.0
FLIGHT_NUMBER_RE = re.compile(r"^[A-Z0-9]{2,8}$")
GATE_RE = re.compile(r"^[A-Z0-9][A-Z0-9 \-/.]{0,11}$")
SIGNATURE_DATA_RE = re.compile(r"^data:image/(png|jpe?g|webp);base64,([A-Za-z0-9+/=\s]+)$", re.I)
MAX_SIGNATURE_CHARS = 700_000  # ~500 KB of image data
LIVE_TRACK_STATUSES = frozenset({"boarding", "taxi", "airborne", "landed"})
LIVE_ACTUAL_COLUMNS = (
    "actual_out_utc",
    "actual_off_utc",
    "actual_on_utc",
    "actual_in_utc",
)


def clean_gate(value) -> str | None:
    """Normalise a manually typed gate / stand label (``a48`` -> ``A48``); empty clears it."""
    text = " ".join(str(value or "").upper().split())
    if not text:
        return None
    if not GATE_RE.fullmatch(text):
        raise ValueError(
            "Gates may only contain letters, numbers, spaces and - / . (max 12 characters)"
        )
    return text


def clean_signature_image(value) -> str | None:
    """Validate a drawn or pasted signature (PNG/JPEG/WebP data URL); empty returns None."""
    text = str(value or "").strip()
    if not text:
        return None
    if len(text) > MAX_SIGNATURE_CHARS:
        raise ValueError("The signature image is too large — please draw or paste a smaller signature.")
    match = SIGNATURE_DATA_RE.match(text)
    if not match:
        raise ValueError("The signature must be an image (PNG, JPEG or WebP).")
    payload = re.sub(r"\s+", "", match.group(2))
    try:
        raw = base64.b64decode(payload, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("The signature image could not be read.") from exc
    is_png = raw.startswith(b"\x89PNG\r\n\x1a\n")
    is_jpeg = raw.startswith(b"\xff\xd8\xff")
    is_webp = len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    if not (is_png or is_jpeg or is_webp):
        raise ValueError("The signature must be a PNG, JPEG or WebP image.")
    if len(raw) < 40:
        raise ValueError("The signature image is empty — please draw or paste your signature.")
    kind = "png" if is_png else ("jpeg" if is_jpeg else "webp")
    return f"data:image/{kind};base64,{payload}"


def _clean_simbrief_params(raw) -> dict[str, str]:
    """Keep only the allow-listed SimBrief extra form parameters as strings."""
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        raise ValueError("simbrief_params must be a JSON object")
    cleaned: dict[str, str] = {}
    for key, value in raw.items():
        name = str(key).strip().lower()
        if name == opsmeta.PLAN_KEY:
            # Dispatch-only OFP navlog snapshot (JSON string), kept as sent by the import.
            if isinstance(value, str) and value.strip() and len(value) <= 400_000:
                cleaned[opsmeta.PLAN_KEY] = value.strip()
            continue
        if name == opsmeta.TURN_KEY:
            # Dispatch-only per-flight turnaround override (minutes).
            try:
                minutes = int(str(value).strip())
            except (TypeError, ValueError):
                continue
            if 1 <= minutes <= opsmeta.MAX_TURN_MIN:
                cleaned[opsmeta.TURN_KEY] = str(minutes)
            continue
        if name == opsmeta.CANCELLED_KEY:
            # Dispatch-only soft-cancel flag.
            if str(value).strip().lower() in ("1", "true", "yes", "on"):
                cleaned[opsmeta.CANCELLED_KEY] = "1"
            continue
        if name == opsmeta.FULL_STOP_KEY:
            if str(value).strip().lower() in ("1", "true", "yes", "on"):
                cleaned[opsmeta.FULL_STOP_KEY] = "1"
            continue
        if name == opsmeta.TURNAROUND_KEY:
            if str(value).strip().lower() in ("1", "true", "yes", "on"):
                cleaned[opsmeta.TURNAROUND_KEY] = "1"
            continue
        if name == opsmeta.EARLY_TURN_KEY:
            if str(value).strip().lower() in ("1", "true", "yes", "on"):
                cleaned[opsmeta.EARLY_TURN_KEY] = "1"
            continue
        if name == opsmeta.DELAY_REASON_KEY:
            text = " ".join(str(value or "").split())
            if text:
                if len(text) > opsmeta.MAX_DELAY_REASON_CHARS:
                    raise ValueError(
                        f"Delay reason must be at most {opsmeta.MAX_DELAY_REASON_CHARS} characters."
                    )
                cleaned[opsmeta.DELAY_REASON_KEY] = text
            continue
        if name == opsmeta.PLANNED_DELAY_KEY:
            raw_delay = str(value if value is not None else "").strip()
            if raw_delay:
                try:
                    planned = int(raw_delay)
                except (TypeError, ValueError) as exc:
                    raise ValueError("Planned delay must be a whole number of minutes.") from exc
                if planned < 0 or planned > opsmeta.MAX_PLANNED_DELAY_MIN:
                    raise ValueError(
                        f"Planned delay must be between 0 and {opsmeta.MAX_PLANNED_DELAY_MIN} minutes."
                    )
                if planned > 0:
                    cleaned[opsmeta.PLANNED_DELAY_KEY] = str(planned)
            continue
        if name not in SIMBRIEF_EXTRA_KEYS or value is None:
            continue
        if isinstance(value, bool):
            if value:
                cleaned[name] = "1"
            continue
        text = str(value).strip()
        if not text:
            continue
        if len(text) > 160:
            raise ValueError(f"SimBrief parameter '{name}' is too long")
        cleaned[name] = text
    return cleaned


_AIRPORT_TYPE_LABELS = {
    "large_airport": "Large airport",
    "medium_airport": "Medium airport",
    "small_airport": "Small airport",
    "heliport": "Heliport",
    "seaplane_base": "Seaplane base",
    "closed": "Closed airport",
}

AIRPORT_TIER_LABELS = {
    "home_base": "Home base",
    "major": "Major airport",
    "regional": "Regional airport",
    "limited": "Limited handling",
}


def _next_leg(conn: sqlite3.Connection, flight: dict) -> dict | None:
    """The next filed flight on the same aircraft that departs this flight's destination."""
    legs = chain.chain_flights(conn, flight["aircraft_id"])
    index = next((i for i, item in enumerate(legs) if item["id"] == flight["id"]), None)
    if index is None or index + 1 >= len(legs):
        return None
    nxt = legs[index + 1]
    if nxt.get("origin_id") != flight.get("dest_id"):
        return None
    return nxt


def _gate_state(conn: sqlite3.Connection, flight: dict) -> dict:
    """Gates typed by the pilot for THIS flight only.

    A gate is never copied from another flight: the previous leg's arrival stand must not be
    applied to the next flight's departure (or arrival) automatically. Each flight starts
    with empty gates until the pilot enters them (or GSX fills the stand for the live flight).
    """
    stored_dep = (flight.get("dep_gate") or "").strip() or None
    stored_arr = (flight.get("arr_gate") or "").strip() or None
    dep_source = "manual" if stored_dep else None
    arr_source = "manual" if stored_arr else None
    source = "manual" if (stored_dep or stored_arr) else None
    return {
        "departure": stored_dep,
        "arrival": stored_arr,
        "departure_source": dep_source,
        "arrival_source": arr_source,
        "carried_from": None,
        "source": source,
        "source_label": "Manual" if source == "manual" else None,
        "ref": None,
        "departure_filed": stored_dep,
        "arrival_filed": stored_arr,
    }


def _sector_label(minutes: int) -> str:
    minutes = max(0, int(minutes))
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60}h{minutes % 60:02d}"


# Curated airport APU rules (researched from AIPs / airport user regulations).
#   arrival / start_*: minutes after in-block / before ETD allowed for APU use
#   fixed: airport provides fixed 400 Hz power + PCA at (most) stands
# Airports not listed fall back to the tier-based planning rules in _turnaround_plan.
APU_AIRPORT_RULES: dict[str, dict] = {
    "LSZH": {
        "name": "Zurich",
        "source": "AIP Switzerland LSZH AD 2.21 (APU) / Zurich Airport AGES report",
        "arrival": 10, "start_narrow": 10, "start_wide": 10,
        "fixed": True,
        "detail": (
            "Fixed airport 400 Hz power + PCA are the primary supply (mobile units as alternative); "
            "APU off on stand and used for engine start only, no earlier than 10 min before off-block. "
            "If fixed/mobile units are unavailable for the aircraft type, APU may start no earlier than "
            "50 min (narrowbody, code B/C) or 70 min (widebody, code D/E/F) before off-block, and must "
            "be off within 20 min after on-block. Airline practice reported at ZRH: APU off on hard "
            "stands once GPU is connected; air conditioning switched off around 10–25°C when not needed."
        ),
    },
    "LSGG": {
        "name": "Geneva",
        "source": "AIP Switzerland LSGG AD 2.21 (APU) / Genève Aéroport",
        "arrival": 5, "start_narrow": 5, "start_wide": 5,
        "fixed": True,
        "detail": (
            "Contact stands with fixed 400 Hz + PCA: fixed power and PCA are mandatory and APU use is "
            "forbidden except until connected and for ~5 min before engine start/pushback (or if fixed "
            "supplies are unserviceable). On stands with fixed power only, APU is allowed until connected "
            "and 5 min before start, or when climatic conditions require it; all other stands: APU max "
            "10 min after arrival and start no earlier than 30 min before departure."
        ),
    },
    "EGLL": {
        "name": "London Heathrow",
        "source": "Heathrow OSI 078 (Use of Aircraft Auxiliary Power Units)",
        "arrival": 10, "start_narrow": 15, "start_wide": 30,
        "fixed": True,
        "detail": (
            "Auxiliary power hierarchy: FEGP -> mobile GPU -> APU (PCA -> mobile PCA -> APU for cabin "
            "air). APU must be shut down within 10 min of arrival; restart no earlier than 15 min "
            "(narrowbody) or 30 min (widebody) before ETD. Night restrictions apply on some cargo "
            "stands (23:30–06:00)."
        ),
    },
    "EHAM": {
        "name": "Amsterdam Schiphol",
        "source": "Schiphol Airport APU rules / ILT enforcement",
        "arrival": 5, "start_narrow": 5, "start_wide": 10,
        "fixed": True,
        "detail": (
            "APU may run max 5 min after arrival; may start 5 min (narrowbody) or 10 min (widebody) "
            "before TOBT. Fixed power/PCA must be used when available; exemptions for OAT below −5°C or "
            "above +25°C; other exceptions need airport approval."
        ),
    },
    "LEPA": {
        "name": "Palma de Mallorca",
        "source": "AIP España AD 2 LEPA 20.2.1 (APRON)",
        "arrival": 2, "start_narrow": 6, "start_wide": 10,
        "fixed": True,
        "detail": (
            "Every stand with 400 Hz supply: use is mandatory. Contact stands: APU forbidden from 2 min "
            "after blocks-on until 6 min before TOBT (widebody: 5 min after blocks-on until 10 min "
            "before TOBT). Remote stands: APU forbidden from 10 min after in-block until 10 min before "
            "TOBT (widebody: 15 min after in-block until 50 min before departure). APU only when "
            "400 Hz/mobile units are inoperative or air conditioning is unavailable."
        ),
    },
    "EDDF": {
        "name": "Frankfurt",
        "source": "Fraport Airport User Regulations C2.1 §2.7 (Noise Protection)",
        "arrival": 5, "start_narrow": 5, "start_wide": 5,
        "fixed": True,
        "start_note": "restart no earlier than 5 min before boarding starts (Dispatch's boarding milestone is typically 35 min before ETD)",
        "detail": (
            "APU use kept to the strictly necessary minimum: APU off no later than the end of "
            "deboarding and restart no earlier than 5 min before boarding starts. Fixed 400 Hz at most "
            "stands; battery/mobile GPUs at the remaining positions."
        ),
    },
    "EDDH": {
        "name": "Hamburg",
        "source": "AIP Germany / Hamburg Airport local APU rules (EDDH AD 2.20)",
        "arrival": 0, "start_narrow": 8, "start_wide": 8,
        "fixed": True,
        "start_note": "start 8 min (pier) or 5 min (remote stand) before the last possible departure time",
        "detail": (
            "APU off directly after arrival when external power is available; pier stands use the "
            "central air and electricity supply, remote stands request mobile units. APU remains off "
            "for the whole stay and may only start 8 min (pier) or 5 min (remote stand) before the last "
            "possible time to leave the stand; exceptions via Hamburg Apron."
        ),
    },
    "EDDL": {
        "name": "Düsseldorf",
        "source": "AIP Germany / Düsseldorf Airport local APU rules (EDDL AD 2.20)",
        "arrival": 0, "start_narrow": 30, "start_wide": 30,
        "fixed": True,
        "start_note": "no earlier than 30 min before TOBT during the night period 22:00–06:00 local (daytime follow local external-power-first procedure)",
        "detail": (
            "Night period 22:00–06:00 local: landing aircraft switch the APU off immediately after "
            "arriving on stand; departing aircraft may start it no earlier than 30 min before TOBT. "
            "Exceptions require approval of the duty traffic manager."
        ),
    },
    "LFPG": {
        "name": "Paris Charles de Gaulle",
        "source": "French decree of 28 Jul 2023 (APU use at Paris CDG/Orly)",
        "arrival": 5, "start_narrow": 10, "start_wide": 10,
        "fixed": True,
        "detail": (
            "Fixed or mobile substitute power and air conditioning are mandatory when available. "
            "Equipped stand: APU limited to 5 min after arrival and 10 min before scheduled departure. "
            "Unequipped stand: 30 min before departure for aircraft under 140 t, 60 min for 140 t and "
            "above; 20 / 30 min after arrival respectively."
        ),
    },
    "LFPO": {
        "name": "Paris Orly",
        "source": "French decree of 28 Jul 2023 (APU use at Paris CDG/Orly)",
        "arrival": 5, "start_narrow": 10, "start_wide": 10,
        "fixed": True,
        "detail": (
            "Same Paris rules as CDG: equipped stands 5 min after arrival / 10 min before departure; "
            "unequipped stands 30 min before departure under 140 t or 60 min at/above 140 t "
            "(20 / 30 min after arrival)."
        ),
    },
    "LFPB": {
        "name": "Paris Le Bourget",
        "source": "French decree of 28 Jul 2023 / ACNUSA guidance for Le Bourget",
        "arrival": 5, "start_narrow": 10, "start_wide": 10,
        "fixed": True,
        "detail": (
            "On stands with ground air and power: APU limited to 5 min after arrival and 10 min before "
            "EOBT. On stands without these services: 20 min after arrival and 45 min before EOBT. "
            "Fines are enforced via ACNUSA."
        ),
    },
    "LFML": {
        "name": "Marseille Provence",
        "source": "French local APU ordinance (Marseille Provence)",
        "arrival": 10, "start_narrow": 10, "start_wide": 10,
        "fixed": True,
        "detail": (
            "When alternative electricity and heating/cooling are available, APU use is limited to "
            "10 min before scheduled departure and 10 min after arrival."
        ),
    },
    "EKCH": {
        "name": "Copenhagen",
        "source": "CPH A-CDM APU rules (ALIGHT WP6 / Copenhagen Airports practice)",
        "arrival": 5, "start_narrow": 5, "start_wide": 5,
        "fixed": True,
        "detail": (
            "APU may be used 5 min after on-block and may only start 5 min before TOBT. Dispensation "
            "via Airside Operations for OAT below −10°C or above +25°C, or when airport power/air is "
            "unserviceable."
        ),
    },
    "ESSA": {
        "name": "Stockholm Arlanda",
        "source": "Swedavia / Stockholm Arlanda APU rules",
        "arrival": 5, "start_narrow": 5, "start_wide": 5,
        "fixed": True,
        "detail": (
            "APU only for engine start or cabin temperature control; may start no earlier than 5 min "
            "before estimated departure. Exemptions for ground-power faults or when OAT exceeds +25°C "
            "and cabin air cannot be circulated otherwise."
        ),
    },
    "LEMD": {
        "name": "Madrid Barajas",
        "source": "AIP España AD 2 LEMD local regulations (APU restrictions)",
        "arrival": 2, "start_narrow": 5, "start_wide": 5,
        "fixed": True,
        "detail": (
            "Equipped stands: APU forbidden between 2 min after blocks-on and 5 min before off-blocks "
            "(widebody exceptions up to 15 min after arrival / from 50 min before off-blocks on "
            "restricted stands). Remote stands: 10 min after blocks-on / 10 min before off-blocks. "
            "Night restrictions apply on some stands."
        ),
    },
    "LEBL": {
        "name": "Barcelona El Prat",
        "source": "Aena / Barcelona El Prat fixed ground power & PCA mandate",
        "arrival": 2, "start_narrow": 5, "start_wide": 5,
        "fixed": True,
        "detail": (
            "Fixed 400 Hz ground power and PCA are mandatory from 2 min after arrival at the terminal "
            "gate until 5 min before departure; APU only if fixed/mobile systems are unavailable."
        ),
    },
    "EGGD": {
        "name": "Bristol",
        "source": "Bristol Airport OSI ENV-005 (Use of APU and FEGP)",
        "arrival": 0, "start_narrow": 10, "start_wide": 10,
        "fixed": False,
        "detail": (
            "APU should be switched off as soon as practicable on arrival; restart no earlier than "
            "10 min before departure, except when OAT is below +10°C or above +20°C. Between 23:30 "
            "and 06:00 local, APU start needs Airside Operations approval."
        ),
    },
}


def _turnaround_plan(
    airport: dict,
    turn: dict,
    next_leg: dict | None = None,
    fallback_eta_utc: str | None = None,
) -> dict:
    """Rule-based turnaround plan for the stop at ``airport``.

    Combines the aircraft family, airport role/infrastructure, and the next
    sector (block time and local departure hour) to decide the ground services,
    APU policy and ground-support equipment — see README for the assumptions
    and sources behind the thresholds.
    """
    cat = str(turn.get("category") or "medium").lower()
    icao = airport.get("icao") or ""
    airport_type = str(airport.get("airport_type") or "").strip().lower()
    scheduled = bool(airport.get("scheduled_service"))
    if turn.get("is_home_base"):
        tier = "home_base"
    elif airport_type == "large_airport" and scheduled:
        tier = "major"
    elif scheduled:
        tier = "regional"
    else:
        tier = "limited"

    # ---- Next sector: use the next filed leg on this aircraft, otherwise plan
    # for a typical 1h30 sector departing after the minimum turnaround.
    if next_leg and int(next_leg.get("block_min") or 0) > 0:
        block = int(next_leg["block_min"])
        dep_utc = parse_iso(next_leg["etd_utc"])
        estimated = False
        next_number = next_leg.get("flight_number") or "Next leg"
        next_dest = next_leg.get("dest_iata") or next_leg.get("dest_icao") or "?"
        basis_label = (
            f"{next_number} {icao} → {next_dest} · {_sector_label(block)} sector · "
            f"departs {dep_utc.astimezone(ZoneInfo(airport.get('tz') or 'UTC')).strftime('%H:%M')} {next_dest} LT"
        )
    else:
        block = 90
        base = parse_iso(fallback_eta_utc) if fallback_eta_utc else now_utc()
        dep_utc = base + timedelta(minutes=int(turn.get("min_turn") or 45))
        estimated = True
        next_number = None
        next_dest = None
        basis_label = "No onward leg filed — planning for a typical 1h30 sector"
    tz_name = airport.get("tz") or "UTC"
    dep_local = dep_utc.astimezone(ZoneInfo(tz_name))
    dep_hhmm = dep_local.strftime("%H:%M")
    hour = dep_local.hour
    if 5 <= hour < 11:
        tod, tod_label = "breakfast", "Breakfast"
    elif 11 <= hour < 15:
        tod, tod_label = "lunch", "Lunch"
    elif 15 <= hour < 18:
        tod, tod_label = "afternoon", "Afternoon snack"
    elif 18 <= hour < 23:
        tod, tod_label = "dinner", "Dinner"
    else:
        tod, tod_label = "night", "Night / light service"
    is_heavy = cat == "heavy"

    # ---- Power & air-conditioning / APU policy --------------------------------
    # Curated airport APU rule first; otherwise the hierarchy is
    # fixed ground power + PCA -> mobile GPU + PCA -> APU. At non-curated
    # regional outstations APU stays on for short turns and widebodies.
    rule = APU_AIRPORT_RULES.get(icao.upper())
    turn_min = int(turn.get("min_turn") or 45)
    apu_start_before_min = None
    rule_source = None
    rule_name = None
    if rule:
        fixed_power = bool(rule.get("fixed"))
        apu_mode = "off"
        apu_badge = "APU OFF"
        apu_label = "APU OFF on stand"
        power_source = (
            "Fixed 400 Hz GPU + PCA (mobile fallback)"
            if fixed_power
            else "GPU + PCA (mobile; fixed where available)"
        )
        apu_start_before_min = int(
            rule["start_wide" if is_heavy else "start_narrow"]
        )
        start_note = rule.get("start_note") or (
            f"restart no earlier than ~{apu_start_before_min} min before ETD"
        )
        power_detail = f"{rule['detail']} Plan: APU off on stand; {start_note}."
        rule_source = rule["source"]
        rule_name = rule["name"]
    elif tier == "home_base":
        fixed_power = True
        apu_mode = "off"
        apu_badge = "APU OFF"
        apu_label = "APU OFF on stand"
        power_source = "Fixed 400 Hz ground power (FEGP) + fixed PCA"
        apu_start_before_min = 30 if is_heavy else 15
        power_detail = (
            "Connect fixed 400 Hz ground power and fixed PCA after chocks; shut down "
            "the APU within ~10 min of arrival. Start the APU again no earlier than "
            f"~{apu_start_before_min} min before ETD for engine start."
        )
    elif tier == "major":
        fixed_power = True
        apu_mode = "off"
        apu_badge = "APU OFF"
        apu_label = "APU OFF — ground power + PCA"
        power_source = "Fixed 400 Hz GPU + PCA (mobile GPU/PCA fallback)"
        apu_start_before_min = 30 if is_heavy else 15
        power_detail = (
            "Airport not in the curated APU rule table — planning assumes fixed 400 Hz "
            "ground power and PCA at a large scheduled airport (mobile fallback); shut "
            "down the APU once connected (~10 min after arrival). Start the APU again "
            f"no earlier than ~{apu_start_before_min} min before ETD; follow local AIP "
            "and noise rules."
        )
    elif tier == "regional":
        short_turn = turn_min <= (60 if is_heavy else 45)
        if is_heavy or short_turn:
            fixed_power = False
            apu_mode = "on"
            apu_badge = "APU ON"
            apu_label = "APU stays ON"
            power_source = "APU running (mobile GPU + PCA if available)"
            if is_heavy:
                power_detail = (
                    f"Widebody at a regional outstation ({turn_min} min turnaround): keep "
                    "the APU running as the primary power and air source; mobile GPU + PCA "
                    "if available."
                )
                if short_turn:
                    power_detail += (
                        " The short turnaround also makes a GPU/PCA changeover impractical."
                    )
            else:
                power_detail = (
                    f"Short turnaround ({turn_min} min) at a regional outstation: keep the "
                    "APU running — no practical time to connect and disconnect mobile GPU/PCA "
                    "reliably; request mobile units if available."
                )
        else:
            fixed_power = False
            apu_mode = "off_if_available"
            apu_badge = "GPU + PCA"
            apu_label = "APU off once GPU + PCA connected"
            power_source = "Mobile GPU + mobile PCA"
            power_detail = (
                f"Regional outstation with a longer turnaround ({turn_min} min): mobile "
                "GPU + PCA preferred; APU off once connected. If neither unit is available, "
                "keep the APU running for the turnaround."
            )
    else:
        fixed_power = False
        apu_mode = "on"
        apu_badge = "APU ON"
        apu_label = "APU stays ON"
        power_source = "APU running (mobile GPU only if available)"
        power_detail = (
            "Limited handling: no fixed PCA guaranteed — keep the APU running for "
            "electrical power and air-conditioning; request a mobile GPU if available."
        )
    power = {
        "tier": tier,
        "tier_label": AIRPORT_TIER_LABELS[tier],
        "mode": apu_mode,
        "badge": apu_badge,
        "label": apu_label,
        "source": power_source,
        "detail": power_detail,
        "start_apu_before_min": apu_start_before_min,
        "fixed_power": fixed_power,
        "rule_name": rule_name,
        "rule_source": rule_source,
    }

    # ---- Passenger access -----------------------------------------------------
    if tier in ("home_base", "major"):
        access_label = "Jet bridge (or passenger stairs at remote stand)"
        access_detail = (
            "Contact stand: jet bridge; remote stand: passenger stairs at the forward "
            "and aft doors."
        )
        access_equipment = "Jet bridge (stairs at remote stand)"
    elif tier == "regional":
        access_label = "Passenger stairs"
        access_detail = "Forward/aft passenger stairs where available; no fixed jet bridge guaranteed."
        access_equipment = "Passenger stairs"
    else:
        access_label = "Passenger stairs / aircraft airstairs"
        access_detail = (
            "Remote stand: passenger stairs; A220 can use built-in airstairs if no stair "
            "unit is available."
        )
        access_equipment = "Passenger stairs (or A220 airstairs)"

    # ---- Baggage / cargo ------------------------------------------------------
    if is_heavy:
        baggage_name = "Cargo & baggage unloading / loading"
        baggage_method = "ULD"
        baggage_detail = (
            "Belly/main-deck ULD containers and pallets: offload inbound, load outbound "
            "to the load plan; NOTOC for dangerous goods."
        )
        baggage_equipment = "Cargo high-loaders + ULD dollies + tug"
    else:
        baggage_name = "Baggage unloading & loading"
        baggage_method = "bulk"
        baggage_detail = (
            "Bulk hold: offload inbound bags, separate transfer bags, load outbound to "
            "the load plan."
        )
        baggage_equipment = "Belt loader + baggage tug & carts"

    # ---- Catering (next-sector based; SWISS-style short-haul rules) -----------
    if block < 50:
        catering_required = False
        catering_level = "none"
        catering_name = "Catering — not required (very short sector)"
        catering_detail = (
            "Sector under 50 min: complimentary water & chocolate only, no SWISS "
            "Saveurs/menu service — check bar stock; no catering truck needed."
        )
    elif block < 180:
        catering_required = True
        catering_level = "standard"
        catering_name = f"Catering — {tod_label.lower()} service"
        catering_detail = (
            "Short/medium-haul European service: SWISS Saveurs / bar stock and cold "
            "meals (hot meals in Business on longer short-haul sectors); trolley "
            "exchange by catering truck."
        )
    elif block < 360:
        catering_required = True
        catering_level = "enhanced"
        catering_name = f"Catering — {tod_label.lower()} hot meal service"
        catering_detail = (
            "Medium-haul: hot meal service in Business, full SWISS Saveurs/bar stock in "
            "Economy; expanded trolley load."
        )
    else:
        catering_required = True
        catering_level = "full"
        catering_name = "Full catering — long-haul service"
        catering_detail = (
            "Long-haul (6h+): multi-course meal service in Business/First, two meal "
            "services/trolleys, bar, amenity and duty-free stock; heavy galley load."
        )
    if is_heavy and catering_level == "standard":
        catering_level = "enhanced"
        catering_name = f"Catering — {tod_label.lower()} hot meal service"
        catering_detail = (
            "Widebody: hot meal service in premium cabins, full bar and Buy-on-Board "
            "stock for the sector; larger trolley load."
        )
    catering = {
        "required": catering_required,
        "level": catering_level,
        "name": catering_name,
        "badge": "Catering required" if catering_required else "No catering",
        "detail": catering_detail,
        "equipment": "Catering high-loader truck" if catering_required else None,
        "time_of_day": tod,
        "time_of_day_label": tod_label,
    }

    # ---- Cabin cleaning -------------------------------------------------------
    if block >= 360 or (is_heavy and block >= 180):
        cleaning_level = "deep"
        cleaning_label = "Deep clean"
        cleaning_detail = (
            "All cabins deep-cleaned, floors/carpets, galleys and lavatories detailed, "
            "blankets/amenities restocked; needs a longer ground time."
        )
    elif block >= 90:
        cleaning_level = "standard"
        cleaning_label = "Standard clean"
        cleaning_detail = (
            "Full rubbish removal, seat/tray wipe-down, lavatory and galley clean, "
            "headrest covers as required."
        )
    else:
        cleaning_level = "quick"
        cleaning_label = "Quick tidy"
        cleaning_detail = (
            "Rubbish, seat pockets, lavatory restock and galley tidy plus security "
            "search — no deep clean."
        )
    cleaning = {
        "level": cleaning_level,
        "label": cleaning_label,
        "detail": cleaning_detail,
        "equipment": "Cabin cleaning team & cart",
    }

    # ---- Lavatory service -----------------------------------------------------
    lav_required = block >= 60 or is_heavy
    if lav_required:
        lav_short = "full service"
        lav_name = "Lavatory service — full service"
        lav_detail = "Drain, rinse and recharge toilets; restock soap, paper and toiletries."
    else:
        lav_short = "check / top-up as required"
        lav_name = "Lavatory service — check / top-up as required"
        lav_detail = (
            "Short sector: check levels and empty waste as required — full drain and "
            "recharge not normally needed."
        )
    lavatory = {
        "required": lav_required,
        "level": "service" if lav_required else "check",
        "name": lav_name,
        "badge": "Lavatory service" if lav_required else "Lavatory check",
        "detail": lav_detail,
        "equipment": "Lavatory service truck",
    }

    # ---- Potable water --------------------------------------------------------
    if is_heavy or block >= 360:
        water_level, water_required = "full", True
        water_name = "Potable water — full uplift"
        water_detail = "Drain/flush and fill potable water to 100% for the long sector; check water quality."
    elif block >= 120:
        water_level, water_required = "top_up", True
        water_name = "Potable water — top-up"
        water_detail = "Top up potable water for the next sector; check quantity and quality."
    else:
        water_level, water_required = "check", False
        water_name = "Potable water — check only"
        water_detail = "Next sector is short: check water quantity on board — full uplift not normally required."
    potable_water = {
        "required": water_required,
        "level": water_level,
        "name": water_name,
        "badge": "Potable water" if water_required else "Water check only",
        "detail": water_detail,
        "equipment": "Potable water truck / cart" if water_required else None,
    }

    # ---- Refuelling -----------------------------------------------------------
    fuel_method = "hydrant" if tier in ("home_base", "major") else "truck"
    fuel_equipment = "Hydrant dispenser" if fuel_method == "hydrant" else "Fuel truck"
    fuel_detail = (
        "Uplift to crew/SimBrief figure; confirm tankering if sufficient fuel remains. "
        "No refuelling with passengers on board unless approved procedures allow."
    )
    fuel = {
        "required": True,
        "method": fuel_method,
        "name": f"Refuelling — {fuel_equipment.lower()}",
        "badge": f"Refuel — {fuel_equipment.lower()}",
        "detail": fuel_detail,
        "equipment": fuel_equipment,
    }

    # ---- Walkaround / engineering / crew --------------------------------------
    if is_heavy:
        walkaround_name = "Engineering & walkaround check"
        walkaround_detail = (
            "Transit/engineering walkaround, tyres/brakes, fluids and cabin defect "
            "check; MEL status before dispatch."
        )
        crew_name = "Crew change & dispatch"
        crew_detail = "Long-haul crew change/handover and dispatch release/flight plan checks."
    else:
        walkaround_name = "Aircraft walkaround & dispatch"
        walkaround_detail = (
            "Pilot/engineering walkaround, chocks and cones, door and MEL status, "
            "loadsheet before dispatch."
        )
        crew_name = None
        crew_detail = None

    # ---- De-icing (seasonal standby, on request only) -------------------------
    winter = dep_local.month in (11, 12, 1, 2, 3)
    if winter:
        deice_detail = (
            "Rig on standby: de-icing/anti-icing only if frost, snow or freezing "
            "precipitation contaminates the aircraft."
        )
    else:
        deice_detail = (
            "Out of season — on request only if early/late-season frost requires it."
        )
    deicing = {"standby": winter, "name": "De-icing / anti-icing — on request", "detail": deice_detail}

    pushback = {
        "name": "Pushback tug + towbar",
        "detail": "Connect after doors closed; pushback and engine start per local procedure.",
    }

    # ---- Service groups (for the dropdowns) -----------------------------------
    # The equipment that performs each service is attached to the service itself, so the
    # services list is the single place that names equipment (no second equipment list).
    standard_items = [
        {"name": "Passenger deboarding & boarding", "detail": access_detail, "required": True, "equipment": access_equipment},
        {"name": baggage_name, "detail": baggage_detail, "required": True, "equipment": baggage_equipment},
        {"name": walkaround_name, "detail": walkaround_detail, "required": True, "equipment": "Chocks & safety cones"},
    ]
    if crew_name:
        standard_items.append({"name": crew_name, "detail": crew_detail, "required": True, "equipment": None})
    standard_items.extend([
        {"name": "Ground power & air", "detail": power_detail, "required": True, "equipment": None},
        {"name": f"Cabin cleaning — {cleaning_label.lower()}", "detail": cleaning_detail, "required": True, "equipment": "Cabin cleaning team & cart"},
        {"name": lav_name, "detail": lav_detail, "required": True, "equipment": "Lavatory service truck"},
        {"name": fuel["name"], "detail": fuel_detail, "required": True, "equipment": fuel_equipment},
        {"name": "Pushback", "detail": pushback["detail"], "required": True, "equipment": pushback["name"]},
    ])
    additional_items = [
        {"name": catering["name"], "detail": catering_detail, "required": catering_required,
         "equipment": catering["equipment"] if catering_required else None},
        {"name": water_name, "detail": water_detail, "required": water_required,
         "equipment": potable_water["equipment"] if water_required else None},
        {"name": deicing["name"], "detail": deice_detail, "required": False,
         "equipment": "De-icing rig" if winter else None},
    ]
    groups = [
        {"key": "standard", "label": "Standard services", "items": standard_items},
        {"key": "additional", "label": "Additional services (as required)", "items": additional_items},
    ]

    # ---- Ground support equipment --------------------------------------------
    if fixed_power and tier == "home_base":
        power_equipment = [
            {"name": "Fixed 400 Hz ground power (FEGP)", "detail": "Gate supply; APU off within ~10 min of arrival."},
            {"name": "Fixed PCA (pre-conditioned air)", "detail": "Cabin heating/cooling from gate supply; APU off."},
        ]
    elif fixed_power:
        power_equipment = [
            {"name": "Fixed 400 Hz GPU + PCA", "detail": f"Use fixed gate supply where available; mobile GPU/PCA fallback. {rule_source or 'Local airport practice.'}".strip()},
        ]
    elif apu_mode in ("off", "off_if_available"):
        power_equipment = [
            {"name": "Mobile GPU + mobile PCA", "detail": "Connect if available; otherwise APU stays running. " + (rule_source or "").strip()},
        ]
    else:
        power_equipment = [
            {"name": "APU (running)", "detail": f"{power_detail} {rule_source or ''}".strip()},
        ]
    for _item in standard_items:
        if _item["name"] == "Ground power & air":
            _item["equipment"] = " + ".join(piece["name"] for piece in power_equipment)
    equipment: list[dict] = [*power_equipment, {"name": access_equipment, "detail": access_detail}]
    equipment.append({"name": baggage_equipment, "detail": baggage_detail})
    equipment.append({"name": fuel_equipment, "detail": fuel_detail})
    equipment.append({"name": "Lavatory service truck", "detail": lav_detail})
    if water_required:
        equipment.append({"name": "Potable water truck / cart", "detail": water_detail})
    if catering_required:
        equipment.append({"name": "Catering high-loader truck", "detail": catering_detail})
    equipment.append({"name": "Cabin cleaning team & cart", "detail": cleaning_detail})
    equipment.append({"name": pushback["name"], "detail": pushback["detail"]})
    if winter:
        equipment.append({"name": "De-icing rig", "detail": deice_detail})
    equipment.append({"name": "Chocks & safety cones", "detail": "Secure the aircraft and mark danger zones before equipment approaches."})

    plan_notes = [
        "Service plan is rule-based: aircraft family, airport role/infrastructure, next-sector block time and local departure time. Adjust for actual load, tankering, weather and local handler procedures.",
        (
            f"APU rule at {icao}: {rule_source}. {power_detail}"
            if rule_source
            else "APU hierarchy follows airport practice: fixed ground power + PCA first, then mobile GPU + PCA, and APU only when external power/air is not available. At non-curated regional outstations the APU stays on for short turnarounds and widebody aircraft."
        ),
    ]
    return {
        "basis": {
            "next_flight_number": next_number,
            "from_icao": icao,
            "to_icao": next_leg.get("dest_icao") if next_leg else None,
            "to_iata": next_leg.get("dest_iata") if next_leg else None,
            "block_min": block,
            "sector": _sector_label(block),
            "departure_utc": iso(dep_utc),
            "departure_local": dep_hhmm,
            "time_of_day": tod,
            "time_of_day_label": tod_label,
            "estimated": estimated,
            "label": basis_label,
        },
        "airport_tier": tier,
        "airport_tier_label": AIRPORT_TIER_LABELS[tier],
        "power": power,
        "access": {"label": access_label, "detail": access_detail, "equipment": access_equipment},
        "baggage": {"name": baggage_name, "method": baggage_method, "detail": baggage_detail, "equipment": baggage_equipment},
        "fuel": fuel,
        "catering": catering,
        "cleaning": cleaning,
        "lavatory": lavatory,
        "potable_water": potable_water,
        "deicing": deicing,
        "pushback": pushback,
        "groups": groups,
        "equipment": equipment,
        "notes": plan_notes,
    }


def _airport_notams(plan: dict | None, icao: str) -> list[str]:
    """NOTAMs for one airport from the stored SimBrief OFP plan."""
    if not isinstance(plan, dict):
        return []
    key = str(icao or "").strip().upper()
    if not key:
        return []

    def norm_list(vals) -> list:
        if isinstance(vals, str):
            vals = [vals]
        if not isinstance(vals, list):
            return []
        out: list = []
        keys = ("id", "icao", "name", "kind", "nrc", "qcode", "effective", "expire", "text", "report")
        for item in vals:
            if isinstance(item, dict):
                if item.get("text") or item.get("id"):
                    rec = {k: str(item.get(k) or "").strip()[:1800] for k in keys if str(item.get(k) or "").strip()}
                    if rec.get("text") and rec not in out:
                        out.append(rec)
                    continue
                item = item.get("notam") or item.get("text") or item.get("raw") or ""
            text = str(item or "").strip()
            if text and text not in out:
                out.append(text[:1800])
        # Legacy imported OFPs stored SimBrief's flattened token list instead of NOTAM
        # records. Keep only the full raw NOTAM strings from that flat token soup so old
        # flights still show readable NOTAMs; a fresh OFP import gives full structured cards.
        if out and all(isinstance(x, str) for x in out):
            avg_len = sum(len(x) for x in out) / len(out)
            if avg_len < 45:
                full = [x for x in out if len(x) >= 45 and ("\n" in x or ")" in x or "SNOWTAM" in x.upper())]
                if full:
                    return full[:20]
        return out[:20]

    raw = plan.get("notams")
    if isinstance(raw, dict):
        for k, v in raw.items():
            if str(k).upper() == key:
                got = norm_list(v)
                if got:
                    return got
    briefing = plan.get("briefing") if isinstance(plan.get("briefing"), dict) else {}
    if isinstance(briefing.get("notams"), dict):
        for k, v in briefing["notams"].items():
            if str(k).upper() == key:
                got = norm_list(v)
                if got:
                    return got
    for side in ("origin", "dest", "alternate"):
        ap = briefing.get(side) if isinstance(briefing.get(side), dict) else {}
        if str(ap.get("icao") or "").upper() == key:
            got = norm_list(ap.get("notams"))
            if got:
                return got
    return []


def _arrival_briefing(
    airport: dict,
    runways: list[dict],
    turn: dict,
    next_leg: dict | None = None,
    fallback_eta_utc: str | None = None,
) -> dict:
    """What the pilot needs to know at the destination airport."""
    cat = turn["category"]
    icao = airport.get("icao") or ""
    airport_type = str(airport.get("airport_type") or "").strip().lower()
    type_label = _AIRPORT_TYPE_LABELS.get(
        airport_type, airport_type.replace("_", " ").title() if airport_type else "Airport"
    )
    role = turn["role"]
    notes: list[str] = []
    if turn["is_home_base"]:
        notes.append(
            f"Home base {icao}: full SWISS ground handling, engineering and crew "
            "support — no outstation buffer."
        )
    elif role == "outstation":
        notes.append(
            f"{icao} is an outstation (not one of the SWISS home bases ZRH / GVA): "
            f"add {turn['outstation_extra_min']} min to the {turn['base_turn_min']}' "
            f"{cat} minimum for local handling and coordination."
        )
        if turn["limited_handling"]:
            notes.append(
                f"{type_label} with limited handling — confirm fuel, handling and "
                "services before departure."
            )
    if not runways:
        notes.append("No open runway data on file — verify the airport before filing.")
    notes.append(
        "Planning minimums — real turnarounds can run longer (stand, handling, "
        "traffic, de-icing), and not every service is done on every turn."
    )
    plan = _turnaround_plan(airport, turn, next_leg=next_leg, fallback_eta_utc=fallback_eta_utc)
    plan["notes"] = plan["notes"] + notes
    standard = plan["groups"][0]["items"]
    additional = plan["groups"][1]["items"]
    return {
        "airport": {
            "icao": icao,
            "iata": airport.get("iata"),
            "name": airport.get("name"),
            "city": airport.get("city"),
            "country": airport.get("country"),
            "tz": airport.get("tz") or "UTC",
            "lat": airport.get("lat"),
            "lon": airport.get("lon"),
            "elevation_ft": airport.get("elevation_ft"),
            "airport_type": airport_type or None,
            "type_label": type_label,
            "scheduled_service": bool(airport.get("scheduled_service")),
            "is_home_base": turn["is_home_base"],
            "role": role,
        },
        "runways": runways,
        "turnaround": {
            "min_turn": turn["min_turn"],
            "base_turn_min": turn["base_turn_min"],
            "outstation_extra_min": turn["outstation_extra_min"],
            "custom_min": turn.get("custom_turn_min"),
            "auto_return_turn": bool(turn.get("auto_return_turn")),
            "auto_return_turn_min": turn.get("auto_return_turn_min"),
            "auto_return_next_flight": turn.get("auto_return_next_flight"),
            "category": cat,
            "category_label": turn["category_label"],
            "role": role,
            "is_home_base": turn["is_home_base"],
            "limited_handling": turn["limited_handling"],
        },
        "turnaround_plan": plan,
        # Legacy flat lists kept for API compatibility.
        "tasks": [item["name"] for item in standard],
        "tasks_as_required": [item["name"] for item in additional if item["required"]],
        "notes": plan["notes"],
    }

_FLIGHT_SQL = """
SELECT f.*,
       l_ac.id AS ac_id, l_ac.reg AS ac_reg, l_ac.icao24 AS ac_icao24,
       l_ac.type_icao AS ac_type, l_ac.type_name AS ac_type_name,
       l_ac.min_turn AS ac_min_turn, l_ac.category AS ac_category,
       l_ac.airline_id AS ac_airline_id,
       al.icao AS al_icao, al.iata AS al_iata, al.name AS al_name,
       al.turn_min AS al_turn_min, al.cost_index AS al_cost_index,
       al.load_factor AS al_load_factor, al.callsign AS al_callsign,
       o.icao AS origin_icao, o.iata AS origin_iata, o.name AS origin_name,
       o.city AS origin_city, o.tz AS origin_tz, o.max_taxi_out AS origin_taxi_out,
       o.lat AS origin_lat, o.lon AS origin_lon, o.country AS origin_country,
       d.icao AS dest_icao, d.iata AS dest_iata, d.name AS dest_name,
       d.city AS dest_city, d.tz AS dest_tz, d.max_taxi_in AS dest_taxi_in,
       d.lat AS dest_lat, d.lon AS dest_lon, d.country AS dest_country
FROM flight f
JOIN aircraft l_ac ON l_ac.id = f.aircraft_id
JOIN airline al ON al.id = l_ac.airline_id
JOIN airport o ON o.id = f.origin_id
JOIN airport d ON d.id = f.dest_id
WHERE f.id = ?
"""


def _all_settings(conn: sqlite3.Connection) -> dict:
    return {r["key"]: r["value"] for r in rows(conn, "SELECT * FROM settings")}


def _base_flight(conn: sqlite3.Connection, flight_id: int) -> dict:
    record = row(conn, _FLIGHT_SQL, (flight_id,))
    if not record:
        raise LookupError(f"Flight {flight_id} not found")
    return record


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


# Rough block-average fuel flows (kg per hour) used for the Fleet estimates.
# These are planning approximations, not flight-plan fuel figures.
FUEL_FLOW_KG_PER_H = {
    "BCS1": 1900, "BCS2": 2050, "BCS3": 2100,
    "E170": 1300, "E175": 1400, "E190": 1600, "E195": 1800,
    "E290": 1700, "E295": 1900,
    "CRJ2": 1100, "CRJ7": 1300, "CRJ9": 1500, "CRJX": 1600,
    "AT45": 700, "AT72": 750, "AT76": 800, "DH8D": 900,
    "A318": 2000, "A319": 2200, "A320": 2400, "A321": 2700,
    "A332": 5200, "A333": 5500, "A338": 5000, "A339": 5300,
    "A342": 5800, "A343": 6100, "A345": 6600, "A346": 7000,
    "A359": 5800, "A35K": 6300, "A388": 11500,
    "B733": 2300, "B734": 2350, "B735": 2250, "B736": 2300,
    "B737": 2350, "B738": 2500, "B739": 2600, "B752": 3200, "B753": 3400,
    "B762": 4400, "B763": 4800, "B764": 5000,
    "B772": 6800, "B77L": 7000, "B773": 7300, "B77W": 7500,
    "B788": 5200, "B789": 5500, "B78X": 5900,
    "B744": 10500, "B748": 10000,
    "PC12": 250, "PC24": 300, "C56X": 500, "C525": 350,
}
FUEL_FLOW_FALLBACK = {"light": 1600, "medium": 2400, "heavy": 6000}
KM_TO_NM = 0.5399568


def fuel_flow_kg_h(type_icao: str | None, category: str | None = "medium") -> int:
    code = str(type_icao or "").strip().upper()
    if code in FUEL_FLOW_KG_PER_H:
        return FUEL_FLOW_KG_PER_H[code]
    return FUEL_FLOW_FALLBACK.get(str(category or "medium").lower(), 2400)


def estimate_fuel_burn_kg(
    block_min: int | None, type_icao: str | None, category: str | None = "medium"
) -> int:
    """Estimated trip fuel: block hours × typical type fuel flow, rounded to 10 kg."""
    try:
        hours = max(0.0, float(block_min or 0)) / 60.0
    except (TypeError, ValueError):
        return 0
    if hours <= 0:
        return 0
    return int(round(fuel_flow_kg_h(type_icao, category) * hours / 10.0) * 10)


def flight_distance_nm(origin: dict, dest: dict) -> int | None:
    """Great-circle distance between two airport records in nautical miles."""
    try:
        km = _haversine_km(
            float(origin["lat"]), float(origin["lon"]),
            float(dest["lat"]), float(dest["lon"]),
        )
    except (KeyError, TypeError, ValueError):
        return None
    return int(round(km * KM_TO_NM))


class AircraftLockedError(ValueError):
    """The selected aircraft already has a planned flight in that time block."""


def _interval(record: dict) -> tuple[datetime, datetime]:
    """Effective occupied [start, end] for a flight, including tracker actuals."""
    starts = []
    ends = []
    for key in ("etd_utc", "actual_out_utc", "actual_off_utc"):
        value = record.get(key)
        if value:
            starts.append(parse_iso(value))
    for key in ("eta_utc", "actual_in_utc", "actual_on_utc"):
        value = record.get(key)
        if value:
            ends.append(parse_iso(value))
    if not starts or not ends:
        start = parse_iso(record["etd_utc"])
        end = parse_iso(record["eta_utc"])
        return start, end
    start, end = min(starts), max(ends)
    return start, (end if end > start else start + (max(ends) - min(starts)))


def aircraft_conflicts(
    conn: sqlite3.Connection,
    aircraft_id: int,
    start: datetime,
    end: datetime,
    exclude_flight_id: int | None = None,
) -> list[dict]:
    """Flights on this aircraft whose occupied interval overlaps [start, end]."""
    found = rows(
        conn,
        """SELECT f.id, f.flight_number, f.callsign, f.etd_utc, f.eta_utc,
                  f.actual_out_utc, f.actual_off_utc, f.actual_on_utc,
                  f.actual_in_utc, f.owner_name, f.simbrief_params_json,
                  o.iata AS origin_iata, o.icao AS origin_icao,
                  d.iata AS dest_iata, d.icao AS dest_icao
           FROM flight f
           JOIN airport o ON o.id = f.origin_id
           JOIN airport d ON d.id = f.dest_id
           WHERE f.aircraft_id = ?
           ORDER BY f.etd_utc, f.id""",
        (aircraft_id,),
    )
    conflicts: list[dict] = []
    for record in found:
        if exclude_flight_id is not None and int(record["id"]) == int(exclude_flight_id):
            continue
        # A cancelled flight stays on file but releases the aircraft: it never locks it.
        if opsmeta.is_cancelled(record.get("simbrief_params_json")):
            continue
        f_start, f_end = _interval(record)
        if start < f_end and end > f_start:
            record["_start"] = f_start
            record["_end"] = f_end
            conflicts.append(record)
    return conflicts


def check_aircraft_lock(
    conn: sqlite3.Connection,
    aircraft: dict,
    start: datetime,
    end: datetime,
    exclude_flight_id: int | None = None,
) -> None:
    """Raise AircraftLockedError when the aircraft is already planned then."""
    conflicts = aircraft_conflicts(conn, aircraft["id"], start, end, exclude_flight_id)
    if not conflicts:
        return
    reg = aircraft.get("reg") or "Aircraft"
    conflict = conflicts[0]
    f_start, f_end = conflict["_start"], conflict["_end"]
    same_day = f_start.date() == f_end.date()
    if same_day:
        span = f"{f_start:%d %b %H:%MZ}–{f_end:%H:%MZ}"
    else:
        span = f"{f_start:%d %b %H:%MZ}–{f_end:%d %b %H:%MZ}"
    origin = conflict.get("origin_iata") or conflict.get("origin_icao") or "N/A"
    dest = conflict.get("dest_iata") or conflict.get("dest_icao") or "N/A"
    pilot = f", pilot {conflict['owner_name']}" if conflict.get("owner_name") else ""
    number = conflict.get("flight_number") or conflict.get("callsign") or f"#{conflict['id']}"
    raise AircraftLockedError(
        f"{reg} is locked by {number} ({origin}→{dest}, {span}{pilot}). "
        f"{reg} cannot be double-booked at the same time — pick another aircraft or time."
    )


def estimate_block_min(origin: dict, dest: dict) -> int:
    """Rough gate-to-gate block time from great-circle distance (a form default)."""
    try:
        km = _haversine_km(
            float(origin["lat"]), float(origin["lon"]),
            float(dest["lat"]), float(dest["lon"]),
        )
    except (KeyError, TypeError, ValueError):
        return 75
    minutes = km / CRUISE_KMH * 60.0 + TAXI_OVERHEAD_MIN
    return max(30, int(round(minutes / 5.0)) * 5)


def _normalize_flight_number(conn: sqlite3.Connection, raw) -> str:
    text = re.sub(r"\s+", "", str(raw or "")).upper()
    if not text:
        raise ValueError("Flight number is required (e.g. LX1022)")
    if text.isdigit():
        airline = row(
            conn, "SELECT iata FROM airline WHERE icao = ?", (config.DEFAULT_AIRLINE,)
        ) or {}
        text = f"{(airline.get('iata') or 'LX').upper()}{text}"
    if not FLIGHT_NUMBER_RE.match(text):
        raise ValueError("Flight number must be 2-8 letters/digits, e.g. LX1022")
    return text


def _callsign_for(conn: sqlite3.Connection, flight_number: str) -> str:
    airline = None
    match = re.match(r"^([A-Z0-9]{2})", flight_number)
    if match:
        airline = row(
            conn,
            "SELECT icao FROM airline WHERE UPPER(COALESCE(iata, '')) = ? "
            "OR UPPER(icao) = ? LIMIT 1",
            (match.group(1), flight_number[:3]),
        )
    if not airline:
        airline = row(
            conn, "SELECT icao FROM airline WHERE icao = ?", (config.DEFAULT_AIRLINE,)
        ) or {}
    digits = "".join(ch for ch in flight_number if ch.isdigit())
    return f"{airline.get('icao') or 'SWR'}{digits or flight_number}"


def aircraft_equipment_defaults(aircraft: dict) -> dict:
    """Auto-fill SimBrief aircraft equipment fields from the Dispatch airframe."""
    aircraft = aircraft or {}
    reg = str(aircraft.get("reg") or "").strip().upper()
    fin = reg.split("-")[-1] if "-" in reg else reg
    hexcode = "".join(ch for ch in str(aircraft.get("icao24") or "").upper() if ch in "0123456789ABCDEF")
    type_code = str(aircraft.get("type_icao") or "").strip().upper()
    # The SWISS / Edelweiss / Helvetic fleet is made up of modern transport-category
    # aircraft: RVSM, GNSS, ADS-B and PBN capable. Fill the standard ICAO builders so
    # SimBrief receives the same equipment the Dispatch airframe already knows.
    equipment = str(aircraft.get("equipment") or "").strip().upper() or "SDFGHRWY"
    transponder = str(aircraft.get("transponder") or "").strip().upper() or ("LB1" if hexcode else "LB")
    pbn = str(aircraft.get("pbn") or "").strip().upper() or "A1B1C1D1L1O1S1"
    out = {
        "fin": str(aircraft.get("fin") or "").strip().upper() or fin,
        "equipment": equipment,
        "transponder": transponder,
        "pbn": pbn,
        "pounds": "0",
    }
    if hexcode:
        out["hexcode"] = hexcode
    if type_code:
        out["type_icao"] = type_code
    return {k: v for k, v in out.items() if v}


def _airport(conn: sqlite3.Connection, raw) -> dict:
    icao = str(raw or "").strip().upper()
    if not icao:
        raise ValueError("Origin and destination ICAO codes are required")
    found = row(conn, "SELECT * FROM airport WHERE icao = ?", (icao,))
    if not found:
        raise ValueError(f"Unknown airport: {icao}")
    return found


def _aircraft(conn: sqlite3.Connection, raw) -> dict:
    reg = str(raw or "").strip().upper()
    if not reg:
        raise ValueError("Aircraft registration is required")
    found = row(conn, "SELECT * FROM aircraft WHERE UPPER(reg) = ?", (reg,))
    if not found:
        raise LookupError(f"Unknown registration: {reg}")
    return found


def _resolve_filing(
    conn: sqlite3.Connection, data: dict, base: dict | None = None
) -> dict:
    """Merge filing input over an existing flight (base) and validate it.

    ``date`` is the origin-local calendar date and ``etd_local`` is the
    origin-local filed off-blocks time.
    """
    if data.get("aircraft"):
        aircraft = _aircraft(conn, data["aircraft"])
    elif base is not None:
        aircraft = row(conn, "SELECT * FROM aircraft WHERE id = ?", (base["aircraft_id"],))
    else:
        raise ValueError("Aircraft registration is required")

    raw_number = data.get("flight_number")
    if raw_number is None or str(raw_number).strip() == "":
        raw_number = base["flight_number"] if base is not None else ""
    flight_number = _normalize_flight_number(conn, raw_number)
    callsign = ""

    raw_origin = data.get("origin")
    if raw_origin in (None, ""):
        raw_origin = base["origin_icao"] if base is not None else ""
    raw_dest = data.get("dest")
    if raw_dest in (None, ""):
        raw_dest = base["dest_icao"] if base is not None else ""
    origin = _airport(conn, raw_origin)
    dest = _airport(conn, raw_dest)
    if origin["id"] == dest["id"]:
        raise ValueError("Origin and destination must be different airports")

    tz = origin["tz"] or "UTC"
    zulu_mode = bool(data.get("etd_is_zulu"))
    existing_local = (
        parse_iso(base["filed_etd_utc"]).astimezone(ZoneInfo(tz))
        if base is not None
        else None
    )
    existing_utc = (
        parse_iso(base["filed_etd_utc"]).astimezone(timezone.utc)
        if base is not None
        else None
    )

    raw_date = data.get("date")
    raw_etd = data.get("etd_local")
    if raw_date in (None, ""):
        if zulu_mode:
            if existing_utc is None:
                raise ValueError("Date is required (YYYY-MM-DD, Zulu/UTC)")
            day = existing_utc.date()
        else:
            if existing_local is None:
                raise ValueError("Date is required (YYYY-MM-DD, origin local)")
            day = existing_local.date()
    else:
        try:
            day = date.fromisoformat(str(raw_date))
        except ValueError as exc:
            raise ValueError("Date must be YYYY-MM-DD") from exc

    if raw_etd in (None, ""):
        if zulu_mode:
            if existing_utc is None:
                raise ValueError("Filed ETD is required (HH:MM, Zulu/UTC)")
            etd_local = existing_utc.strftime("%H:%M")
        else:
            if existing_local is None:
                raise ValueError("Filed ETD is required (HH:MM, origin local)")
            etd_local = existing_local.strftime("%H:%M")
    else:
        etd_local = str(raw_etd).strip()
        match = re.match(r"^(\d{1,2}):(\d{2})$", etd_local)
        if not match:
            raise ValueError("Filed ETD must be HH:MM (Zulu/UTC)" if zulu_mode else "Filed ETD must be HH:MM (origin local time)")
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour > 23 or minute > 59:
            raise ValueError("Filed ETD must be a valid HH:MM time")
        etd_local = f"{hour:02d}:{minute:02d}"

    if zulu_mode:
        hh, mm = (int(x) for x in etd_local.split(":"))
        filed_etd_utc = iso(datetime(day.year, day.month, day.day, hh, mm, tzinfo=timezone.utc))
    else:
        filed_etd_utc = iso(local_to_utc(day, etd_local, tz))

    raw_block = data.get("block_min")
    if raw_block in (None, ""):
        block = int(base["block_min"]) if base is not None else estimate_block_min(origin, dest)
    else:
        try:
            block = int(raw_block)
        except (TypeError, ValueError) as exc:
            raise ValueError("Block time must be a whole number of minutes") from exc
        if block < MIN_BLOCK_MIN or block > MAX_BLOCK_MIN:
            raise ValueError(
                f"Block time must be between {MIN_BLOCK_MIN} and {MAX_BLOCK_MIN} minutes"
            )

    if "notes" in data and data["notes"] is not None:
        notes = str(data["notes"]).strip() or None
    else:
        notes = base.get("notes") if base is not None else None

    def optional_text(key: str, max_len: int, label: str, upper: bool = False):
        if key in data:
            raw = data[key]
            text = str(raw).strip() if raw is not None else ""
            if not text:
                return None
            if upper:
                text = text.upper()
            if len(text) > max_len:
                raise ValueError(f"{label} must be at most {max_len} characters")
            return text
        return base.get(key) if base is not None else None

    route = optional_text("route", 600, "Route", upper=True)
    if route:
        route = re.sub(r"\s+", " ", route)

    alternate = optional_text("alternate", 8, "Alternate", upper=True)
    if alternate:
        if not re.fullmatch(r"[A-Z0-9]{3,5}", alternate):
            raise ValueError("Alternate must be an ICAO airport code (e.g. LSGG)")
        if not row(conn, "SELECT icao FROM airport WHERE icao = ?", (alternate,)):
            raise ValueError(f"Unknown alternate airport: {alternate}")

    if "flight_level" in data:
        raw_fl = data.get("flight_level")
        flight_level = normalize_fl(raw_fl) if raw_fl not in (None, "") else None
    else:
        flight_level = base.get("flight_level") if base is not None else None

    cost_index = optional_text("cost_index", 8, "Cost index", upper=True)

    if "pax" in data:
        raw_pax = data.get("pax")
        if raw_pax in (None, ""):
            pax = None
        else:
            try:
                pax = int(raw_pax)
            except (TypeError, ValueError) as exc:
                raise ValueError("Passengers must be a whole number") from exc
            if pax < 0 or pax > 999:
                raise ValueError("Passengers must be between 0 and 999")
    else:
        pax = base.get("pax") if base is not None else None

    if "simbrief_params" in data:
        simbrief_params = _clean_simbrief_params(data.get("simbrief_params"))
    elif base is not None:
        try:
            simbrief_params = _clean_simbrief_params(
                json.loads(base.get("simbrief_params_json") or "{}")
            )
        except (TypeError, ValueError):
            simbrief_params = {}
    else:
        simbrief_params = {}
    if base is not None:
        # The edit form only carries the SimBrief form fields: keep the Dispatch-only
        # keys (OFP wind/TOD plan, turnaround override) unless the patch changes them.
        base_params = opsmeta.parse_params(base.get("simbrief_params_json"))
        for special in opsmeta.SPECIAL_KEYS:
            if special not in simbrief_params and special in base_params:
                simbrief_params[special] = base_params[special]
        # Moving/retiming an early-turnaround override flight clears the old override
        # unless the pilot confirms the new slot too.
        try:
            schedule_changed = (
                base.get("filed_etd_utc") != filed_etd_utc
                or int(base.get("block_min") or 0) != int(block)
                or int(base.get("origin_id") or 0) != int(origin["id"])
                or int(base.get("dest_id") or 0) != int(dest["id"])
                or int(base.get("aircraft_id") or 0) != int(aircraft["id"])
            )
        except (TypeError, ValueError, KeyError):
            schedule_changed = False
        if schedule_changed and "early_turnaround" not in data:
            simbrief_params = opsmeta.params_with_early_turn(simbrief_params, False)
    if "early_turnaround" in data and data.get("early_turnaround") is not None:
        simbrief_params = opsmeta.params_with_early_turn(
            simbrief_params, bool(data.get("early_turnaround"))
        )

    # Callsign: use the one entered on the plan, or keep the existing one, or derive it.
    raw_cs = data.get("callsign")
    if raw_cs in (None, "") and isinstance(data.get("simbrief_params"), dict):
        raw_cs = data["simbrief_params"].get("callsign")
    if raw_cs not in (None, ""):
        cs = re.sub(r"\s+", "", str(raw_cs)).upper()
        if not re.fullmatch(r"[A-Z0-9]{3,8}", cs):
            raise ValueError("Callsign must be 3-8 letters/digits, e.g. SWR1022")
        callsign = cs
    elif base is not None and base.get("callsign"):
        callsign = str(base["callsign"]).upper()
    elif simbrief_params.get("callsign"):
        cs = re.sub(r"\s+", "", str(simbrief_params["callsign"])).upper()
        callsign = cs if re.fullmatch(r"[A-Z0-9]{3,8}", cs) else _callsign_for(conn, flight_number)
    else:
        callsign = _callsign_for(conn, flight_number)
    if callsign:
        simbrief_params["callsign"] = callsign

    # Flight planner defaults: kilograms everywhere and aircraft equipment filled from
    # the selected airframe (fin, Mode-S, ICAO equipment, transponder, PBN).
    simbrief_params.setdefault("pounds", "0")
    if str(simbrief_params.get("pounds") or "").strip() == "":
        simbrief_params["pounds"] = "0"
    for key, value in aircraft_equipment_defaults(aircraft).items():
        if key == "type_icao":
            continue
        if not str(simbrief_params.get(key) or "").strip():
            simbrief_params[key] = value

    return {
        "aircraft": aircraft,
        "flight_number": flight_number,
        "callsign": callsign,
        "origin": origin,
        "dest": dest,
        "origin_id": origin["id"],
        "dest_id": dest["id"],
        "filed_etd_utc": filed_etd_utc,
        "block_min": block,
        "notes": notes,
        "route": route,
        "alternate": alternate,
        "flight_level": flight_level,
        "cost_index": cost_index,
        "pax": pax,
        "simbrief_params": simbrief_params,
    }


TIMING_ON_TIME_MAX_MIN = 14
TIMING_DELAYED_MAX_MIN = 44


def _timing(
    record: dict,
    conn: sqlite3.Connection | None = None,
    now: datetime | None = None,
) -> dict:
    """Green ON TIME (0-14 min), orange DELAYED (15-44), red LATE (45+).

    Delay is measured against the scheduled arrival (ETA) from the actual in-block,
    projected landing + taxi-in, live tracked position + ground speed while airborne,
    or - with only departure data - the departure delay. Arriving or departing early
    is simply ON TIME (there is no EARLY state). Projected actuals (live ETA, landing
    without in-block, take-off without landing/in-block) are converted to a projected
    in-block delay the same way the chain computes the next turnaround, so the timing
    colour and the revised next ETD always agree.
    """
    filed = parse_iso(record["filed_etd_utc"])
    delay = max(0, minutes_between(filed, parse_iso(record["etd_utc"])))
    basis = "turnaround"
    block = int(record.get("block_min") or 0)
    eta_raw = record.get("eta_utc")
    scheduled_arrival = parse_iso(eta_raw) if eta_raw else filed + timedelta(minutes=block)
    arrival_diff = None
    arrival_basis = None
    departure_diff = None
    departure_basis = None
    if record.get("actual_in_utc"):
        arrival_diff = minutes_between(scheduled_arrival, parse_iso(record["actual_in_utc"]))
        arrival_basis = "actual_in"
    elif record.get("actual_on_utc"):
        projected = parse_iso(record["actual_on_utc"])
        if conn is not None:
            projected += timedelta(
                minutes=chain._airport_minutes(
                    conn, record.get("dest_id"), "max_taxi_in", 10
                )
            )
        arrival_diff = minutes_between(scheduled_arrival, projected)
        arrival_basis = "actual_on"
    else:
        live_projection = (
            chain.live_in_block_projection(conn, record, now or now_utc())
            if conn is not None
            else None
        )
        if live_projection is not None:
            arrival_diff = minutes_between(scheduled_arrival, live_projection[0])
            arrival_basis = "projected_live"
        elif record.get("actual_off_utc"):
            scheduled_takeoff = filed
            if conn is not None:
                scheduled_takeoff += timedelta(
                    minutes=chain._airport_minutes(
                        conn, record.get("origin_id"), "max_taxi_out", 20
                    )
                )
            departure_diff = minutes_between(scheduled_takeoff, parse_iso(record["actual_off_utc"]))
            departure_basis = "actual_off"
        elif record.get("actual_out_utc"):
            departure_diff = minutes_between(filed, parse_iso(record["actual_out_utc"]))
            departure_basis = "actual_out"
    if arrival_diff is not None and arrival_basis:
        # The scheduled arrival already includes any coordinated turnaround shift, so once
        # actual or live-projected arrival data exists it is authoritative: a late departure
        # can make up time in the air and arrive on schedule (and never double-count the
        # turnaround delay as a floor on top of the arrival estimate).
        delay, basis = max(0, arrival_diff), arrival_basis
    elif departure_diff is not None and departure_diff > delay:
        delay, basis = departure_diff, departure_basis
    elif basis == "turnaround" and delay > 0 and conn is not None and record.get("aircraft_id"):
        # A coordinated turnaround delay only becomes real once the previous flight is
        # actually in flight / has live or actual data. Before that the next flight stays
        # ON TIME / scheduled, because no live ETA exists yet.
        try:
            legs = chain.chain_flights(conn, record["aircraft_id"])
            idx = next((i for i, item in enumerate(legs) if item["id"] == record.get("id")), None)
            prev = legs[idx - 1] if idx is not None and idx > 0 else None
            if prev is not None and chain.in_block(conn, prev, now or now_utc())[1] == "planned":
                delay = 0
        except Exception:  # noqa: BLE001 - timing calculation must never fail
            pass
    track_status = (record.get("track_status") or "").strip().lower()
    # Scheduled departure time has passed and the flight has not been detected live yet:
    # the delay grows with the waiting time (DELAYED from 15 min, LATE from 45 min).
    has_operational_data = bool(
        arrival_diff is not None or departure_diff is not None
        or record.get("actual_in_utc") or record.get("actual_on_utc")
        or record.get("actual_off_utc") or record.get("actual_out_utc")
        or track_status in ("boarding", "taxi", "airborne", "landed", "in_block")
    )
    if not has_operational_data and track_status not in ("cancelled", "diverted"):
        clock = now or now_utc()
        try:
            etd = parse_iso(record["etd_utc"])
            if clock <= scheduled_arrival + STALE_LIVE_GRACE and clock > etd:
                overdue = minutes_between(etd, clock)
                if overdue > delay:
                    delay, basis = overdue, "overdue"
        except (TypeError, ValueError, KeyError):
            pass
    delay = max(0, int(delay))
    early_min = 0
    if opsmeta.is_cancelled(record.get("simbrief_params_json")) or track_status == "cancelled":
        return {
            "code": "cancelled", "label": "CANCELLED", "delay_min": 0,
            "early_min": 0, "basis": "cancelled",
        }
    if track_status == "diverted":
        code, label = "late", "LATE"
    elif delay > TIMING_DELAYED_MAX_MIN:
        code, label = "late", "LATE"
    elif delay > TIMING_ON_TIME_MAX_MIN:
        code, label = "delayed", "DELAYED"
    else:
        code, label = "on_time", "ON TIME"
    return {
        "code": code, "label": label, "delay_min": delay,
        "early_min": early_min, "basis": basis,
    }


DEBOARDING_GRACE_MIN = 30
# A flight whose tracker stopped reporting can otherwise stay LIVE forever (e.g. an
# actual off-block/landing time with no in-block recorded). After this long past its
# scheduled arrival it is treated as completed so it never locks the aircraft again.
STALE_LIVE_GRACE = timedelta(hours=6)


def _sustained_vertical_trend(conn: sqlite3.Connection, flight_id, now: datetime | None = None) -> str:
    """Sustained altitude direction over the last ~45 s: climb / descent / level / ''.

    Instantaneous V/S is noisy around level-off, so the phase label and follow
    notification only switch to CLIMBING/DESCENDING after a sustained altitude
    trend (>= about 250 fpm average over at least 20 seconds).
    """
    if not flight_id or conn is None:
        return ""
    now = now or now_utc()
    try:
        rows_raw = rows(
            conn,
            """SELECT observed_at, alt_ft FROM track_snapshot
               WHERE flight_id = ? AND alt_ft IS NOT NULL
               ORDER BY observed_at DESC, id DESC LIMIT 240""",
            (flight_id,),
        )
    except Exception:  # noqa: BLE001
        return ""
    cutoff = now - timedelta(seconds=45)
    samples: list[tuple[datetime, float]] = []
    for item in rows_raw:
        try:
            dt = parse_iso(item.get("observed_at"))
            alt = float(item.get("alt_ft"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(alt):
            continue
        if dt < cutoff or dt > now + timedelta(seconds=10):
            continue
        samples.append((dt, alt))
    if len(samples) < 2:
        return ""
    samples.sort(key=lambda x: x[0])
    t0, a0 = samples[0]
    t1, a1 = samples[-1]
    span_s = (t1 - t0).total_seconds()
    if span_s < 20.0:
        return ""
    avg_fpm = (a1 - a0) / (span_s / 60.0)
    if avg_fpm >= 250.0:
        return "climb"
    if avg_fpm <= -250.0:
        return "descent"
    return "level"


def _auto_complete_due(now: datetime, record: dict) -> bool:
    """True when a landed flight has been waiting for deboarding past the grace window.

    Dispatch no longer silently marks these completed: the desktop asks the pilot
    "Flight completed?" with a popup. Until confirmed the flight stays live.
    """
    if not record.get("deboarding_required") or record.get("deboarding_done_utc"):
        return False
    ref_raw = record.get("actual_in_utc") or record.get("actual_on_utc")
    if not ref_raw:
        return False
    try:
        return now >= parse_iso(ref_raw) + timedelta(minutes=DEBOARDING_GRACE_MIN)
    except (TypeError, ValueError):
        return False


def _flight_status(now: datetime, record: dict) -> str:
    """Upcoming / live / completed from coordinated times, tracker actuals and deboarding."""
    etd = parse_iso(record["etd_utc"])
    eta = parse_iso(record["eta_utc"])
    awaiting_deboarding = bool(record.get("deboarding_required")) and not record.get("deboarding_done_utc")
    if record.get("actual_in_utc"):
        in_time = parse_iso(record["actual_in_utc"])
        # GSX deboarding keeps the flight live; when it exceeds the grace window the
        # desktop shows a confirm popup (auto_complete_due) instead of auto-completing.
        if awaiting_deboarding:
            return "live"
        return "completed" if now >= in_time else "live"
    if record.get("actual_on_utc") and now >= parse_iso(record["actual_on_utc"]) + timedelta(
        minutes=DEBOARDING_GRACE_MIN
    ):
        if awaiting_deboarding:
            return "live"
        return "completed"
    # Movement from the tracker (off-blocks / take-off / taxi / airborne) makes the flight
    # live immediately, even when it moves before its scheduled ETD. A flight left behind
    # by a dead tracker long after its scheduled arrival is stale -> completed.
    if now > eta + STALE_LIVE_GRACE:
        return "completed"
    track_status = str(record.get("track_status") or "").strip().lower()
    track_source = str(record.get("track_source") or "").strip().lower()
    if record.get("actual_out_utc") or record.get("actual_off_utc") or record.get("actual_on_utc"):
        return "live"
    if track_status in ("boarding", "taxi", "airborne", "landed"):
        return "live"
    # The tracker sees this exact flight loaded in the sim on stand (predeparture state):
    # once the aircraft is detected in-game the flight is LIVE immediately, before pushback.
    if track_status == "scheduled" and track_source in ("elevatex", "volanta"):
        return "live"
    # Even before the first actual timestamp arrives, an airborne position or a takeoff
    # roll above 50 kt means the flight is already active.
    try:
        pos = json.loads(record.get("position_json") or "{}")
    except (TypeError, ValueError):
        pos = {}
    if isinstance(pos, dict):
        og = pos.get("on_ground")
        if og in (False, 0, "0", "false", "False"):
            return "live"
        try:
            gs = float(pos.get("gs_kt") or 0)
        except (TypeError, ValueError):
            gs = 0.0
        if og in (True, 1, "1", "true", "True") and gs > 50:
            return "live"
    # A flight is only LIVE when the tracker / GSX / actuals detect it operating.
    # Without live tracking it stays scheduled (upcoming) even after its filed ETD/ETA.
    if awaiting_deboarding:
        return "live"
    return "upcoming"


def _validate_aircraft_route(
    conn: sqlite3.Connection,
    fields: dict,
    exclude_flight_id: int | None = None,
    base: dict | None = None,
) -> None:
    """A flight departs from where its aircraft is.

    The chain of an aircraft is its active (non-cancelled) flights in filed order: the first
    flight departs from the home base (LSZH), every following flight departs from the previous
    flight's destination. This blocks filing a flight from anywhere else than the aircraft's
    current location and keeps the rotation contiguous.
    """
    aircraft_id = fields["aircraft"]["id"]
    reg = fields["aircraft"]["reg"]
    items = [f for f in chain.chain_flights(conn, aircraft_id) if f["id"] != exclude_flight_id]
    home_bases = chain.home_bases_for(conn) or (chain.home_base_for(conn),)
    home_rows = [row(conn, "SELECT id, icao, iata FROM airport WHERE icao = ?", (icao,)) for icao in home_bases]
    home_rows = [h for h in home_rows if h]
    if not home_rows:
        return
    home_ids = {h["id"] for h in home_rows}
    home_label = " / ".join(
        f"{h['icao']} ({h['iata']})" if h.get("iata") else h["icao"] for h in home_rows
    )
    entry = {
        "id": (base or {}).get("id") or 10**9,
        "flight_number": fields.get("flight_number"),
        "filed_etd_utc": fields["filed_etd_utc"],
        "origin_id": fields["origin_id"],
        "dest_id": fields["dest_id"],
    }
    merged = sorted(items + [entry], key=lambda f: (f["filed_etd_utc"], f["id"]))
    names = {r["id"]: r for r in rows(conn, "SELECT id, icao, iata FROM airport")}
    prev = None
    for index, f in enumerate(merged):
        if index == 0:
            ok = f["origin_id"] in home_ids
            where_row = names.get(f["origin_id"], {})
            where = where_row.get("icao") or "?"
            where_iata = where_row.get("iata")
            place = f"{where} ({where_iata})" if where_iata else where
        else:
            ok = f["origin_id"] == prev["dest_id"]
            where_row = names.get(prev["dest_id"], {})
            where = where_row.get("icao") or "the previous destination"
            where_iata = where_row.get("iata")
            place = f"{where} ({where_iata})" if where_iata else where
        if not ok:
            label = f.get("flight_number") or "This flight"
            if index == 0:
                raise ValueError(
                    f"{reg} has not flown yet — its first flight must depart from a home base "
                    f"({home_label}). {label} currently departs from {place}."
                )
            raise ValueError(
                f"{reg} is at {place} after {prev.get('flight_number') or 'its previous flight'} "
                f"— {label} must depart from {place}."
            )
        prev = f


def blocked_rotation_ids(
    conn: sqlite3.Connection, aircraft_id: Any, now: datetime
) -> set:
    """Ids of the aircraft's later rotations that cannot be the active leg yet.

    One aircraft has one active leg: the next rotation cannot be LIVE (or start) before the
    previous flight of that aircraft is completed or cancelled — the aircraft and pilot are
    not at the next flight's departure airport yet. Walks the active chain (cancelled flights
    are already excluded) in filed order: after the first flight that is still open
    (live / upcoming), every later flight is blocked. One query for the whole aircraft.
    """
    blocked: set = set()
    if not aircraft_id:
        return blocked
    try:
        legs = chain.chain_flights(conn, aircraft_id)
    except Exception:  # noqa: BLE001 - rotation guard is best effort
        return blocked
    seen_open = False
    for leg in legs:
        if seen_open:
            blocked.add(leg.get("id"))
        elif _flight_status(now, leg) in ("live", "upcoming"):
            seen_open = True
    return blocked


def _previous_open_flight(conn: sqlite3.Connection, record: dict) -> dict | None:
    """The immediately preceding active (non-cancelled) flight of the same aircraft."""
    aircraft_id = record.get("aircraft_id")
    own_id = record.get("id")
    if not aircraft_id or own_id is None:
        return None
    try:
        legs = chain.chain_flights(conn, aircraft_id)
    except Exception:  # noqa: BLE001
        return None
    prev = None
    for leg in legs:
        if leg.get("id") == own_id:
            return prev
        prev = leg
    return None


def _flight_has_landed(record: dict) -> bool:
    """True once the aircraft is down / at the gate (tracker actuals or status)."""
    track_status = str(record.get("track_status") or "").strip().lower()
    return bool(
        record.get("actual_on_utc")
        or record.get("actual_in_utc")
        or track_status in ("landed", "in_block")
    )


def previous_flight_landed_here(conn: sqlite3.Connection, record: dict, now: datetime) -> bool:
    """The previous flight of the same aircraft has landed at this flight's departure airport
    and is still open (GSX deboarding not finished yet).

    Then this flight's release may already be signed — the aircraft is at the arrival /
    departure airport of the next flight — even though the previous flight is still
    deboarding. The next flight itself only goes LIVE once that deboarding is complete.
    """
    prev = _previous_open_flight(conn, record)
    if not prev or prev.get("dest_id") != record.get("origin_id"):
        return False
    if not _flight_has_landed(prev):
        return False
    return _flight_status(now, prev) in ("live", "upcoming")


def _has_open_previous_flight(
    conn: sqlite3.Connection, record: dict, now: datetime
) -> bool:
    """True when the same aircraft has an earlier flight that is still open (so this later
    rotation is blocked). Uses the same rule as :func:`blocked_rotation_ids`."""
    own_id = record.get("id")
    if own_id is None:
        return False
    return own_id in blocked_rotation_ids(conn, record.get("aircraft_id"), now)


def _is_live_flight(record: dict, now: datetime) -> bool:
    """True while the tracker/GSX says this own flight is still active."""
    actual_in = record.get("actual_in_utc")
    if record.get("deboarding_required") and not record.get("deboarding_done_utc"):
        if actual_in and now >= parse_iso(actual_in) + timedelta(minutes=DEBOARDING_GRACE_MIN):
            return False
        eta_raw = record.get("eta_utc")
        if not (actual_in and now < parse_iso(actual_in) + timedelta(minutes=DEBOARDING_GRACE_MIN)):
            try:
                if eta_raw and now > parse_iso(eta_raw) + STALE_LIVE_GRACE:
                    return False
            except (TypeError, ValueError):
                pass
        return True
    if actual_in and now >= parse_iso(actual_in):
        return False
    eta_raw = record.get("eta_utc")
    if eta_raw:
        try:
            if now > parse_iso(eta_raw) + STALE_LIVE_GRACE:
                return False
        except (TypeError, ValueError):
            pass
    status = (record.get("track_status") or "").strip().lower()
    if status in LIVE_TRACK_STATUSES:
        return True
    if status == "scheduled" and str(record.get("track_source") or "").strip().lower() in ("elevatex", "volanta"):
        return True
    if status == "in_block":
        return not actual_in or now < parse_iso(actual_in)
    return any(record.get(column) for column in LIVE_ACTUAL_COLUMNS)


def live_floors(
    conn: sqlite3.Connection, now: datetime | None = None
) -> list[dict]:
    """Active registrations: each live flight's aircraft with its last scheduled flight + turnaround.

    While a registration has a live flight, a new flight plan cannot be filed on that
    registration (or any other active registration) before the last scheduled flight for
    that aircraft lands plus its turnaround time.
    """
    now = now or now_utc()
    active_by_aircraft: dict[int, dict] = {}
    # Same rotation guard as the flight status: an aircraft's only eligible live leg is its
    # earliest open flight (chain order). A later flight flagged live while an earlier one is
    # still open never counts as the active flight.
    open_aircraft: set[int] = set()
    for record in rows(
        conn,
        "SELECT id, aircraft_id, flight_number, callsign, filed_etd_utc, etd_utc, eta_utc, "
        "track_status, track_source, position_json, actual_out_utc, actual_off_utc, "
        "actual_on_utc, actual_in_utc, simbrief_params_json, deboarding_required, "
        "deboarding_done_utc FROM flight ORDER BY filed_etd_utc, id",
    ):
        if opsmeta.is_cancelled(record.get("simbrief_params_json")):
            continue
        aircraft_id = int(record["aircraft_id"])
        status = _flight_status(now, record)
        if status == "live" and aircraft_id not in open_aircraft:
            active_by_aircraft[aircraft_id] = record
        if status in ("live", "upcoming"):
            open_aircraft.add(aircraft_id)
    out: list[dict] = []
    for aircraft_id, live in active_by_aircraft.items():
        ac_row = row(conn, "SELECT * FROM aircraft WHERE id = ?", (aircraft_id,))
        if not ac_row:
            continue
        legs = chain.chain_flights(conn, aircraft_id)
        if not legs:
            continue
        last = legs[-1]
        try:
            eta = parse_iso(last["eta_utc"])
        except (TypeError, ValueError):
            eta = parse_iso(last["etd_utc"])
        override = chain.turn_override_min(last)
        turn = chain.turnaround_for(conn, ac_row, last["dest_id"])
        turn_min = override if override else int(turn["min_turn"])
        unlock = eta + timedelta(minutes=turn_min)
        dest_ap = row(conn, "SELECT icao, iata, tz FROM airport WHERE id = ?", (last["dest_id"],)) or {}
        dest_tz = dest_ap.get("tz") or "UTC"
        unlock_local = unlock.astimezone(ZoneInfo(dest_tz)).strftime("%H:%M")
        out.append({
            "aircraft_id": aircraft_id,
            "registration": ac_row["reg"],
            "flight_id": live["id"],
            "flight_number": live["flight_number"] or live["callsign"],
            "etd_utc": iso(parse_iso(live["etd_utc"])),
            "last_flight_id": last["id"],
            "last_flight_number": last["flight_number"] or last["callsign"],
            "last_etd_utc": last["etd_utc"],
            "last_eta_utc": iso(eta),
            "turnaround_min": turn_min,
            "turnaround_airport": dest_ap.get("iata") or dest_ap.get("icao") or turn.get("airport_icao") or "",
            "turnaround_airport_icao": dest_ap.get("icao") or turn.get("airport_icao") or "",
            "turnaround_tz": dest_tz,
            "unlock_utc": iso(unlock),
            "unlock_local": unlock_local,
        })
    return out


def live_floor(
    conn: sqlite3.Connection,
    now: datetime | None = None,
    aircraft_id: int | None = None,
) -> dict | None:
    """Active-registration lock for one aircraft (or the latest active registration)."""
    floors = live_floors(conn, now)
    if aircraft_id is not None:
        for floor in floors:
            if int(floor.get("aircraft_id") or 0) == int(aircraft_id):
                return floor
        return None
    return floors[-1] if floors else None


def _enforce_live_floor(
    conn: sqlite3.Connection,
    fields: dict,
    now: datetime,
    base: dict | None = None,
) -> None:
    aircraft_id = fields["aircraft"]["id"]
    floor = live_floor(conn, now, aircraft_id)
    if not floor:
        return
    # A live flight must never block its own amendment (its live floor is itself).
    if base is not None and int(floor.get("flight_id") or 0) == int(base.get("id") or 0):
        return
    filed = fields["filed_etd_utc"]
    # Allow non-time edits to an existing leg that was already filed before
    # the unlock time; only reject newly placing/moving a leg earlier.
    if base is not None and base["filed_etd_utc"] == filed:
        return
    if parse_iso(filed) < parse_iso(floor["unlock_utc"]):
        reg = floor.get("registration") or fields["aircraft"].get("reg") or "this aircraft"
        unlock_z = floor["unlock_utc"][11:16].replace(":", "") + "Z"
        eta_z = str(floor.get("last_eta_utc") or "")[11:16].replace(":", "") + "Z"
        raise ValueError(
            f"{reg} is active ({floor.get('flight_number')} live) - new flight plans cannot "
            f"be filed on {reg} or on any active registration until {unlock_z} "
            f"({floor.get('unlock_local')} {floor.get('turnaround_airport')} LT): last "
            f"scheduled flight {floor.get('last_flight_number')} lands {eta_z} + "
            f"{floor.get('turnaround_min')} min turnaround."
        )


def flight_payload(
    conn: sqlite3.Connection,
    flight_id: int,
    now: datetime | None = None,
    settings: dict | None = None,
) -> dict:
    now = now or now_utc()
    pf = _base_flight(conn, flight_id)
    settings = settings if settings is not None else _all_settings(conn)
    milestones = milestones_from_settings(settings)

    aircraft_ctx = {
        "id": pf["aircraft_id"],
        "min_turn": pf["ac_min_turn"],
        "airline_id": pf["ac_airline_id"],
        "category": pf.get("ac_category") or "medium",
    }
    prev_leg = chain.previous_flight(conn, pf)
    turn = chain.turn_for(conn, pf, aircraft_ctx, now)
    turn_pending_from = None
    if turn is None and prev_leg is not None:
        turn_pending_from = prev_leg.get("flight_number") or prev_leg.get("callsign") or None
    min_turn = chain.min_turn_for(conn, aircraft_ctx)
    category = chain.aircraft_category(aircraft_ctx)

    dest_airport = row(conn, "SELECT * FROM airport WHERE id = ?", (pf["dest_id"],)) or {}
    dest_turn = chain.turnaround_for(conn, aircraft_ctx, pf["dest_id"])
    # A per-flight ground-time override replaces the rule-based turnaround at the destination.
    turn_override = opsmeta.turn_override_from_params(
        opsmeta.parse_params(pf.get("simbrief_params_json"))
    )
    if turn_override:
        dest_turn = {
            **dest_turn,
            "min_turn": turn_override,
            "base_turn_min": turn_override,
            "outstation_extra_min": 0,
            "custom_turn_min": turn_override,
        }
    dest_runways = rows(
        conn,
        """SELECT le_ident, he_ident, length_ft, width_ft, surface, lighted, closed,
                  le_heading_deg, he_heading_deg
           FROM runway
           WHERE airport_id = ? AND closed = 0
           ORDER BY COALESCE(length_ft, 0) DESC, le_ident, he_ident""",
        (pf["dest_id"],),
    )
    next_leg_info = None
    next_row = _next_leg(conn, pf)
    auto_return_turn_min = None
    if next_row:
        next_dest = row(
            conn, "SELECT icao, iata FROM airport WHERE id = ?", (next_row["dest_id"],)
        ) or {}
        next_leg_info = {
            "flight_number": next_row.get("flight_number"),
            "dest_icao": next_dest.get("icao") or next_row.get("dest_icao"),
            "dest_iata": next_dest.get("iata"),
            "block_min": int(next_row.get("block_min") or 0),
            "etd_utc": next_row.get("etd_utc"),
            "filed_etd_utc": next_row.get("filed_etd_utc"),
        }
        # Return leg on the same aircraft: automatically use the scheduled gap as the
        # turnaround time (never below the aircraft/airport minimum). Manual overrides win.
        # Any leg from this arrival airport back to Zurich (LSZH) counts as a return too.
        if not turn_override:
            is_return = chain.is_return_leg(conn, pf, next_row)
            if is_return and pf.get("eta_utc") and next_row.get("filed_etd_utc"):
                gap = minutes_between(parse_iso(pf["eta_utc"]), parse_iso(next_row["filed_etd_utc"]))
                rule_min = int(dest_turn.get("min_turn") or 0)
                if gap > 0 and rule_min <= gap <= chain.AUTO_RETURN_MAX_GAP_MIN:
                    auto_return_turn_min = gap
                    dest_turn = {
                        **dest_turn,
                        "min_turn": gap,
                        "auto_return_turn": True,
                        "auto_return_turn_min": gap,
                        "auto_return_next_flight": next_row.get("flight_number"),
                    }
    try:
        _notam_plan = opsmeta.plan_from_params(json.loads(pf.get("simbrief_params_json") or "{}"))
    except (TypeError, ValueError):
        _notam_plan = None
    arrival_briefing = _arrival_briefing(
        dest_airport, dest_runways, dest_turn,
        next_leg=next_leg_info, fallback_eta_utc=pf.get("eta_utc"),
    )
    arrival_briefing["notams"] = _airport_notams(_notam_plan, dest_airport.get("icao") or pf.get("dest_icao"))
    # Departure airport briefing for the Flight details "Departure" tab (public info).
    origin_airport = row(conn, "SELECT * FROM airport WHERE id = ?", (pf["origin_id"],)) or {}
    origin_runways = rows(
        conn,
        """SELECT le_ident, he_ident, length_ft, width_ft, surface, lighted, closed,
                  le_heading_deg, he_heading_deg
           FROM runway
           WHERE airport_id = ? AND closed = 0
           ORDER BY COALESCE(length_ft, 0) DESC, le_ident, he_ident""",
        (pf["origin_id"],),
    )
    origin_type = str(origin_airport.get("airport_type") or "").strip().lower()
    departure_briefing = {
        "airport": {
            "icao": origin_airport.get("icao") or pf.get("origin_icao"),
            "iata": origin_airport.get("iata") or pf.get("origin_iata"),
            "name": origin_airport.get("name") or pf.get("origin_name"),
            "city": origin_airport.get("city") or pf.get("origin_city"),
            "country": origin_airport.get("country"),
            "tz": origin_airport.get("tz") or pf.get("origin_tz") or "UTC",
            "elevation_ft": origin_airport.get("elevation_ft"),
            "airport_type": origin_type or None,
            "type_label": _AIRPORT_TYPE_LABELS.get(
                origin_type, origin_type.replace("_", " ").title() if origin_type else "Airport"
            ),
            "scheduled_service": bool(origin_airport.get("scheduled_service")),
            "is_home_base": str(origin_airport.get("icao") or "").upper() in chain.home_bases_for(conn, aircraft_ctx),
        },
        "runways": origin_runways,
        "metar_station": origin_airport.get("icao") or pf.get("origin_icao"),
        "notams": _airport_notams(_notam_plan, origin_airport.get("icao") or pf.get("origin_icao")),
    }
    origin_turn = chain.turnaround_for(conn, aircraft_ctx, pf["origin_id"])
    origin_next_leg = {
        "flight_number": pf["flight_number"],
        "dest_icao": pf["dest_icao"],
        "dest_iata": pf["dest_iata"],
        "block_min": int(pf["block_min"] or 0),
        "etd_utc": pf["etd_utc"],
    }
    departure_briefing["turnaround_plan"] = _turnaround_plan(
        origin_airport, origin_turn, next_leg=origin_next_leg, fallback_eta_utc=pf["etd_utc"]
    )

    position = json.loads(pf["position_json"]) if pf.get("position_json") else None
    origin_tz = pf["origin_tz"] or "UTC"
    dest_tz = pf["dest_tz"] or "UTC"
    distance_nm = flight_distance_nm(
        {"lat": pf.get("origin_lat"), "lon": pf.get("origin_lon")},
        {"lat": pf.get("dest_lat"), "lon": pf.get("dest_lon")},
    )
    fuel_burn_kg = estimate_fuel_burn_kg(pf["block_min"], pf["ac_type"], category)
    fuel_flow = fuel_flow_kg_h(pf["ac_type"], category)
    # PAX/cargo/fuel stay AUTO on SimBrief unless the Dispatch flight specifies them.
    prefill_pax = int(pf["pax"]) if pf.get("pax") is not None else None
    prefill_cost_index = pf.get("cost_index") or pf["al_cost_index"] or "25"

    try:
        simbrief_params = _clean_simbrief_params(
            json.loads(pf.get("simbrief_params_json") or "{}")
        )
    except (TypeError, ValueError):
        simbrief_params = {}
    ofp_plan = opsmeta.plan_from_params(simbrief_params)
    turn_min = opsmeta.turn_override_from_params(simbrief_params)
    cancelled = opsmeta.is_cancelled(simbrief_params)

    def _param_int(key: str, default: int) -> int:
        try:
            return max(0, int(str(simbrief_params.get(key, "")).strip()))
        except (TypeError, ValueError):
            return default

    simbrief_user = runtime_settings.simbrief_user(conn)
    prefill_extras = dict(simbrief_params)
    # Identity is fixed by Dispatch: dispatcher is always SWISS Intl., the pilot ID is the
    # SimBrief Pilot ID on the pilot's ID card, and the captain name is the signed-in user name.
    try:
        from . import cloud as cloud_service

        cloud_user = cloud_service.current_user(conn) or {}
    except Exception:  # noqa: BLE001 - local mode / cloud unavailable
        cloud_user = {}
    pilot_name = str(
        cloud_user.get("display_name") or runtime_settings.pilot_name(conn) or ""
    ).strip()
    prefill_extras["dxname"] = "SWISS Intl."
    if simbrief_user:
        prefill_extras["pid"] = simbrief_user
    if pilot_name:
        prefill_extras["cpt"] = pilot_name
    # Missing aircraft details fill themselves from the selected Dispatch airframe.
    if not prefill_extras.get("callsign") and pf.get("callsign"):
        prefill_extras["callsign"] = pf["callsign"]
    ac_defaults = aircraft_equipment_defaults({
        "reg": pf.get("ac_reg"),
        "icao24": pf.get("ac_icao24"),
        "type_icao": pf.get("ac_type"),
        "fin": prefill_extras.get("fin"),
        "equipment": prefill_extras.get("equipment"),
        "transponder": prefill_extras.get("transponder"),
        "pbn": prefill_extras.get("pbn"),
    })
    for key in ("fin", "hexcode", "equipment", "transponder", "pbn"):
        if not str(prefill_extras.get(key) or "").strip() and ac_defaults.get(key):
            prefill_extras[key] = ac_defaults[key]
    if not str(prefill_extras.get("pounds") or "").strip():
        prefill_extras["pounds"] = "0"

    simbrief_url = None
    try:
        simbrief_url = build_prefill_url(
            planned_id=pf["id"],
            flight_number=pf["flight_number"] or "",
            airline_icao=pf["al_icao"] or "",
            type_icao=pf["ac_type"] or "",
            reg=pf["ac_reg"] or "",
            orig=pf["origin_icao"] or "",
            dest=pf["dest_icao"] or "",
            etd_utc=pf.get("filed_etd_utc") or pf["etd_utc"],
            origin_tz=origin_tz,
            block_min=int(pf.get("block_min") or 0),
            pax=prefill_pax,
            cost_index=prefill_cost_index,
            taxi_out=_param_int("taxiout", int(pf["origin_taxi_out"] or 20)),
            taxi_in=_param_int("taxiin", int(pf["dest_taxi_in"] or 10)),
            route=pf.get("route"),
            flight_level=pf.get("flight_level"),
            alternate=pf.get("alternate_icao"),
            manualrmk=pf.get("notes"),
            extra_params=prefill_extras,
        )
    except Exception:
        simbrief_url = None

    static_id = static_id_for(pf["id"])
    events = rows(
        conn,
        "SELECT kind, detail, at_utc FROM flight_event WHERE flight_id = ? "
        "ORDER BY id DESC LIMIT 5",
        (flight_id,),
    )
    vertical_trend = ""
    if pf.get("track_status") in ("airborne", "landed", "taxi") or pf.get("actual_off_utc"):
        vertical_trend = _sustained_vertical_trend(conn, pf["id"], now)
    flight_status = "cancelled" if cancelled else _flight_status(now, pf)
    if flight_status == "live" and _has_open_previous_flight(conn, pf, now):
        # Same aircraft, earlier flight still open: the next rotation cannot be LIVE yet (the
        # aircraft is not at this flight's departure airport). It becomes live only once the
        # previous flight is completed or cancelled and this is the aircraft's current leg.
        flight_status = "upcoming"
    auto_complete_due = (not cancelled) and _auto_complete_due(now, pf)
    landing_metrics = {}
    if flight_status == "completed" or pf.get("actual_on_utc") or pf.get("actual_in_utc"):
        try:
            from . import recap as recap_service

            landing_metrics = recap_service.tracker_landing_metrics(conn, pf["id"])
            if landing_metrics.get("fpm") is None:
                # Flights flown before ElevateX Landing events were stored: use the
                # same touchdown slope estimate recap_stats shows so desktop and
                # phone payloads agree instead of the phone alone showing an FPM.
                pts = recap_service.track_points(conn, pf["id"])
                on_ms = recap_service._parse_ms(
                    pf.get("actual_on_utc") or pf.get("actual_in_utc")
                )
                fpm = recap_service._landing_fpm(pts, on_ms)
                if fpm is not None:
                    landing_metrics = {**landing_metrics, "fpm": fpm}
        except Exception:  # noqa: BLE001
            landing_metrics = {}

    return {
        "id": pf["id"],
        "flight_number": pf["flight_number"],
        "callsign": pf["callsign"],
        "status": flight_status,
        "cancelled": cancelled,
        "auto_complete_due": auto_complete_due,
        "landing_fpm": landing_metrics.get("fpm"),
        "landing_g": landing_metrics.get("g"),
        "landing_speed_kt": landing_metrics.get("speed_kt"),
        "timing": _timing(pf, conn, now),
        "filed_etd_utc": pf["filed_etd_utc"],
        "etd_utc": pf["etd_utc"],
        "eta_utc": pf["eta_utc"],
        "filed_etd_local": parse_iso(pf["filed_etd_utc"]).astimezone(ZoneInfo(origin_tz)).strftime("%H:%M"),
        "etd_local": parse_iso(pf["etd_utc"]).astimezone(ZoneInfo(origin_tz)).strftime("%H:%M"),
        "eta_local": parse_iso(pf["eta_utc"]).astimezone(ZoneInfo(dest_tz)).strftime("%H:%M"),
        "block_min": pf["block_min"],
        # Air time = block time without the planned taxi-out / taxi-in (SimBrief enroute time);
        # falls back to the full block time when no taxi figures are stored.
        "air_time_min": max(
            10,
            int(pf["block_min"])
            - (_param_int("taxiout", 0) + _param_int("taxiin", 0) if simbrief_params else 0),
        ) if simbrief_params.get("taxiout") or simbrief_params.get("taxiin") else int(pf["block_min"]),
        "distance_nm": distance_nm,
        "fuel_burn_kg": fuel_burn_kg,
        "fuel_flow_kg_h": fuel_flow,
        "coordinated": pf["etd_utc"] != pf["filed_etd_utc"],
        "recalc_note": pf["recalc_note"],
        "released_at_utc": pf.get("released_at_utc"),
        "released_by": pf.get("released_by"),
        "released": bool(pf.get("released_at_utc") and pf.get("released_by")),
        "full_stop": opsmeta.is_full_stop(simbrief_params),
        "early_turnaround": opsmeta.is_early_turn_override(simbrief_params),
        "turnaround_planned": opsmeta.is_turnaround_planned(simbrief_params),
        "delay_reason": opsmeta.delay_reason_from_params(simbrief_params),
        "planned_delay_min": opsmeta.planned_delay_min_from_params(simbrief_params),
        "deboarding_required": bool(pf.get("deboarding_required")),
        "deboarding_done_utc": pf.get("deboarding_done_utc"),
        "release_signature": (
            pf.get("release_signature")
            if (pf.get("released_at_utc") and pf.get("released_by"))
            else None
        ),
        "notes": pf["notes"],
        "route": pf["route"],
        "alternate": pf["alternate_icao"],
        "flight_level": pf["flight_level"],
        "cost_index": pf["cost_index"],
        "pax": pf["pax"],
        # Ferry = empty positioning flight: destination is not on the SWISS Group network.
        "ferry": not network.is_served(pf["dest_icao"], pf.get("al_icao")),
        "simbrief_params": simbrief_params,
        # Compact SimBrief navlog (winds, TOD, times) for the live ETA/TOD forecast, and the
        # per-flight minimum turnaround override (minutes) after this flight.
        "ofp_plan": ofp_plan,
        "turn_min": turn_min,
        "created_at": pf["created_at"],
        "updated_at": pf["updated_at"],
        "airline": {"icao": pf["al_icao"], "iata": pf["al_iata"], "name": pf["al_name"]},
        "aircraft": {
            "reg": pf["ac_reg"],
            "icao24": pf["ac_icao24"],
            "type_icao": pf["ac_type"],
            "type_name": pf["ac_type_name"],
            "min_turn": min_turn,
            "category": category,
            "category_label": chain.category_label(category),
        },
        "origin": {
            "icao": pf["origin_icao"],
            "iata": pf["origin_iata"],
            "name": pf["origin_name"],
            "city": pf["origin_city"],
            "tz": origin_tz,
            # Airport reference coordinates: let the slip progression bar follow the
            # tracker's live lat/lon along the route.
            "lat": pf.get("origin_lat"),
            "lon": pf.get("origin_lon"),
            "country": pf.get("origin_country"),
        },
        "dest": {
            "icao": pf["dest_icao"],
            "iata": pf["dest_iata"],
            "name": pf["dest_name"],
            "city": pf["dest_city"],
            "tz": dest_tz,
            "lat": pf.get("dest_lat"),
            "lon": pf.get("dest_lon"),
            "country": pf.get("dest_country"),
        },
        "turn": turn,
        "turn_pending_from": turn_pending_from,
        "gates": _gate_state(conn, pf),
        "arrival_briefing": arrival_briefing,
        "departure_briefing": departure_briefing,
        "milestones": milestones,
        "countdown": countdown(pf["etd_utc"], pf["eta_utc"], milestones, now),
        "track": {
            "status": pf["track_status"],
            "source": pf["track_source"],
            "updated_at": pf["track_updated_at"],
            "out_utc": pf["actual_out_utc"],
            "off_utc": pf["actual_off_utc"],
            "on_utc": pf["actual_on_utc"],
            "in_utc": pf["actual_in_utc"],
            "deboarding_required": bool(pf.get("deboarding_required")),
            "deboarding_done_utc": pf.get("deboarding_done_utc"),
            "position": position,
            "trend": vertical_trend,
        },
        "cloud_id": pf.get("cloud_id"),
        "pilot": {
            "id": pf.get("owner_id"),
            "name": pf.get("owner_name"),
        },
        "static_id": static_id,
        "simbrief_url": simbrief_url,
        "ofp_url": build_ofp_url(static_id, simbrief_user),
        "events": events,
    }


def create_flight(
    conn: sqlite3.Connection, data: dict, now: datetime | None = None
) -> dict:
    now = now or now_utc()
    fields = _resolve_filing(conn, data)
    if data.get("delay_reason") not in (None, ""):
        fields["simbrief_params"] = opsmeta.params_with_delay_reason(
            fields["simbrief_params"], data.get("delay_reason")
        )
    if "planned_delay_min" in data and data.get("planned_delay_min") not in (None, ""):
        fields["simbrief_params"] = opsmeta.params_with_planned_delay(
            fields["simbrief_params"], data.get("planned_delay_min")
        )
    _enforce_live_floor(conn, fields, now)
    _validate_aircraft_route(conn, fields)
    filed = parse_iso(fields["filed_etd_utc"])
    eta = filed + timedelta(minutes=fields["block_min"])
    check_aircraft_lock(conn, fields["aircraft"], filed, eta)
    dep_gate = clean_gate(data.get("dep_gate"))
    arr_gate = clean_gate(data.get("arr_gate"))
    gate_source = "manual" if (dep_gate or arr_gate) else None
    cursor = conn.execute(
        """INSERT INTO flight
           (aircraft_id, flight_number, callsign, origin_id, dest_id, block_min,
            filed_etd_utc, etd_utc, eta_utc, notes, route, alternate_icao,
            flight_level, cost_index, pax, simbrief_params_json, dep_gate, arr_gate,
            gate_source, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           RETURNING id""",
        (
            fields["aircraft"]["id"],
            fields["flight_number"],
            fields["callsign"],
            fields["origin_id"],
            fields["dest_id"],
            fields["block_min"],
            fields["filed_etd_utc"],
            iso(filed),
            iso(eta),
            fields["notes"],
            fields["route"],
            fields["alternate"],
            fields["flight_level"],
            fields["cost_index"],
            fields["pax"],
            json.dumps(fields["simbrief_params"], sort_keys=True)
            if fields["simbrief_params"]
            else None,
            dep_gate,
            arr_gate,
            gate_source,
            iso(now),
            iso(now),
        ),
    )
    flight_id = cursor.fetchone()[0]
    # A manually moved aircraft now follows the flight plan / tracker again.
    conn.execute(
        "UPDATE aircraft SET location_override = NULL WHERE id = ? AND location_override IS NOT NULL",
        (fields["aircraft"]["id"],),
    )
    conn.execute(
        "INSERT INTO flight_event (flight_id, at_utc, kind, detail) VALUES (?, ?, ?, ?)",
        (
            flight_id,
            iso(now),
            "filed",
            f"Filed {fields['flight_number']} {fields['origin']['icao']}→{fields['dest']['icao']} "
            f"push {fields['filed_etd_utc']} ({fields['block_min']}' block)",
        ),
    )
    from . import cloud as cloud_service

    cloud_service.prepare_local_flight(conn, flight_id)
    aircraft = chain.aircraft_record(conn, fields["aircraft"]["id"])
    # Filing the return/next leg on the same aircraft turns a previous "full stop" back into
    # a planned turnaround automatically.
    try:
        legs = chain.chain_flights(conn, aircraft["id"])
        idx = next((i for i, item in enumerate(legs) if int(item["id"]) == int(flight_id)), None)
        if idx is not None and idx > 0:
            prev = legs[idx - 1]
            if int(prev.get("dest_id") or 0) == int(fields["origin_id"]):
                prev_params = opsmeta.parse_params(prev.get("simbrief_params_json"))
                if opsmeta.is_full_stop(prev_params):
                    cleared = opsmeta.params_with_turnaround_choice(prev_params, full_stop=False)
                    conn.execute(
                        "UPDATE flight SET simbrief_params_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(cleared, sort_keys=True), iso(now), prev["id"]),
                    )
    except Exception:  # noqa: BLE001 - best-effort cleanup of the previous leg flag
        pass
    shifts = chain.coordinate_chain(conn, aircraft, now)
    return {"flight": flight_payload(conn, flight_id, now), "shifts": shifts}


def update_flight(
    conn: sqlite3.Connection, flight_id: int, patch: dict, now: datetime | None = None
) -> dict:
    now = now or now_utc()
    base = _base_flight(conn, flight_id)
    if opsmeta.is_cancelled(base.get("simbrief_params_json")):
        raise ValueError("Cancelled flights cannot be modified, amended or restored.")
    # Past (completed) flights keep their route, times, aircraft and actuals; only safe
    # details remain editable: flight number, callsign, notes plus ops settings such as
    # gates, ground time and delay fields (they never change the flown route).
    completed_base = _flight_status(now, base) == "completed"
    completed_edit_keys = (
        "dep_gate", "arr_gate", "turn_min", "full_stop", "turnaround", "delay_reason",
        "planned_delay_min", "flight_number", "callsign", "notes",
    )
    ops_only_patch = bool(patch) and all(k in completed_edit_keys for k in patch)
    if completed_base and not ops_only_patch:
        raise ValueError(
            "Completed flights can only change flight number, callsign, notes, gates and delay details."
        )
    fields = _resolve_filing(conn, patch, base)
    if "turn_min" in patch:
        raw_turn = patch.get("turn_min")
        minutes = None
        if raw_turn not in (None, ""):
            try:
                minutes = int(raw_turn)
            except (TypeError, ValueError) as exc:
                raise ValueError("Ground time must be a whole number of minutes.") from exc
            if not 1 <= minutes <= opsmeta.MAX_TURN_MIN:
                raise ValueError(
                    "Ground time must be between 1 minute and 7 days (10080 minutes)."
                )
        fields["simbrief_params"] = opsmeta.params_with_turn(fields["simbrief_params"], minutes)
    if "cancelled" in patch:
        fields["simbrief_params"] = opsmeta.params_with_cancelled(
            fields["simbrief_params"], bool(patch.get("cancelled"))
        )
    if "full_stop" in patch or "turnaround" in patch:
        fields["simbrief_params"] = opsmeta.params_with_turnaround_choice(
            fields["simbrief_params"],
            full_stop=bool(patch["full_stop"]) if "full_stop" in patch else None,
            turnaround=bool(patch["turnaround"]) if "turnaround" in patch else None,
        )
    if "delay_reason" in patch:
        fields["simbrief_params"] = opsmeta.params_with_delay_reason(
            fields["simbrief_params"], patch.get("delay_reason")
        )
    if "planned_delay_min" in patch:
        fields["simbrief_params"] = opsmeta.params_with_planned_delay(
            fields["simbrief_params"], patch.get("planned_delay_min")
        )
    _enforce_live_floor(conn, fields, now, base)
    # Gates, ground time, delay reason and the cancel flag are ops settings: they never
    # change the route, so they are not re-validated against the aircraft chain (and never
    # void the release).
    gates_only_patch = bool(patch) and all(
        k in (
            "dep_gate", "arr_gate", "turn_min", "cancelled", "full_stop", "turnaround",
            "delay_reason", "planned_delay_min", "flight_number", "callsign", "notes",
        )
        for k in patch
    )
    if not gates_only_patch:
        _validate_aircraft_route(conn, fields, exclude_flight_id=flight_id, base=base)
    old_aircraft_id = base["aircraft_id"]
    new_aircraft_id = fields["aircraft"]["id"]
    # A completed flight keeps its actuals, tracker data and gates when only its identity
    # label (flight number / callsign / notes) is corrected after landing.
    identity_changed = (
        old_aircraft_id != new_aircraft_id
        or (base["flight_number"] != fields["flight_number"] and not completed_base)
    )

    filed = parse_iso(fields["filed_etd_utc"])
    eta = filed + timedelta(minutes=fields["block_min"])
    timing_changed = (
        old_aircraft_id != new_aircraft_id
        or base["filed_etd_utc"] != fields["filed_etd_utc"]
        or int(base["block_min"]) != int(fields["block_min"])
    )
    if timing_changed:
        check_aircraft_lock(
            conn, fields["aircraft"], filed, eta, exclude_flight_id=flight_id
        )
    old_sb = base.get("simbrief_params_json") or "{}"
    new_sb = (
        json.dumps(fields["simbrief_params"], sort_keys=True)
        if fields["simbrief_params"]
        else "{}"
    )
    # Dispatch-only keys inside simbrief_params (OFP plan, turnaround override) are not
    # SimBrief OFP figures either, so they do not count as a release-material change.
    def _release_params(raw_json) -> dict:
        data = opsmeta.parse_params(raw_json)
        return {k: v for k, v in data.items() if k not in opsmeta.SPECIAL_KEYS}

    # The flight release is tied to the flight as released. Amending any
    # operational detail (times, aircraft, route, OFP figures) voids it; the
    # PIC must review and sign again.
    release_material_change = not gates_only_patch and (
        base["flight_number"] != fields["flight_number"]
        or old_aircraft_id != new_aircraft_id
        or base["origin_id"] != fields["origin_id"]
        or base["dest_id"] != fields["dest_id"]
        or base["filed_etd_utc"] != fields["filed_etd_utc"]
        or int(base["block_min"]) != int(fields["block_min"])
        or (base.get("route") or "") != (fields["route"] or "")
        or (base.get("alternate_icao") or "") != (fields["alternate"] or "")
        or (base.get("flight_level") or "") != (fields["flight_level"] or "")
        or (base.get("cost_index") or "") != (fields["cost_index"] or "")
        or base.get("pax") != fields["pax"]
        or _release_params(old_sb) != _release_params(new_sb)
    )
    release_voided = bool(base.get("released_at_utc") and release_material_change)
    released_at = None if release_voided else base.get("released_at_utc")
    released_by = None if release_voided else base.get("released_by")
    release_signature = None if release_voided else base.get("release_signature")
    # Gates are stand assignments, not part of the OFP release: changing them never voids
    # a signature. They are cleared when the flight's airports or number change.
    route_identity_changed = (
        base["origin_id"] != fields["origin_id"]
        or base["dest_id"] != fields["dest_id"]
        or (base["flight_number"] != fields["flight_number"] and not completed_base)
    )
    dep_gate = None if route_identity_changed else (base.get("dep_gate") or None)
    arr_gate = None if route_identity_changed else (base.get("arr_gate") or None)
    gate_source = None if route_identity_changed else (base.get("gate_source") or None)
    gate_ref = None if route_identity_changed else (base.get("gate_ref") or None)
    gates_patched = "dep_gate" in patch or "arr_gate" in patch
    if "dep_gate" in patch:
        dep_gate = clean_gate(patch.get("dep_gate"))
    if "arr_gate" in patch:
        arr_gate = clean_gate(patch.get("arr_gate"))
    if gates_patched:
        gate_source = "manual" if (dep_gate or arr_gate) else None
        gate_ref = None  # typed by hand: no referenced real flight anymore
    gates_changed = (
        (base.get("dep_gate") or None) != dep_gate
        or (base.get("arr_gate") or None) != arr_gate
        or (base.get("gate_source") or None) != gate_source
        or (base.get("gate_ref") or None) != gate_ref
    )
    conn.execute(
        """UPDATE flight SET aircraft_id = ?, flight_number = ?, callsign = ?,
           origin_id = ?, dest_id = ?, block_min = ?, filed_etd_utc = ?, etd_utc = ?,
           eta_utc = ?, notes = ?, route = ?, alternate_icao = ?, flight_level = ?,
           cost_index = ?, pax = ?, simbrief_params_json = ?, recalc_note = NULL,
           released_at_utc = ?, released_by = ?, release_signature = ?, dep_gate = ?, arr_gate = ?,
           gate_source = ?, gate_ref = ?, updated_at = ?
           WHERE id = ?""",
        (
            new_aircraft_id,
            fields["flight_number"],
            fields["callsign"],
            fields["origin_id"],
            fields["dest_id"],
            fields["block_min"],
            fields["filed_etd_utc"],
            iso(filed),
            iso(eta),
            fields["notes"],
            fields["route"],
            fields["alternate"],
            fields["flight_level"],
            fields["cost_index"],
            fields["pax"],
            json.dumps(fields["simbrief_params"], sort_keys=True)
            if fields["simbrief_params"]
            else None,
            released_at,
            released_by,
            release_signature,
            dep_gate,
            arr_gate,
            gate_source,
            gate_ref,
            iso(now),
            flight_id,
        ),
    )
    if identity_changed:
        # Tracker actuals belong to the old identity; the new flight starts clean.
        conn.execute(
            "UPDATE flight SET actual_out_utc = NULL, actual_off_utc = NULL, "
            "actual_on_utc = NULL, actual_in_utc = NULL, track_status = NULL, "
            "track_source = NULL, track_updated_at = NULL, position_json = NULL, "
            "deboarding_required = 0, deboarding_done_utc = NULL "
            "WHERE id = ?",
            (flight_id,),
        )
    if gates_only_patch:
        identity_detail_changed = any(
            k in patch for k in ("flight_number", "callsign", "notes")
        )
        if identity_detail_changed:
            conn.execute(
                "INSERT INTO flight_event (flight_id, at_utc, kind, detail) VALUES (?, ?, ?, ?)",
                (
                    flight_id, iso(now), "updated",
                    f"Flight details updated - {fields['flight_number']} / {fields['callsign'] or 'no callsign'}",
                ),
            )
        if gates_changed:
            conn.execute(
                "INSERT INTO flight_event (flight_id, at_utc, kind, detail) VALUES (?, ?, ?, ?)",
                (
                    flight_id, iso(now), "gate",
                    f"Gates updated — departure {dep_gate or '—'}, arrival {arr_gate or '—'}",
                ),
            )
    else:
        conn.execute(
            "INSERT INTO flight_event (flight_id, at_utc, kind, detail) VALUES (?, ?, ?, ?)",
            (flight_id, iso(now), "updated", f"{fields['flight_number']} details updated"),
        )
    if release_voided:
        conn.execute(
            "INSERT INTO flight_event (flight_id, at_utc, kind, detail) VALUES (?, ?, ?, ?)",
            (
                flight_id,
                iso(now),
                "release_void",
                "Flight release voided — flight details changed; review and sign again",
            ),
        )

    shifts: list[dict] = []
    for aircraft_id in dict.fromkeys((old_aircraft_id, new_aircraft_id)):
        aircraft = chain.aircraft_record(conn, aircraft_id)
        shifts.extend(chain.coordinate_chain(conn, aircraft, now))
    return {
        "flight": flight_payload(conn, flight_id, now),
        "shifts": shifts,
        "release_voided": release_voided,
    }


def delete_flight(
    conn: sqlite3.Connection, flight_id: int, now: datetime | None = None
) -> dict:
    now = now or now_utc()
    base = row(
        conn,
        "SELECT id, aircraft_id, flight_number FROM flight WHERE id = ?",
        (flight_id,),
    )
    if not base:
        raise LookupError(f"Flight {flight_id} not found")
    conn.execute("DELETE FROM flight WHERE id = ?", (flight_id,))
    aircraft = chain.aircraft_record(conn, base["aircraft_id"])
    shifts = chain.coordinate_chain(conn, aircraft, now)
    return {"ok": True, "shifts": shifts}


def validate_release_request(
    base: dict,
    signature: str,
    expected_pilot: str | None = None,
    signature_image: str | None = None,
) -> tuple[str, str]:
    """Validate the PIC name + drawn signature; returns (canonical name, image)."""
    name = " ".join(str(signature or "").split())
    if not name:
        raise ValueError(
            "Please sign and enter your name as the PIC signature — the release cannot be signed without it."
        )
    if len(name) < 2:
        raise ValueError("Please enter your full name as the PIC signature (at least 2 characters).")
    if len(name) > 80:
        raise ValueError("PIC signature is too long (maximum 80 characters).")
    expected = " ".join(str(expected_pilot or "").split())
    if expected and name.casefold() != expected.casefold():
        raise ValueError(
            f"Please enter your name exactly as it appears on your pilot profile (PIC: {expected})."
        )
    image = clean_signature_image(signature_image)
    if not image:
        raise ValueError(
            "Please draw or paste your signature first — the release cannot be signed without it."
        )
    if opsmeta.is_cancelled(base.get("simbrief_params_json")):
        raise ValueError("Cancelled flights cannot be signed, modified or restored.")
    return expected or name, image


async def ensure_release_briefing_matches(conn: sqlite3.Connection, base: dict) -> None:
    """Block release when no OFP was filed directly and SimBrief's briefing mismatches.

    If the flight already carries its own imported OFP plan (route imported / OFP
    generated from Dispatch), its briefing is this flight's own. A manually filed flight
    has no stored plan, so the pilot relies on the fetched SimBrief briefing - that
    briefing must match this exact flight (carrier/number/suffix, route and date) or
    the release cannot be signed. When no SimBrief Pilot ID is configured offline,
    there is no remote briefing to verify and the release proceeds as before.
    """
    from . import simbrief as simbrief_service
    from . import settings as runtime_settings

    plan = opsmeta.plan_from_params(opsmeta.parse_params(base.get("simbrief_params_json")))
    if plan:
        return
    if not runtime_settings.simbrief_user(conn):
        return
    try:
        info = await simbrief_service.fetch_briefing(conn, base)
    except simbrief_service.SimBriefError as exc:
        raise ValueError(
            f"Flight release blocked - no matching SimBrief briefing for this flight "
            f"({exc}). Generate or import this flight's own OFP briefing first."
        ) from exc
    if not info.get("matches"):
        raise ValueError(
            "Flight release blocked - the SimBrief briefing does not match this exact "
            "flight (flight number, route and date)."
        )


def _aircraft_on_stand(record: dict) -> bool:
    """True while the tracked aircraft is still parked at the gate (before pushback)."""
    if record.get("actual_off_utc") or record.get("actual_on_utc") or record.get("actual_in_utc"):
        return False
    status = str(record.get("track_status") or "").strip().lower()
    if status in ("taxi", "airborne", "landed", "in_block", "cancelled", "diverted"):
        return False
    try:
        pos = json.loads(record.get("position_json") or "{}")
    except (TypeError, ValueError):
        pos = {}
    if isinstance(pos, dict):
        on_ground = pos.get("on_ground")
        if on_ground in (False, 0, "0", "false", "False"):
            return False
        try:
            if float(pos.get("gs_kt") or 0) > 50:
                return False
        except (TypeError, ValueError):
            pass
    return status in ("scheduled", "boarding")


def sign_release(
    conn: sqlite3.Connection,
    flight_id: int,
    signature: str,
    now: datetime | None = None,
    expected_pilot: str | None = None,
    signature_image: str | None = None,
) -> dict:
    """Sign the flight release as Pilot-in-Command: sign first, then type your name.

    Both parts are mandatory: ``signature_image`` is the drawn or pasted signature
    (PNG/JPEG/WebP data URL, stored with the release) and ``signature`` is the PIC's
    typed name, which must match ``expected_pilot`` (the signed-in pilot / configured
    pilot name) when known (whitespace-normalised, case-insensitive).
    """
    now = now or now_utc()
    base = _base_flight(conn, flight_id)
    # Record the PIC's canonical pilot name, not the raw typing/casing.
    signed_name, image = validate_release_request(base, signature, expected_pilot, signature_image)
    status = _flight_status(now, base)
    # Previous flight of the same aircraft already landed here (same airport = this flight's
    # departure) but still deboarding: the release of THIS flight may be signed anyway — the
    # aircraft is at the arrival/departure airport of the next flight. This flight only goes
    # LIVE (tracked) once that deboarding is complete.
    prev_landed_here = previous_flight_landed_here(conn, base, now)
    if status == "live" and _has_open_previous_flight(conn, base, now) and not prev_landed_here:
        # Same aircraft: a later rotation is not the active leg while an earlier flight of
        # this aircraft is still open, so it cannot be released yet.
        status = "upcoming"
    if status == "completed":
        raise ValueError(
            "This flight is already completed - a flight release can no longer be signed."
        )
    # The release is signed at the gate: the aircraft must be detected LIVE on stand in the
    # sim (tracker sees this flight), or have just landed here from the previous flight and
    # still be at the stand. Upcoming (not in the sim yet) or already pushed back flights
    # cannot be released.
    if status != "live" and not prev_landed_here:
        raise ValueError(
            "Flight release can only be signed once the aircraft is detected LIVE on stand "
            "in the sim (tracker active at the departure gate)."
        )
    if not prev_landed_here and not _aircraft_on_stand(base):
        raise ValueError(
            "Flight release can only be signed while the aircraft is on stand - it has "
            "already left the gate or is not parked yet."
        )
    conn.execute(
        "UPDATE flight SET released_at_utc = ?, released_by = ?, release_signature = ?, "
        "updated_at = ? WHERE id = ?",
        (iso(now), signed_name, image, iso(now), flight_id),
    )
    conn.execute(
        "INSERT INTO flight_event (flight_id, at_utc, kind, detail) VALUES (?, ?, ?, ?)",
        (flight_id, iso(now), "released", f"Flight release signed by PIC {signed_name}"),
    )
    return {"flight": flight_payload(conn, flight_id, now)}


def void_release(
    conn: sqlite3.Connection, flight_id: int, now: datetime | None = None
) -> dict:
    """Void a signed flight release (the PIC must review and sign again)."""
    now = now or now_utc()
    base = _base_flight(conn, flight_id)
    if opsmeta.is_cancelled(base.get("simbrief_params_json")):
        raise ValueError("Cancelled flights cannot be modified, amended or restored.")
    was_released = bool(base.get("released_at_utc"))
    conn.execute(
        "UPDATE flight SET released_at_utc = NULL, released_by = NULL, release_signature = NULL, "
        "updated_at = ? WHERE id = ?",
        (iso(now), flight_id),
    )
    if was_released:
        conn.execute(
            "INSERT INTO flight_event (flight_id, at_utc, kind, detail) VALUES (?, ?, ?, ?)",
            (flight_id, iso(now), "release_void", "Flight release voided by pilot"),
        )
    return {"flight": flight_payload(conn, flight_id, now)}


_LIST_CACHE: dict = {"entry": None}
_LIST_CACHE_TTL_SEC = 1.5


def _list_cache_signature(conn: sqlite3.Connection, now: datetime, reg: str | None) -> tuple | None:
    """Fingerprint that changes on any DB write (WAL file or connection data version)."""
    try:
        db_path = str(config.DB_PATH)
        st = os.stat(db_path)
        wal_path = db_path + "-wal"
        try:
            wal = os.stat(wal_path)
            wal_sig = (wal.st_mtime_ns, wal.st_size)
        except OSError:
            wal_sig = (0, 0)
        data_version = conn.execute("PRAGMA data_version").fetchone()[0]
        return (
            db_path, st.st_mtime_ns, st.st_size, wal_sig,
            int(data_version or 0),
            str(reg or "").strip().upper(),
            now.replace(microsecond=0).isoformat(),
        )
    except Exception:  # noqa: BLE001 - cache is best effort only
        return None


def list_flights(
    conn: sqlite3.Connection, now: datetime | None = None, reg: str | None = None
) -> list[dict]:
    now = now or now_utc()
    signature = _list_cache_signature(conn, now, reg)
    cached = _LIST_CACHE.get("entry")
    if (
        signature is not None and cached and cached[0] == signature
        and time.monotonic() - float(cached[1]) < _LIST_CACHE_TTL_SEC
    ):
        # Identical response for concurrent UI + mobile-worker builds; return a new list
        # so callers can filter/sort it without touching the cached one.
        return list(cached[2])
    if reg:
        aircraft = row(
            conn, "SELECT id FROM aircraft WHERE UPPER(reg) = UPPER(?)", (reg,)
        )
        if not aircraft:
            raise LookupError(f"Unknown registration: {reg}")
        ids = rows(
            conn,
            "SELECT id FROM flight WHERE aircraft_id = ? ORDER BY filed_etd_utc, id",
            (aircraft["id"],),
        )
    else:
        ids = rows(conn, "SELECT id FROM flight ORDER BY filed_etd_utc, id")
    settings = _all_settings(conn)
    result = [
        flight_payload(conn, item["id"], now, settings=settings) for item in ids
    ]
    if signature is not None:
        _LIST_CACHE["entry"] = (signature, time.monotonic(), result)
    return list(result)


async def _fetch_matching_ofp(
    conn: sqlite3.Connection, flight_id: int, base: dict, pilot: str, static_only: bool = False
) -> dict:
    """Fetch the newest SimBrief OFP matching this flight (latest or static_id).

    SimBrief can keep an older OFP under the flight's static_id while the pilot has
    generated a newer flight plan; compare both and prefer the newest matching one.
    """
    from . import simbrief as simbrief_service

    origin_row = row(conn, "SELECT icao, tz FROM airport WHERE id = ?", (base["origin_id"],)) or {}
    dest_row = row(conn, "SELECT icao FROM airport WHERE id = ?", (base["dest_id"],)) or {}
    base_origin = str(origin_row.get("icao") or "").upper()
    base_dest = str(dest_row.get("icao") or "").upper()
    base_number = str(base.get("flight_number") or "")
    base_etd = base.get("etd_utc")
    base_filed_etd = base.get("filed_etd_utc")
    origin_tz = origin_row.get("tz")

    def matches(payload: dict, require_date: bool = True) -> bool:
        # Exact flight identity: carrier + full flight number (including suffix),
        # route and departure date. A mismatched OFP is ignored so the flight keeps
        # its previously loaded OFP instead of being overwritten.
        return simbrief_service.ofp_matches_flight(
            payload,
            flight_number=base_number,
            origin_icao=base_origin,
            dest_icao=base_dest,
            etd_utc=base_etd,
            filed_etd_utc=base_filed_etd,
            origin_tz=origin_tz,
            require_date=require_date,
        )

    candidates: list[tuple[int, int, dict]] = []
    errors: list[Exception] = []
    latest_error: Exception | None = None
    static_candidates = (static_id_for(flight_id),) if static_only else (static_id_for(flight_id), None)
    for static_id in static_candidates:
        try:
            payload = await simbrief_service._fetch_ofp_json(pilot, static_id=static_id)
        except simbrief_service.SimBriefError as exc:
            errors.append(exc)
            if static_id is None:
                latest_error = exc
            continue
        if not isinstance(payload, dict):
            continue
        is_match = matches(payload)
        if not is_match and static_id is not None:
            # The OFP was requested with this flight's own DISPATCH_<id> static id.
            # Midnight/timezone date drift between the filed date and SimBrief's
            # schedule must not reject it when SimBrief confirms that same static id
            # and the carrier, flight number and route still match.
            payload_static = str((payload.get("params") or {}).get("static_id") or "").strip()
            if payload_static.upper() == static_id.upper() and matches(payload, require_date=False):
                is_match = True
        if not is_match:
            continue
        try:
            generated = int(str((payload.get("params") or {}).get("time_generated") or "0").strip())
        except (TypeError, ValueError):
            generated = 0
        candidates.append((generated, 1 if static_id is None else 0, payload))
    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return candidates[0][2]
    if latest_error is not None:
        raise latest_error
    if errors and len(errors) == 2:
        raise errors[0]
    raise ValueError(
        "SimBrief has no OFP matching this flight plan (exact flight number, route and "
        "departure date) - generate it from the SimBrief link first."
    )


async def import_simbrief(
    conn: sqlite3.Connection, flight_id: int, now: datetime | None = None, static_only: bool = False
) -> dict:
    """Import the latest SimBrief OFP route into an already scheduled flight.

    Only the flight's route is updated from the SimBrief OFP (the flight's own static_id
    first, otherwise the latest OFP when it matches this route and flight number).
    """
    from . import simbrief as simbrief_service

    now = now or now_utc()
    base = _base_flight(conn, flight_id)
    if opsmeta.is_cancelled(base.get("simbrief_params_json")):
        raise ValueError("Cancelled flights cannot be modified, amended or restored.")
    if _flight_status(now, base) == "completed":
        raise ValueError("Completed flights cannot be amended.")
    pilot = runtime_settings.simbrief_user(conn)
    if not pilot:
        raise ValueError("Set your SimBrief Pilot ID in Settings to import the SimBrief OFP.")
    origin_row = row(conn, "SELECT icao FROM airport WHERE id = ?", (base["origin_id"],)) or {}
    dest_row = row(conn, "SELECT icao FROM airport WHERE id = ?", (base["dest_id"],)) or {}
    base_origin = str(origin_row.get("icao") or "").upper()
    base_dest = str(dest_row.get("icao") or "").upper()
    conn.commit()  # release any SQLite read/write lock before awaiting SimBrief
    payload = await _fetch_matching_ofp(conn, flight_id, base, pilot, static_only=static_only)

    fleet = rows(
        conn,
        "SELECT ac.reg, ac.icao24, ac.type_icao, ac.type_name, ac.livery, ac.min_turn, "
        "al.icao AS airline_icao, al.iata AS airline_iata "
        "FROM aircraft ac LEFT JOIN airline al ON al.id = ac.airline_id "
        "WHERE ac.active = 1 ORDER BY ac.reg",
    )
    airports = {
        r["icao"]: r for r in rows(conn, "SELECT icao, iata, name, city, tz FROM airport")
    }
    preview = simbrief_service.parse_latest_ofp(payload, fleet=fleet, airports=airports)
    origin = str((preview.get("origin") or {}).get("icao") or "").upper()
    dest = str((preview.get("dest") or {}).get("icao") or "").upper()
    if origin != base_origin or dest != base_dest:
        raise ValueError(
            f"SimBrief OFP route {origin} -> {dest} does not match this flight "
            f"({base_origin} -> {base_dest})."
        )
    filing = preview.get("filing") or {}
    route = filing.get("route")
    if not route:
        raise ValueError("The SimBrief OFP has no route to import.")
    # Importing the OFP only updates the flight's route; times, block, pax, level, alternate
    # and the other SimBrief parameters keep the values filed in Dispatch. The internal OFP
    # navlog snapshot is refreshed too so the route map and live forecast use this OFP.
    patch: dict = {"route": route}
    plan = preview.get("ofp_plan")
    if plan:
        params = opsmeta.params_with_plan(
            opsmeta.parse_params(base.get("simbrief_params_json")), plan
        )
        patch["simbrief_params"] = params
    result = update_flight(conn, flight_id, patch, now)
    result["route_imported"] = True
    return result


async def refresh_ofp_plan(
    conn: sqlite3.Connection, flight_id: int, now: datetime | None = None
) -> dict:
    """Fetch this flight's SimBrief OFP navlog and store it for the ETA/TOD forecast.

    Flights imported before the navlog snapshot existed have no ``_ofp_plan`` yet; the owner's
    app calls this once (POST /api/flights/{id}/ofp-plan) to fill it in.
    """
    from . import simbrief as simbrief_service

    now = now or now_utc()
    try:
        base = _base_flight(conn, flight_id)
    except LookupError:
        raise
    if opsmeta.is_cancelled(base.get("simbrief_params_json")):
        raise ValueError("Cancelled flights cannot be modified, amended or restored.")
    pilot = runtime_settings.simbrief_user(conn)
    if not pilot:
        raise ValueError("Set your SimBrief Pilot ID in Settings to load the OFP wind/TOD plan.")
    conn.commit()  # release any SQLite lock before awaiting SimBrief
    try:
        payload = await _fetch_matching_ofp(conn, flight_id, base, pilot)
    except ValueError:
        # No SimBrief OFP matches this exact flight (carrier/number/suffix, route and
        # departure date). Keep the OFP already loaded on the flight untouched.
        previous = opsmeta.plan_from_params(opsmeta.parse_params(base.get("simbrief_params_json")))
        if previous:
            return {
                "flight": flight_payload(conn, flight_id, now),
                "ofp_plan": previous,
                "preserved": True,
            }
        raise
    plan = simbrief_service.extract_ofp_plan(payload)
    if not plan:
        raise ValueError("The SimBrief OFP has no navlog to build the wind/TOD forecast from.")
    params = opsmeta.parse_params(base.get("simbrief_params_json"))
    params = opsmeta.params_with_plan(params, plan)
    conn.execute(
        "UPDATE flight SET simbrief_params_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(params, sort_keys=True), iso(now), flight_id),
    )
    conn.commit()
    return {"flight": flight_payload(conn, flight_id, now), "ofp_plan": plan}
