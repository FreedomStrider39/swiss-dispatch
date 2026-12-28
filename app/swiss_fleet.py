"""Swiss operating fleet (December 2026): SWISS, Edelweiss, Helvetic, Chair.

Registrations and types come from the Flightradar24 airline fleet pages
(LX / SWR, WK / EDW, 2L / OAW, CS / CSW) and December 2026 fleet overviews.
SWISS places its LX code on Edelweiss and Helvetic flights (wet-lease /
code-share) and Chair Airlines is the fourth Swiss carrier based at Zurich,
so dispatch keeps all four fleets together.

Both Zurich (LSZH) and Geneva (LSGG) are SWISS home bases; see ``config`` and
``services.chain`` for the dual-base turnaround rules.

Tuple layout: (reg, type_icao, type_name, min_turn, category)
``min_turn`` is the minimum ground time at a base (LSZH or LSGG) in minutes;
outstations add the category buffer.
"""
from __future__ import annotations


def _letters(prefix: str, first: str, last: str) -> list[str]:
    return [f"{prefix}{chr(code)}" for code in range(ord(first), ord(last) + 1)]


# --- SWISS International Air Lines (SWR / LX) ---------------------------------
SWISS_FLEET: list[tuple[str, str, str, int, str]] = []
_SWISS_GROUPS: list[tuple[str, str, int, str, list[str]]] = [
    # Light — regional / short-haul
    ("BCS1", "Airbus A220-100", 35, "light", ["HB-JBA", "HB-JBF", "HB-JBG", "HB-JBI"]),
    ("BCS3", "Airbus A220-300", 35, "light", _letters("HB-JC", "A", "U")),
    # Medium-haul — narrowbody
    ("A320", "Airbus A320-214", 45, "medium", ["HB-IJL", "HB-IJN", "HB-IJO", "HB-IJQ", "HB-IJR"]),
    ("A20N", "Airbus A320neo", 45, "medium", [
        "HB-JDA", "HB-JDC", "HB-JDD", "HB-JDE", "HB-JDF", "HB-JDG",
        "HB-JDH", "HB-JDI", "HB-JDJ", "HB-JDK", "HB-JDL", "HB-JDM",
    ]),
    ("A321", "Airbus A321-111", 45, "medium", ["HB-IOD"]),
    ("A321", "Airbus A321-200", 45, "medium", ["HB-IOM", "HB-ION", "HB-IOO"]),
    ("A21N", "Airbus A321neo", 45, "medium", _letters("HB-JP", "A", "H")),
    # Heavy — long-haul widebody
    ("A333", "Airbus A330-343", 75, "heavy", _letters("HB-JH", "A", "N")),
    ("A343", "Airbus A340-313", 75, "heavy", ["HB-JMA", "HB-JMH", "HB-JMI"]),
    ("A359", "Airbus A350-900", 75, "heavy", _letters("HB-IF", "A", "D")),
    ("B77W", "Boeing 777-300ER", 90, "heavy", _letters("HB-JN", "A", "L")),
]
for _type_icao, _type_name, _min_turn, _category, _regs in _SWISS_GROUPS:
    for _reg in _regs:
        SWISS_FLEET.append((_reg, _type_icao, _type_name, _min_turn, _category))

# --- Edelweiss Air (EDW / WK) --------------------------------------------------
EDELWEISS_FLEET: list[tuple[str, str, str, int, str]] = []
_EDELWEISS_GROUPS: list[tuple[str, str, int, str, list[str]]] = [
    ("A359", "Airbus A350-900", 75, "heavy", _letters("HB-IH", "A", "F")),
    ("A343", "Airbus A340-313", 75, "heavy", ["HB-JMC", "HB-JMD", "HB-JME"]),
    ("A320", "Airbus A320-214", 45, "medium", [
        "HB-IHX", "HB-IHY", "HB-IHZ", "HB-IJU", "HB-IJV", "HB-IJW",
        "HB-JJK", "HB-JJL", "HB-JJM", "HB-JJN", "HB-JLP", "HB-JLQ",
        "HB-JLR", "HB-JLS", "HB-JLT",
    ]),
    ("A20N", "Airbus A320neo", 45, "medium", ["HB-JDB"]),
]
for _type_icao, _type_name, _min_turn, _category, _regs in _EDELWEISS_GROUPS:
    for _reg in _regs:
        EDELWEISS_FLEET.append((_reg, _type_icao, _type_name, _min_turn, _category))

