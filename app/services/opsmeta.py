"""Dispatch-only keys carried inside ``flight.simbrief_params_json``.

The SimBrief form-parameter JSON is synced through Supabase unchanged, so two small
Dispatch-only keys ride along without a schema change:

``_ofp_plan``  compact navlog snapshot of the SimBrief OFP (live ETA / top-of-descent forecast)
``_turn_min``  per-flight minimum turnaround override (minutes) after this flight

Neither key is ever sent to SimBrief's prefill form (``build_prefill_url`` only reads the
allow-listed form keys), and neither counts as a release-material change.
"""
from __future__ import annotations

import json

PLAN_KEY = "_ofp_plan"
TURN_KEY = "_turn_min"
CANCELLED_KEY = "_cancelled"
FULL_STOP_KEY = "_full_stop"
TURNAROUND_KEY = "_turnaround"
EARLY_TURN_KEY = "_early_turn"
DELAY_REASON_KEY = "_delay_reason"
# Cloud sync of the owner's GSX deboarding state (the shared flights table has no
# deboarding columns, so the flags travel inside the synced simbrief_params_json).
DEBOARDING_REQ_KEY = "_deboarding_required"
DEBOARDING_DONE_KEY = "_deboarding_done_utc"
SPECIAL_KEYS = (
    PLAN_KEY, TURN_KEY, CANCELLED_KEY, FULL_STOP_KEY, TURNAROUND_KEY, EARLY_TURN_KEY,
    DELAY_REASON_KEY, DEBOARDING_REQ_KEY, DEBOARDING_DONE_KEY,
)
MAX_TURN_MIN = 7 * 24 * 60   # one week of ground time
MAX_DELAY_REASON_CHARS = 120


def parse_params(raw) -> dict:
    """Accept a params dict, a JSON string or None and always return a dict."""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def plan_from_params(params) -> dict | None:
    """The stored OFP plan (compact fixes list) or None."""
    data = parse_params(params)
    raw = data.get(PLAN_KEY)
    plan = raw
    if isinstance(raw, str):
        try:
            plan = json.loads(raw)
        except ValueError:
            return None
    if isinstance(plan, dict) and isinstance(plan.get("fixes"), list) and len(plan["fixes"]) >= 2:
        return plan
    return None


def turn_override_from_params(params) -> int | None:
    """Per-flight minimum turnaround override in minutes (1 .. 7 days) or None."""
    data = parse_params(params)
    raw = data.get(TURN_KEY)
    if raw in (None, ""):
        return None
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if 1 <= value <= MAX_TURN_MIN else None


def params_with_plan(params, plan: dict | None) -> dict:
    out = parse_params(params)
    if plan:
        out[PLAN_KEY] = json.dumps(plan, separators=(",", ":"), ensure_ascii=True)
    else:
        out.pop(PLAN_KEY, None)
    return out


def is_cancelled(params) -> bool:
    """A flight cancelled by its pilot stays on file (shown in red) but is out of the chain."""
    data = parse_params(params)
    return str(data.get(CANCELLED_KEY) or "").strip().lower() in ("1", "true", "yes", "on")


def params_with_cancelled(params, cancelled: bool) -> dict:
    out = parse_params(params)
    if cancelled:
        out[CANCELLED_KEY] = "1"
    else:
        out.pop(CANCELLED_KEY, None)
    return out


def is_full_stop(params) -> bool:
    data = parse_params(params)
    return str(data.get(FULL_STOP_KEY) or "").strip().lower() in ("1", "true", "yes", "on")


def is_turnaround_planned(params) -> bool:
    data = parse_params(params)
    return str(data.get(TURNAROUND_KEY) or "").strip().lower() in ("1", "true", "yes", "on")


def is_early_turn_override(params) -> bool:
    """Pilot confirmed a fast departure below the normal minimum turnaround."""
    data = parse_params(params)
    return str(data.get(EARLY_TURN_KEY) or "").strip().lower() in ("1", "true", "yes", "on")


def params_with_early_turn(params, allow: bool) -> dict:
    out = parse_params(params)
    if allow:
        out[EARLY_TURN_KEY] = "1"
    else:
        out.pop(EARLY_TURN_KEY, None)
    return out


def params_with_turnaround_choice(params, *, full_stop: bool | None = None, turnaround: bool | None = None) -> dict:
    out = parse_params(params)
    if full_stop is True:
        out[FULL_STOP_KEY] = "1"
        out.pop(TURNAROUND_KEY, None)
    elif full_stop is False:
        out.pop(FULL_STOP_KEY, None)
    if turnaround is True:
        out[TURNAROUND_KEY] = "1"
        out.pop(FULL_STOP_KEY, None)
    elif turnaround is False:
        out.pop(TURNAROUND_KEY, None)
    return out


def delay_reason_from_params(params) -> str | None:
    """Pilot-selected reason shown on delayed/late flights and phone notifications."""
    data = parse_params(params)
    text = " ".join(str(data.get(DELAY_REASON_KEY) or "").split())
    return text[:MAX_DELAY_REASON_CHARS] if text else None


def params_with_delay_reason(params, reason) -> dict:
    out = parse_params(params)
    text = " ".join(str(reason or "").split())
    if not text:
        out.pop(DELAY_REASON_KEY, None)
        return out
    if len(text) > MAX_DELAY_REASON_CHARS:
        raise ValueError(f"Delay reason must be at most {MAX_DELAY_REASON_CHARS} characters.")
    out[DELAY_REASON_KEY] = text
    return out


def params_with_turn(params, minutes: int | None) -> dict:
    out = parse_params(params)
    if minutes is None:
        out.pop(TURN_KEY, None)
        return out
    value = int(minutes)
    if not 1 <= value <= MAX_TURN_MIN:
        raise ValueError("Ground time must be between 1 minute and 7 days (10080 minutes).")
    out[TURN_KEY] = str(value)
    return out
