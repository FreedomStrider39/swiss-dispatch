"""Swiss carrier (LX / WK / 2L / CS) scheduled destination network.

Used to decide whether a flight goes to a station the airline actually serves
(a normal passenger flight) or has to be operated as a ferry — an empty
positioning flight — for example when a maintenance base is not on the route
network.

The set below is taken from the official Zurich Airport flight feed
(flightdata.flughafen-zuerich.ch) for SWISS Group carriers (LX, WK, 2L) over a
representative week in December 2026, mapped to ICAO codes, plus the home
bases.  Update it from the same feed when the network changes.
"""
from __future__ import annotations

SERVED_AIRPORTS: frozenset[str] = frozenset({
    # Home bases
    "LSZH", "LSGG",
    # Europe
    "BIKF", "BKPR", "EBBR", "EDDB", "EDDC", "EDDH", "EDDL", "EDDS", "EDDV", "EDDW",
    "EETN", "EFIV", "EFKT", "EFRO", "EFTP", "EGBB", "EGCC", "EGKK", "EGLC", "EGLL",
    "EGPH", "EHAM", "EIDW", "EKCH", "ELLX", "ENEV", "ENGM", "ENTC", "EPKK", "EPWA",
    "EPWR", "ESGG", "ESPA", "ESSA", "EYVI", "GCFV", "GCLA", "GCLP", "GCRR", "GCTS",
    "GMAD", "GMMX", "GVAC", "GVNP", "GVSV", "HECA", "HEGN", "HEMA", "HESH", "HESX",
    "LATI", "LBSF", "LCLK", "LDSP", "LEAL", "LEBB", "LEBL", "LEIB", "LEMD", "LEMG",
    "LEPA", "LEST", "LEVC", "LEZL", "LFBD", "LFML", "LFMN", "LFPG", "LGAV", "LGTS",
    "LHBP", "LIBD", "LIBR", "LICA", "LICC", "LICJ", "LIEE", "LIMC", "LIPE", "LIPZ",
    "LIRF", "LIRN", "LIRQ", "LJLJ", "LKPR", "LLBG", "LMML", "LOWG", "LPFR", "LPMA",
    "LPPR", "LPPT", "LQSA", "LRCL", "LROP", "LWSK", "LYBE", "LZKZ", "OLBA", "UGTB",
    # Long-haul / leisure (SWISS, Edelweiss, Helvetic, Chair)
    "CYUL", "FACT", "FAOR", "FIMP", "HTZA", "KBOS", "KEWR", "KIAD", "KJFK", "KLAX",
    "KMIA", "KORD", "KSFO", "KTPA", "MDPC", "MKJS", "MMUN", "MRLB", "MROC", "RJAA",
    "SAEZ", "SBGR", "SKCG", "VABB", "VCBI", "VHHH", "VIDP", "VOBL", "VRMM", "VTBS",
    "VTSP", "WSSS", "ZSPD",
})


def normalize_icao(code: str | None) -> str:
    return str(code or "").strip().upper()


def is_served(airport_icao: str | None, airline_icao: str | None = None) -> bool:
    """True when the SWISS Group serves this airport (normal passenger flight).

    ``airline_icao`` is accepted for future per-carrier networks; all three
    group carriers currently share the combined network list.
    """
    return normalize_icao(airport_icao) in SERVED_AIRPORTS


def flight_mode(destination_icao: str | None, airline_icao: str | None = None) -> str:
    """'normal' for a served destination, 'ferry' for an unserved one (empty flight)."""
    return "normal" if is_served(destination_icao, airline_icao) else "ferry"
