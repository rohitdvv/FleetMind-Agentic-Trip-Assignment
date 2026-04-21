"""The 5 agent tools. Each returns a JSON-serializable dict.

These are intentionally small, deterministic functions so the agent's reasoning
trace stays grounded in real numbers from the DB.
"""
from __future__ import annotations

import math
import statistics
from typing import Any

import db


def _haversine_miles(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    R = 3958.8  # earth radius, miles
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * R * math.asin(math.sqrt(a)), 2)


def check_driver_availability(driver_id: str) -> dict[str, Any]:
    d = db.get_driver(driver_id)
    if not d:
        return {"driver_id": driver_id, "found": False}
    return {"driver_id": driver_id, "status": d["status"], "available": d["status"] == "available"}


def calculate_distance(driver_id: str, trip_id: str) -> dict[str, Any]:
    d = db.get_driver(driver_id)
    t = db.get_trip(trip_id)
    if not d or not t:
        return {"driver_id": driver_id, "trip_id": trip_id, "found": False}
    miles = _haversine_miles(d["lat"], d["lng"], t["pickup_lat"], t["pickup_lng"])
    eta_min = round(miles / 0.4, 1)  # ~24 mph average city speed
    return {"driver_id": driver_id, "trip_id": trip_id, "miles": miles, "eta_minutes": eta_min}


def get_driver_workload(driver_id: str) -> dict[str, Any]:
    d = db.get_driver(driver_id)
    if not d:
        return {"driver_id": driver_id, "found": False}
    return {
        "driver_id": driver_id,
        "trips_this_week": d["trips_this_week"],
        "hours_this_week": d["hours_this_week"],
        "total_trips": d["total_trips"],
    }


def query_historical_performance(driver_id: str, trip_type: str) -> dict[str, Any]:
    history = db.driver_history(driver_id, trip_type=trip_type)
    if not history:
        return {
            "driver_id": driver_id,
            "trip_type": trip_type,
            "trips_completed": 0,
            "avg_rating": None,
            "note": "No prior trips of this type.",
        }
    ratings = [h["rating"] for h in history]
    return {
        "driver_id": driver_id,
        "trip_type": trip_type,
        "trips_completed": len(history),
        "avg_rating": round(statistics.mean(ratings), 2),
        "min_rating": min(ratings),
        "max_rating": max(ratings),
    }


def check_fairness_impact(driver_id: str) -> dict[str, Any]:
    """How would assigning this driver shift fleet-wide workload variance?"""
    drivers = db.list_drivers()
    if not drivers:
        return {"driver_id": driver_id, "found": False}
    hours = [d["hours_this_week"] for d in drivers]
    current_var = round(statistics.pvariance(hours), 2)

    target = next((d for d in drivers if d["id"] == driver_id), None)
    if not target:
        return {"driver_id": driver_id, "found": False}

    # Simulate assigning a 1.5-hour trip
    hours_after = [
        d["hours_this_week"] + (1.5 if d["id"] == driver_id else 0)
        for d in drivers
    ]
    new_var = round(statistics.pvariance(hours_after), 2)
    delta = round(new_var - current_var, 2)
    pct = round((delta / current_var) * 100, 1) if current_var else 0.0

    avg = round(statistics.mean(hours), 2)
    rel = "below" if target["hours_this_week"] < avg else "above"
    return {
        "driver_id": driver_id,
        "driver_hours": target["hours_this_week"],
        "fleet_avg_hours": avg,
        "driver_relative_to_avg": rel,
        "variance_before": current_var,
        "variance_after": new_var,
        "variance_delta": delta,
        "variance_change_pct": pct,
    }


# OpenAI function-calling schema for the agent loop.
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "check_driver_availability",
            "description": "Check whether a specific driver is currently available, busy, or off-duty.",
            "parameters": {
                "type": "object",
                "properties": {"driver_id": {"type": "string", "description": "e.g. D-007"}},
                "required": ["driver_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate_distance",
            "description": "Compute straight-line miles and estimated minutes from a driver's current location to a trip's pickup point.",
            "parameters": {
                "type": "object",
                "properties": {
                    "driver_id": {"type": "string"},
                    "trip_id": {"type": "string"},
                },
                "required": ["driver_id", "trip_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_driver_workload",
            "description": "Return the driver's trips and hours logged this week, plus lifetime trip count.",
            "parameters": {
                "type": "object",
                "properties": {"driver_id": {"type": "string"}},
                "required": ["driver_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_historical_performance",
            "description": "Return how the driver has performed historically on trips of the given type (count, avg rating).",
            "parameters": {
                "type": "object",
                "properties": {
                    "driver_id": {"type": "string"},
                    "trip_type": {"type": "string", "description": "standard | airport | hazmat | long_haul"},
                },
                "required": ["driver_id", "trip_type"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_fairness_impact",
            "description": "Show how assigning this driver would change fleet-wide workload variance (lower = fairer).",
            "parameters": {
                "type": "object",
                "properties": {"driver_id": {"type": "string"}},
                "required": ["driver_id"],
            },
        },
    },
]


TOOL_REGISTRY = {
    "check_driver_availability": check_driver_availability,
    "calculate_distance": calculate_distance,
    "get_driver_workload": get_driver_workload,
    "query_historical_performance": query_historical_performance,
    "check_fairness_impact": check_fairness_impact,
}


def dispatch(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    fn = TOOL_REGISTRY.get(name)
    if not fn:
        return {"error": f"unknown tool: {name}"}
    return fn(**arguments)
