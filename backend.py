"""FastAPI backend for FleetMind. All endpoints declared; agent calls are stubbed
until the agentic loop lands in milestone 3.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

import agent
import db
import evals
import llm

app = FastAPI(title="FleetMind", version="0.1.0")


@app.on_event("startup")
def _ensure_schema() -> None:
    db.init_schema()


# ---------- request models ----------

class TripRequest(BaseModel):
    pickup_lat: float
    pickup_lng: float
    dropoff_lat: float
    dropoff_lng: float
    pickup_address: str
    dropoff_address: str
    required_skills: list[str] = Field(default_factory=list)
    requested_time: str
    trip_type: str = "standard"


class CounterfactualRequest(BaseModel):
    scenario_type: str  # exclude_driver | reweight | change_time | custom
    params: dict[str, Any] = Field(default_factory=dict)


class NLQuery(BaseModel):
    question: str


class OverrideRequest(BaseModel):
    new_driver_id: str
    reason: str


# ---------- routes ----------

@app.get("/")
def root():
    return {"service": "FleetMind", "status": "ok"}


@app.post("/trips/request")
def request_trip(req: TripRequest):
    trip_id = f"T-{uuid.uuid4().hex[:6].upper()}"
    db.insert_trip({"id": trip_id, "status": "pending", **req.model_dump()})

    result = agent.assign_trip(trip_id)
    if "error" in result:
        db.insert_audit("assignment_failed", {"trip_id": trip_id, "error": result["error"]})
        raise HTTPException(status_code=409, detail=result)

    assignment_id = db.insert_assignment({
        "trip_id": trip_id,
        "driver_id": result["assigned_driver_id"],
        "assigned_at": result["assigned_at"],
        "reasoning_trace": result["reasoning_trace"],
        "explanation": result["explanation"],
        "score_breakdown": result["score_breakdown"],
    })
    db.update_trip_status(trip_id, "assigned")
    db.bump_driver_after_assignment(result["assigned_driver_id"])
    db.insert_audit("assigned", {"trip_id": trip_id, "driver_id": result["assigned_driver_id"]}, assignment_id)
    return {"trip_id": trip_id, "assignment_id": assignment_id, **result}


@app.get("/trips")
def list_trips(status: str | None = None):
    return {"trips": db.list_trips(status=status)}


@app.get("/trips/{trip_id}")
def get_trip(trip_id: str):
    trip = db.get_trip(trip_id)
    if not trip:
        raise HTTPException(404, "trip not found")
    assignment = db.get_assignment_for_trip(trip_id)
    return {"trip": trip, "assignment": assignment}


@app.post("/trips/{trip_id}/assign")
def assign_existing(trip_id: str):
    """Run the agent against an already-pending trip (e.g. one of the seeded demos)."""
    trip = db.get_trip(trip_id)
    if not trip:
        raise HTTPException(404, "trip not found")
    if trip["status"] == "assigned":
        existing = db.get_assignment_for_trip(trip_id)
        return {"trip_id": trip_id, "already_assigned": True, "assignment": existing}

    result = agent.assign_trip(trip_id)
    if "error" in result:
        raise HTTPException(409, result)
    assignment_id = db.insert_assignment({
        "trip_id": trip_id,
        "driver_id": result["assigned_driver_id"],
        "assigned_at": result["assigned_at"],
        "reasoning_trace": result["reasoning_trace"],
        "explanation": result["explanation"],
        "score_breakdown": result["score_breakdown"],
    })
    db.update_trip_status(trip_id, "assigned")
    db.bump_driver_after_assignment(result["assigned_driver_id"])
    db.insert_audit("assigned", {"trip_id": trip_id, "driver_id": result["assigned_driver_id"]}, assignment_id)
    return {"trip_id": trip_id, "assignment_id": assignment_id, **result}


@app.post("/trips/{trip_id}/counterfactual")
def counterfactual(trip_id: str, req: CounterfactualRequest):
    trip = db.get_trip(trip_id)
    if not trip:
        raise HTTPException(404, "trip not found")
    result = agent.counterfactual(trip_id, req.scenario_type, req.params)
    db.insert_audit("counterfactual", {"trip_id": trip_id, "scenario": req.scenario_type, "params": req.params})
    return result


@app.post("/trips/{trip_id}/override")
def override(trip_id: str, req: OverrideRequest):
    trip = db.get_trip(trip_id)
    if not trip:
        raise HTTPException(404, "trip not found")
    existing = db.get_assignment_for_trip(trip_id)
    db.insert_audit(
        "overridden",
        {
            "trip_id": trip_id,
            "previous_driver_id": existing["driver_id"] if existing else None,
            "new_driver_id": req.new_driver_id,
            "reason": req.reason,
        },
        existing["id"] if existing else None,
    )
    return {"trip_id": trip_id, "new_driver_id": req.new_driver_id, "logged": True}


@app.get("/drivers")
def list_drivers():
    return {"drivers": db.list_drivers()}


@app.get("/drivers/{driver_id}")
def get_driver(driver_id: str):
    d = db.get_driver(driver_id)
    if not d:
        raise HTTPException(404, "driver not found")
    return d


NL_QUERY_PROMPT = """You convert a fleet manager's natural-language question into a single SQLite SELECT statement.