# --- Helvetic Airways (OAW / 2L) -----------------------------------------------
HELVETIC_FLEET: list[tuple[str, str, str, int, str]] = []
_HELVETIC_GROUPS: list[tuple[str, str, int, str, list[str]]] = [
    ("E190", "Embraer E190", 35, "light", ["HB-JVM", "HB-JVO", "HB-JVP", "HB-JVX", "HB-JVY"]),
    ("E195", "Embraer E195", 35, "light", ["HB-JVA", "HB-JVJ", "HB-JVW", "HB-JVZ"]),
    ("E290", "Embraer E190-E2", 35, "light", _letters("HB-AZ", "A", "H")),
    ("E295", "Embraer E195-E2", 35, "light", _letters("HB-AZ", "I", "M")),
]
for _type_icao, _type_name, _min_turn, _category, _regs in _HELVETIC_GROUPS:
    for _reg in _regs:
        HELVETIC_FLEET.append((_reg, _type_icao, _type_name, _min_turn, _category))

# --- Chair Airlines (CSW / CS) -------------------------------------------------
# Formerly Germania Flug; based at Zurich (LSZH). Fleet (late 2026): 1x A319 + 4x A320.
CHAIR_FLEET: list[tuple[str, str, str, int, str]] = [
    ("HB-JOJ", "A319", "Airbus A319-112", 45, "medium"),
    ("HB-JOK", "A320", "Airbus A320-214", 45, "medium"),
    ("HB-JOP", "A320", "Airbus A320-214", 45, "medium"),
    ("HB-JOS", "A320", "Airbus A320-214", 45, "medium"),
    ("HB-JOO", "A320", "Airbus A320-214", 45, "medium"),
]

AIRLINES: list[dict] = [
    {
        "icao": "SWR", "iata": "LX", "name": "SWISS International Air Lines",
        "operator": "Swiss International Air Lines",
        "callsign": "SWISS", "home_base": "LSZH", "fleet": SWISS_FLEET,
    },
    {
        "icao": "EDW", "iata": "WK", "name": "Edelweiss Air",
        "callsign": "EDELWEISS", "home_base": "LSZH", "fleet": EDELWEISS_FLEET,
    },
    {
        "icao": "OAW", "iata": "2L", "name": "Helvetic Airways",
        "callsign": "HELVETIC", "home_base": "LSZH", "fleet": HELVETIC_FLEET,
    },
    {
        "icao": "CSW", "iata": "CS", "name": "Chair Airlines",
        "operator": "Chair Airlines",
        "callsign": "EIGER", "home_base": "LSZH", "fleet": CHAIR_FLEET,
    },
]

ALL_FLEET: list[tuple[str, str, str, str, int, str]] = [
    (airline["icao"], reg, type_icao, type_name, min_turn, category)
    for airline in AIRLINES
    for reg, type_icao, type_name, min_turn, category in airline["fleet"]
]

SWISS_FLEET_REGS = tuple(item[0] for item in SWISS_FLEET)
EDELWEISS_FLEET_REGS = tuple(item[0] for item in EDELWEISS_FLEET)
HELVETIC_FLEET_REGS = tuple(item[0] for item in HELVETIC_FLEET)
CHAIR_FLEET_REGS = tuple(item[0] for item in CHAIR_FLEET)
ALL_FLEET_REGS = tuple(item[1] for item in ALL_FLEET)
