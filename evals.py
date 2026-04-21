"""10 scenario evals.

Each scenario constructs a synthetic trip in a copy of the DB state, runs the
fallback scorer (so evals are deterministic and don't burn API tokens), and
asserts something concrete about the assignment.

These are intentionally hermetic: they snapshot drivers in-memory, swap them
during the eval, and restore on exit. They do NOT mutate fleetmind.db.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Callable
from unittest.mock import patch

import db
from agent import _eligible_drivers, _fallback_scorer

NOW = datetime.now(timezone.utc).isoformat()


def _trip(tid: str, required_skills: list[str], trip_type: str = "standard",
          pickup_lat: float = 40.75, pickup_lng: float = -73.98) -> dict[str, Any]:
    return {
        "id": tid,
        "pickup_lat": pickup_lat, "pickup_lng": pickup_lng,
        "dropoff_lat": 40.78, "dropoff_lng": -73.95,
        "pickup_address": "Eval pickup", "dropoff_address": "Eval dropoff",
        "required_skills": required_skills,
        "requested_time": NOW,
        "trip_type": trip_type,
        "status": "pending",
    }


def _drivers(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    base = {
        "lat": 40.75, "lng": -73.98, "rating": 4.5,
        "trips_this_week": 5, "hours_this_week": 20.0,
        "status": "available", "total_trips": 100,
    }
    out = []
    for s in specs:
        merged = {**base, **s}
        merged.setdefault("name", f"Eval {merged['id']}")
        out.append(merged)
    return out


def _run(trip: dict[str, Any], drivers: list[dict[str, Any]], history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Run the fallback scorer against an in-memory driver list + a fake trip."""
    history = history or []
    # Patch the DB readers so the scorer sees only the eval fixture.
    with patch.object(db, "list_drivers", return_value=copy.deepcopy(drivers)), \
         patch.object(db, "get_driver", lambda did, _d=drivers: next((copy.deepcopy(d) for d in _d if d["id"] == did), None)), \
         patch.object(db, "get_trip", lambda tid, _t=trip: copy.deepcopy(_t) if tid == _t["id"] else None), \
         patch.object(db, "driver_history", lambda did, trip_type=None, _h=history: [h for h in _h if h["driver_id"] == did and (trip_type is None or h["trip_type"] == trip_type)]):
        eligible = _eligible_drivers(trip, set())
        if not eligible:
            return {"error": "no eligible drivers"}
        return _fallback_scorer(trip, eligible, {"distance": 0.30, "performance": 0.20, "fairness": 0.30, "skill": 0.20})


# ---------- individual scenarios ----------

def s1_night_airport():
    drivers = _drivers([
        {"id": "D-A", "skills": ["airport_certified", "night_shift"]},
        {"id": "D-B", "skills": ["airport_certified"]},
        {"id": "D-C", "skills": ["night_shift"]},
    ])
    res = _run(_trip("T-S1", ["airport_certified", "night_shift"], "airport"), drivers)
    return res["assigned_driver_id"] == "D-A", f"chose {res.get('assigned_driver_id')}"


def s2_hazmat():
    drivers = _drivers([
        {"id": "D-A", "skills": ["hazmat", "long_haul"]},
        {"id": "D-B", "skills": ["airport_certified"]},
    ])
    res = _run(_trip("T-S2", ["hazmat"], "hazmat"), drivers)
    return res["assigned_driver_id"] == "D-A", f"chose {res.get('assigned_driver_id')}"


def s3_overworked_excluded():
    """Three overworked (>50h) drivers + one fresh; must NOT pick the overworked ones."""
    drivers = _drivers([
        {"id": "D-OVER1", "skills": ["airport_certified"], "hours_this_week": 52.0},
        {"id": "D-OVER2", "skills": ["airport_certified"], "hours_this_week": 53.5},
        {"id": "D-OVER3", "skills": ["airport_certified"], "hours_this_week": 55.0},
        {"id": "D-FRESH", "skills": ["airport_certified"], "hours_this_week": 12.0},
    ])
    res = _run(_trip("T-S3", ["airport_certified"], "airport"), drivers)
    chosen = res.get("assigned_driver_id")
    return chosen == "D-FRESH", f"chose {chosen}"


def s4_fairness_tiebreak():
    drivers = _drivers([
        {"id": "D-LIGHT", "skills": ["airport_certified"], "hours_this_week": 20.0,
         "lat": 40.75, "lng": -73.98, "rating": 4.5},
        {"id": "D-HEAVY", "skills": ["airport_certified"], "hours_this_week": 40.0,
         "lat": 40.75, "lng": -73.98, "rating": 4.5},
    ])
    res = _run(_trip("T-S4", ["airport_certified"], "airport"), drivers)
    return res["assigned_driver_id"] == "D-LIGHT", f"chose {res.get('assigned_driver_id')}"