Schema:
  drivers(id, name, lat, lng, skills_json, rating, trips_this_week, hours_this_week, status, total_trips)
  trips(id, pickup_address, dropoff_address, required_skills_json, requested_time, trip_type, status)
  assignments(id, trip_id, driver_id, assigned_at, explanation)
  historical_trips(id, driver_id, trip_type, rating, completed_at)
  audit_log(id, event_type, details_json, timestamp)

Rules:
- Output a SINGLE valid SQLite SELECT statement and nothing else (no prose, no markdown).
- Never write to the database. Only SELECT.
- Use LIMIT 50 unless the user asks for a count or aggregation.
- The skills column is named `skills` in the actual table; use `skills LIKE '%skill_name%'` to match.

Question: {question}
SQL:"""

NL_SUMMARY_PROMPT = """The fleet manager asked: "{question}"
The query returned these rows (JSON):
{rows}

Write 2 sentences answering the question in plain English. If rows are empty, say so."""


@app.post("/query")
def nl_query(q: NLQuery):
    db.insert_audit("queried", {"question": q.question})
    if not llm.have_client():
        return {"question": q.question, "answer": "[LLM unavailable — no OPENAI_API_KEY]", "rows": [], "sql": None}

    sql = llm.text(NL_QUERY_PROMPT.format(question=q.question), temperature=0.0, max_tokens=300).strip()
    # Strip any markdown fencing / trailing semicolons.
    if sql.startswith("```"):
        sql = sql.strip("`")
        if sql.lower().startswith("sql"):
            sql = sql[3:]
    sql = sql.strip().rstrip(";")

    if not sql.lower().lstrip().startswith("select"):
        return {"question": q.question, "answer": "Refused: only SELECT queries are allowed.", "rows": [], "sql": sql}

    try:
        with db.connect() as conn:
            cur = conn.execute(sql)
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchmany(50)]
    except Exception as e:
        return {"question": q.question, "answer": f"SQL error: {e}", "rows": [], "sql": sql}

    summary = llm.text(
        NL_SUMMARY_PROMPT.format(question=q.question, rows=str(rows)[:2000]),
        temperature=0.2, max_tokens=200,
    )
    return {"question": q.question, "answer": summary, "rows": rows, "sql": sql}


@app.get("/evals/run")
def run_evals():
    return {"results": evals.run_all(), "ran_at": datetime.now(timezone.utc).isoformat()}


@app.get("/audit/recent")
def audit_recent(limit: int = 20):
    return {"events": db.recent_audit(limit=limit)}
