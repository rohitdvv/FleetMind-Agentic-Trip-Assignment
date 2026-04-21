"""Generate synthetic drivers, historical trips, and a few pending demo trips.

Run once: `python seed_data.py`. Idempotent — drops fleetmind.db first.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from faker import Faker

import db

fake = Faker()
Faker.seed(42)
random.seed(42)

# NYC bounding box per spec
LAT_RANGE = (40.70, 40.85)
LNG_RANGE = (-74.02, -73.93)

ALL_SKILLS = ["hazmat", "night_shift", "airport_certified", "long_haul", "passenger_van", "refrigerated"]
TRIP_TYPES = ["standard", "airport", "hazmat", "long_haul"]
STATUSES = ["available", "available", "available", "available", "busy", "off_duty"]  # weighted toward available


def _random_skills() -> list[str]:
    """Each driver gets 1-4 skills, drawn so airport/night_shift skew common."""
    base = random.sample(ALL_SKILLS, k=random.randint(1, 4))
    if random.random() < 0.3 and "airport_certified" not in base:
        base.append("airport_certified")
    return sorted(set(base))


def _make_driver(i: int) -> dict:
    return {
        "id": f"D-{i:03d}",
        "name": fake.name(),
        "lat": round(random.uniform(*LAT_RANGE), 5),
        "lng": round(random.uniform(*LNG_RANGE), 5),
        "skills": _random_skills(),
        "rating": round(random.uniform(3.5, 5.0), 2),
        # Deliberately uneven workload: some drivers heavily booked, some light.
        "trips_this_week": random.randint(2, 28),
        "hours_this_week": round(random.uniform(10.0, 55.0), 1),
        "status": random.choice(STATUSES),
        "total_trips": random.randint(50, 1200),
    }


def _make_historical_trip(i: int, driver_id: str, trip_type: str, driver_rating: float) -> dict:
    completed = datetime.now(timezone.utc) - timedelta(days=random.randint(1, 90))
    # Historical ratings jitter around the driver's baseline so high-rated
    # drivers look consistently good and low-rated drivers look variable.
    noise = random.uniform(-0.4, 0.4)
    rating = max(2.5, min(5.0, driver_rating + noise))
    return {
        "id": f"HT-{i:04d}",
        "driver_id": driver_id,
        "trip_type": trip_type,
        "rating": round(rating, 2),
        "completed_at": completed.isoformat(),
    }


def _driver_history_spread(driver: dict) -> list[tuple[str, int]]:
    """For this driver, decide how many trips of each type they've done historically.

    Skill-aware: a driver with `airport_certified` has more airport trips; a
    `hazmat` driver has a few hazmat jobs; everyone does some standard trips.
    """
    spread: dict[str, int] = {t: 0 for t in TRIP_TYPES}
    spread["standard"] = random.randint(3, 7)
    if "airport_certified" in driver["skills"]:
        spread["airport"] = random.randint(2, 5)
    else:
        spread["airport"] = random.randint(0, 1)
    if "hazmat" in driver["skills"]:
        spread["hazmat"] = random.randint(1, 3)
    if "long_haul" in driver["skills"]:
        spread["long_haul"] = random.randint(1, 3)
    return [(t, n) for t, n in spread.items() if n > 0]


def _demo_trips() -> list[dict]:
    """Three pending trips designed to make the demo flow shine."""
    now = datetime.now(timezone.utc)
    return [
        {
            "id": "T-001",
            "pickup_lat": 40.7589, "pickup_lng": -73.9851,
            "dropoff_lat": 40.6413, "dropoff_lng": -73.7781,  # JFK
            "pickup_address": "Times Square, Manhattan",
            "dropoff_address": "JFK Airport, Terminal 4",
            "required_skills": ["airport_certified", "night_shift"],
            "requested_time": (now + timedelta(hours=3)).replace(hour=23, minute=15).isoformat(),
            "trip_type": "airport",
            "status": "pending",
        },
        {
            "id": "T-002",
            "pickup_lat": 40.7484, "pickup_lng": -73.9857,
            "dropoff_lat": 40.8075, "dropoff_lng": -73.9626,
            "pickup_address": "Empire State Building",
            "dropoff_address": "Columbia University",
            "required_skills": [],
            "requested_time": (now + timedelta(hours=1)).isoformat(),
            "trip_type": "standard",
            "status": "pending",
        },
        {
            "id": "T-003",
            "pickup_lat": 40.7282, "pickup_lng": -74.0776,
            "dropoff_lat": 40.7831, "dropoff_lng": -73.9712,
            "pickup_address": "Jersey City Industrial Park",
            "dropoff_address": "Upper West Side Chemical Lab",
            "required_skills": ["hazmat"],
            "requested_time": (now + timedelta(hours=2)).isoformat(),
            "trip_type": "hazmat",
            "status": "pending",
        },
    ]


def main() -> None:
    db.reset_db()

    drivers = [_make_driver(i) for i in range(1, 26)]
    db.insert_drivers(drivers)

    historical: list[dict] = []
    counter = 1
    for d in drivers:
        for trip_type, n in _driver_history_spread(d):
            for _ in range(n):
                historical.append(_make_historical_trip(counter, d["id"], trip_type, d["rating"]))
                counter += 1
    db.insert_historical_trips(historical)

    for trip in _demo_trips():
        db.insert_trip(trip)

    print(f"Seeded {len(drivers)} drivers, {len(historical)} historical trips, 3 pending trips.")
    print(f"DB at: {db.DB_PATH}")


if __name__ == "__main__":
    main()
