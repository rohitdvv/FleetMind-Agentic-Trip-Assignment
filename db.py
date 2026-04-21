"""SQLite schema, connection helper, and query primitives for FleetMind."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

DB_PATH = Path(__file__).parent / "fleetmind.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS drivers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    skills TEXT NOT NULL,             -- JSON array
    rating REAL NOT NULL,
    trips_this_week INTEGER NOT NULL,
    hours_this_week REAL NOT NULL,
    status TEXT NOT NULL,             -- available | busy | off_duty
    total_trips INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS trips (
    id TEXT PRIMARY KEY,
    pickup_lat REAL NOT NULL,
    pickup_lng REAL NOT NULL,
    dropoff_lat REAL NOT NULL,
    dropoff_lng REAL NOT NULL,
    pickup_address TEXT NOT NULL,
    dropoff_address TEXT NOT NULL,
    required_skills TEXT NOT NULL,    -- JSON array
    requested_time TEXT NOT NULL,     -- ISO timestamp
    trip_type TEXT NOT NULL,
    status TEXT NOT NULL              -- pending | assigned | completed
);

CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trip_id TEXT NOT NULL,
    driver_id TEXT NOT NULL,
    assigned_at TEXT NOT NULL,
    reasoning_trace TEXT NOT NULL,    -- JSON list of trace steps
    explanation TEXT NOT NULL,
    score_breakdown TEXT NOT NULL,    -- JSON {distance, fairness, performance, skill}
    FOREIGN KEY (trip_id) REFERENCES trips(id),
    FOREIGN KEY (driver_id) REFERENCES drivers(id)
);

CREATE TABLE IF NOT EXISTS historical_trips (
    id TEXT PRIMARY KEY,
    driver_id TEXT NOT NULL,
    trip_type TEXT NOT NULL,
    rating REAL NOT NULL,
    completed_at TEXT NOT NULL,
    FOREIGN KEY (driver_id) REFERENCES drivers(id)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    assignment_id INTEGER,
    event_type TEXT NOT NULL,         -- assigned | overridden | queried | counterfactual
    details TEXT NOT NULL,            -- JSON
    timestamp TEXT NOT NULL,
    FOREIGN KEY (assignment_id) REFERENCES assignments(id)
);
"""


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_schema() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)


def reset_db() -> None:
    if DB_PATH.exists():
        DB_PATH.unlink()
    init_schema()


# ---------- row helpers ----------

def _row_to_driver(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["skills"] = json.loads(d["skills"])
    return d


def _row_to_trip(row: sqlite3.Row) -> dict[str, Any]:
    t = dict(row)
    t["required_skills"] = json.loads(t["required_skills"])
    return t


def _row_to_assignment(row: sqlite3.Row) -> dict[str, Any]:
    a = dict(row)
    a["reasoning_trace"] = json.loads(a["reasoning_trace"])
    a["score_breakdown"] = json.loads(a["score_breakdown"])
    return a


# ---------- driver queries ----------

def list_drivers() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM drivers ORDER BY id").fetchall()
        return [_row_to_driver(r) for r in rows]


def get_driver(driver_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM drivers WHERE id = ?", (driver_id,)).fetchone()
        return _row_to_driver(row) if row else None


def insert_drivers(drivers: Iterable[dict[str, Any]]) -> None:
    with connect() as conn:
        conn.executemany(
            """INSERT INTO drivers (id, name, lat, lng, skills, rating,
                                    trips_this_week, hours_this_week, status, total_trips)
               VALUES (:id, :name, :lat, :lng, :skills, :rating,
                       :trips_this_week, :hours_this_week, :status, :total_trips)""",
            [{**d, "skills": json.dumps(d["skills"])} for d in drivers],
        )


# ---------- trip queries ----------

def list_trips(status: str | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if status:
            rows = conn.execute("SELECT * FROM trips WHERE status = ? ORDER BY requested_time", (status,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM trips ORDER BY requested_time").fetchall()
        return [_row_to_trip(r) for r in rows]


def get_trip(trip_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
        return _row_to_trip(row) if row else None


def insert_trip(trip: dict[str, Any]) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO trips (id, pickup_lat, pickup_lng, dropoff_lat, dropoff_lng,
                                  pickup_address, dropoff_address, required_skills,
                                  requested_time, trip_type, status)
               VALUES (:id, :pickup_lat, :pickup_lng, :dropoff_lat, :dropoff_lng,
                       :pickup_address, :dropoff_address, :required_skills,
                       :requested_time, :trip_type, :status)""",
            {**trip, "required_skills": json.dumps(trip["required_skills"])},
        )


def update_trip_status(trip_id: str, status: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE trips SET status = ? WHERE id = ?", (status, trip_id))


# ---------- assignment queries ----------

def insert_assignment(a: dict[str, Any]) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO assignments (trip_id, driver_id, assigned_at,
                                        reasoning_trace, explanation, score_breakdown)
               VALUES (:trip_id, :driver_id, :assigned_at,
                       :reasoning_trace, :explanation, :score_breakdown)""",
            {
                **a,
                "reasoning_trace": json.dumps(a["reasoning_trace"]),
                "score_breakdown": json.dumps(a["score_breakdown"]),
            },
        )
        return cur.lastrowid


def get_assignment_for_trip(trip_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM assignments WHERE trip_id = ? ORDER BY id DESC LIMIT 1",
            (trip_id,),
        ).fetchone()
        return _row_to_assignment(row) if row else None


def bump_driver_after_assignment(driver_id: str, trip_hours: float = 1.5) -> None:
    """Increment workload counters for the assigned driver."""
    with connect() as conn:
        conn.execute(
            """UPDATE drivers
               SET trips_this_week = trips_this_week + 1,
                   hours_this_week = hours_this_week + ?,
                   total_trips = total_trips + 1
               WHERE id = ?""",
            (trip_hours, driver_id),
        )


# ---------- historical & audit ----------

def insert_historical_trips(rows: Iterable[dict[str, Any]]) -> None:
    with connect() as conn:
        conn.executemany(
            """INSERT INTO historical_trips (id, driver_id, trip_type, rating, completed_at)
               VALUES (:id, :driver_id, :trip_type, :rating, :completed_at)""",
            list(rows),
        )


def driver_history(driver_id: str, trip_type: str | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if trip_type:
            rows = conn.execute(
                "SELECT * FROM historical_trips WHERE driver_id = ? AND trip_type = ?",
                (driver_id, trip_type),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM historical_trips WHERE driver_id = ?", (driver_id,)
            ).fetchall()
        return [dict(r) for r in rows]


def insert_audit(event_type: str, details: dict[str, Any], assignment_id: int | None = None) -> None:
    from datetime import datetime, timezone
    with connect() as conn:
        conn.execute(
            """INSERT INTO audit_log (assignment_id, event_type, details, timestamp)
               VALUES (?, ?, ?, ?)""",
            (assignment_id, event_type, json.dumps(details), datetime.now(timezone.utc).isoformat()),
        )


def recent_audit(limit: int = 20) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["details"] = json.loads(d["details"])
            out.append(d)
        return out