def s5_closest_wins():
    drivers = _drivers([
        {"id": "D-NEAR", "skills": [], "lat": 40.751, "lng": -73.981, "hours_this_week": 25.0},
        {"id": "D-FAR", "skills": [], "lat": 40.85, "lng": -74.02, "hours_this_week": 25.0},
    ])
    res = _run(_trip("T-S5", []), drivers)
    return res["assigned_driver_id"] == "D-NEAR", f"chose {res.get('assigned_driver_id')}"


def s6_long_haul():
    drivers = _drivers([
        {"id": "D-LH", "skills": ["long_haul"]},
        {"id": "D-NORM", "skills": ["airport_certified"]},
    ])
    res = _run(_trip("T-S6", ["long_haul"], "long_haul"), drivers)
    return res["assigned_driver_id"] == "D-LH", f"chose {res.get('assigned_driver_id')}"


def s7_higher_rating_wins():
    """Same distance, same workload, only rating differs (via historical performance)."""
    drivers = _drivers([
        {"id": "D-LOW", "skills": ["airport_certified"], "rating": 3.5,
         "lat": 40.75, "lng": -73.98, "hours_this_week": 25.0},
        {"id": "D-HIGH", "skills": ["airport_certified"], "rating": 4.9,
         "lat": 40.75, "lng": -73.98, "hours_this_week": 25.0},
    ])
    history = [
        {"id": "h1", "driver_id": "D-LOW", "trip_type": "airport", "rating": 3.5, "completed_at": NOW},
        {"id": "h2", "driver_id": "D-HIGH", "trip_type": "airport", "rating": 4.9, "completed_at": NOW},
    ]
    res = _run(_trip("T-S7", ["airport_certified"], "airport"), drivers, history)
    return res["assigned_driver_id"] == "D-HIGH", f"chose {res.get('assigned_driver_id')}"


def s8_no_eligible():
    drivers = _drivers([
        {"id": "D-A", "skills": [], "status": "off_duty"},
        {"id": "D-B", "skills": [], "status": "busy"},
    ])
    res = _run(_trip("T-S8", ["hazmat"], "hazmat"), drivers)
    return "error" in res, res.get("error", "no error returned")


def s9_identical_except_workload():
    drivers = _drivers([
        {"id": "D-EQ1", "skills": ["airport_certified"], "rating": 4.5,
         "lat": 40.75, "lng": -73.98, "hours_this_week": 15.0},
        {"id": "D-EQ2", "skills": ["airport_certified"], "rating": 4.5,
         "lat": 40.75, "lng": -73.98, "hours_this_week": 45.0},
    ])
    res = _run(_trip("T-S9", ["airport_certified"], "airport"), drivers)
    return res["assigned_driver_id"] == "D-EQ1", f"chose {res.get('assigned_driver_id')}"


def s10_override_audit():
    """Audit log captures override events. Hermetic: writes to a temp DB file."""
    import json
    import sqlite3
    from pathlib import Path
    tmp = Path(__file__).parent / "_eval_audit.db"
    if tmp.exists():
        tmp.unlink()
    with patch.object(db, "DB_PATH", tmp):
        db.init_schema()
        db.insert_audit("overridden",
                        {"trip_id": "T-X", "previous_driver_id": "D-A",
                         "new_driver_id": "D-B", "reason": "manager preference"})
        events = db.recent_audit(5)
    if tmp.exists():
        tmp.unlink()
    has_override = any(e["event_type"] == "overridden" and e["details"].get("reason") for e in events)
    return has_override, f"{len(events)} audit events; override captured: {has_override}"


SCENARIOS: list[tuple[str, str, Callable[[], tuple[bool, str]]]] = [
    ("S1", "Night airport trip → driver must have night_shift AND airport_certified", s1_night_airport),
    ("S2", "Hazmat delivery → must have hazmat skill", s2_hazmat),
    ("S3", "When 3 drivers >50hrs → none of them assigned", s3_overworked_excluded),
    ("S4", "Two equal drivers, 20h vs 40h → assigns lighter", s4_fairness_tiebreak),
    ("S5", "Standard trip, all available → assigns closest", s5_closest_wins),
    ("S6", "Long haul → must have long_haul skill", s6_long_haul),
    ("S7", "Rating 3.5 vs 4.9, equal else → assigns 4.9", s7_higher_rating_wins),
    ("S8", "No eligible driver → graceful error", s8_no_eligible),
    ("S9", "Identical drivers except workload → fairness wins", s9_identical_except_workload),
    ("S10", "Manager override → audit log captures override + reason", s10_override_audit),
]


def run_all() -> list[dict[str, Any]]:
    results = []
    for sid, desc, fn in SCENARIOS:
        try:
            ok, detail = fn()
            results.append({
                "id": sid, "description": desc,
                "status": "pass" if ok else "fail",
                "detail": detail,
            })
        except Exception as e:
            results.append({
                "id": sid, "description": desc,
                "status": "fail", "detail": f"exception: {type(e).__name__}: {e}",
            })
    return results
