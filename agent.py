"""Agentic assignment loop using OpenAI function-calling.

Pipeline:
  1. Rules engine pre-filters drivers (status=available, has all required skills, not excluded).
  2. The LLM is given the trip + the eligible shortlist as context.
  3. The LLM iteratively calls the 5 tools to gather evidence.
  4. The LLM returns a final JSON object with the decision and reasoning.

Every tool call + every LLM "thought" message is captured into a reasoning_trace
the UI streams. If the LLM is unavailable (no API key), we fall back to a
deterministic scorer that uses the same tools — the demo still runs end-to-end.
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime, timezone
from typing import Any

import db
import llm
import tools

SYSTEM_PROMPT = """You are FleetMind, an AI dispatcher that assigns drivers to trips fairly and efficiently.

You have access to 5 tools. Always call tools to gather evidence before making a decision.
Weight your decision across:
  - Proximity (30%)        — closer drivers reach the pickup faster
  - Driver performance (20%) — historical rating on similar trip types
  - Fairness/workload (30%) — prefer drivers with lighter loads, lower fleet variance is better
  - Skill match (20%)       — required skills must be present (already pre-filtered)

You will receive a trip and a SHORTLIST of eligible driver IDs. Investigate AT LEAST
3 candidates (or all if fewer). For each candidate you should typically call
calculate_distance, get_driver_workload, query_historical_performance, and
check_fairness_impact. Use check_driver_availability when an exclusion seems suspect.

When you have enough evidence, output your FINAL ANSWER as a single JSON object,
with no surrounding prose, in this exact shape:

{
  "assigned_driver_id": "D-xxx",
  "explanation": "Three concise sentences naming the driver, the key tradeoffs, and why they win.",
  "score_breakdown": {"distance": 0-1, "performance": 0-1, "fairness": 0-1, "skill": 0-1},
  "top_2_alternatives": [
    {"driver_id": "D-yyy", "reason": "one sentence"},
    {"driver_id": "D-zzz", "reason": "one sentence"}
  ]
}

Do not output the JSON until you have called tools to evaluate candidates.
"""

MAX_AGENT_TURNS = 6
SHORTLIST_SIZE = 5  # cap eligible drivers passed to the LLM, picked by distance


# ---------- public API ----------

def assign_trip(trip_id: str,
                exclude_driver_ids: list[str] | None = None,
                weights: dict[str, float] | None = None,
                trip_overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run the agent against a stored trip and return a structured assignment.

    `trip_overrides` lets counterfactuals modify the trip in-memory without
    mutating the DB (e.g. change requested_time without persisting).
    """
    exclude = set(exclude_driver_ids or [])
    weights = weights or {"distance": 0.30, "performance": 0.20, "fairness": 0.30, "skill": 0.20}

    trip = db.get_trip(trip_id)
    if not trip:
        return {"error": f"trip not found: {trip_id}"}
    if trip_overrides:
        trip = {**trip, **trip_overrides}

    eligible_full = _eligible_drivers(trip, exclude)
    if not eligible_full:
        return {
            "error": "no eligible drivers",
            "explanation": _why_none(trip, exclude),
            "reasoning_trace": [{"type": "decision", "text": "Rules engine found no eligible drivers."}],
        }

    # Pre-rank by distance and cap the shortlist so the LLM doesn't have to
    # investigate every driver in the fleet (GPT-5.1 reasoning calls are slow).
    eligible = _shortlist_by_distance(trip, eligible_full, SHORTLIST_SIZE)

    if llm.have_client():
        result = _agent_loop(trip, eligible, weights)
    else:
        result = _fallback_scorer(trip, eligible, weights)

    result.update({
        "trip_id": trip_id,
        "assigned_at": datetime.now(timezone.utc).isoformat(),
        "weights": weights,
        "eligible_count": len(eligible_full),
        "shortlist_size": len(eligible),
    })
    if "assigned_driver_id" in result:
        d = db.get_driver(result["assigned_driver_id"])
        if d:
            result["assigned_driver_name"] = d["name"]
    return result


# ---------- rules engine ----------

def _eligible_drivers(trip: dict[str, Any], exclude: set[str]) -> list[dict[str, Any]]:
    out = []
    for d in db.list_drivers():
        if d["id"] in exclude:
            continue
        if d["status"] != "available":
            continue
        if not all(s in d["skills"] for s in trip["required_skills"]):
            continue
        out.append(d)
    return out


def _shortlist_by_distance(trip: dict[str, Any], drivers: list[dict[str, Any]], k: int) -> list[dict[str, Any]]:
    """Keep only the k drivers closest to the pickup point. Cheap pre-filter."""
    if len(drivers) <= k:
        return drivers
    scored = []
    for d in drivers:
        miles = tools._haversine_miles(d["lat"], d["lng"], trip["pickup_lat"], trip["pickup_lng"])
        scored.append((miles, d))
    scored.sort(key=lambda x: x[0])
    return [d for _, d in scored[:k]]


def _why_none(trip: dict[str, Any], exclude: set[str]) -> str:
    total = len(db.list_drivers())
    by_status = sum(1 for d in db.list_drivers() if d["status"] == "available")
    skilled = sum(
        1 for d in db.list_drivers()
        if d["status"] == "available" and all(s in d["skills"] for s in trip["required_skills"])
    )
    return (
        f"Of {total} drivers, {by_status} are available, {skilled} have all required skills "
        f"({trip['required_skills']}), and {len(exclude)} were excluded by the manager."
    )


# ---------- agent loop ----------

def _agent_loop(trip: dict[str, Any], eligible: list[dict[str, Any]], weights: dict[str, float]) -> dict[str, Any]:
    trace: list[dict[str, Any]] = []

    user_prompt = (
        f"Trip {trip['id']}: {trip['pickup_address']} → {trip['dropoff_address']}\n"
        f"Trip type: {trip['trip_type']}\n"
        f"Requested time: {trip['requested_time']}\n"
        f"Required skills: {trip['required_skills']}\n"
        f"Weights: {weights}\n\n"
        f"Eligible drivers (already filtered by skill + availability):\n"
        + "\n".join(
            f"  {d['id']} ({d['name']}) | rating {d['rating']} | "
            f"{d['hours_this_week']}h this week | skills {d['skills']}"
            for d in eligible
        )
        + "\n\nInvestigate the candidates with tools, then return your final JSON decision."
    )

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    trace.append({"type": "prompt", "text": user_prompt})

    for turn in range(MAX_AGENT_TURNS):
        resp = llm.chat(messages, tools=tools.TOOL_SCHEMAS, temperature=0.2, max_tokens=1500)
        msg = resp.choices[0].message

        # Reconstruct the assistant turn for the message history.
        assistant_entry: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            assistant_entry["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in msg.tool_calls
            ]
        messages.append(assistant_entry)

        if msg.content:
            trace.append({"type": "thought", "text": msg.content})

        if msg.tool_calls:
            for tc in msg.tool_calls:
                name = tc.function.name
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                output = tools.dispatch(name, args)
                trace.append({"type": "tool_use", "tool": name, "input": args, "output": output})
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(output),
                })
            continue  # let the model react to tool outputs

        # No tool calls — model is done. Try to parse JSON from its content.
        decision = _parse_decision(msg.content or "", eligible)
        if decision:
            trace.append({"type": "decision", "text": decision["explanation"]})
            decision["reasoning_trace"] = trace
            decision["turns"] = turn + 1
            return decision

        # Model stopped without a usable JSON — nudge once.
        if turn < MAX_AGENT_TURNS - 1:
            messages.append({
                "role": "user",
                "content": "Please now output the final JSON decision in the exact shape requested.",
            })
            trace.append({"type": "system_nudge", "text": "Model stopped without JSON; nudging."})
            continue

    # Hit turn limit without a clean answer — fall back.
    trace.append({"type": "system_nudge", "text": "Hit max turns; falling back to deterministic scorer."})
    fb = _fallback_scorer(trip, eligible, weights)
    fb["reasoning_trace"] = trace + fb["reasoning_trace"]
    return fb


def _parse_decision(content: str, eligible: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pull the first JSON object out of the model's text and validate the chosen driver."""
    if not content:
        return None
    eligible_ids = {d["id"] for d in eligible}

    # Find the first {...} block. Models sometimes wrap JSON in markdown fences.
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    start = text.find("{")
    if start < 0:
        return None
    # Greedy parse: find a balanced brace span.
    depth = 0
    end = -1
    for i, ch in enumerate(text[start:], start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end < 0:
        return None
    try:
        obj = json.loads(text[start:end])
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict) or "assigned_driver_id" not in obj:
        return None
    if obj["assigned_driver_id"] not in eligible_ids:
        return None  # hallucinated driver — caller will fall back
    obj.setdefault("explanation", "")
    obj.setdefault("score_breakdown", {})
    obj.setdefault("top_2_alternatives", [])
    return obj


# ---------- fallback scorer (no API key, or model failure) ----------

def _fallback_scorer(trip: dict[str, Any], eligible: list[dict[str, Any]], weights: dict[str, float]) -> dict[str, Any]:
    """Deterministic scorer that uses the same tool primitives so the trace is real."""
    trace: list[dict[str, Any]] = []
    rows = []
    for d in eligible:
        dist = tools.calculate_distance(d["id"], trip["id"])
        wl = tools.get_driver_workload(d["id"])
        perf = tools.query_historical_performance(d["id"], trip["trip_type"])
        fair = tools.check_fairness_impact(d["id"])
        trace.extend([
            {"type": "tool_use", "tool": "calculate_distance", "input": {"driver_id": d["id"], "trip_id": trip["id"]}, "output": dist},
            {"type": "tool_use", "tool": "get_driver_workload", "input": {"driver_id": d["id"]}, "output": wl},
            {"type": "tool_use", "tool": "query_historical_performance", "input": {"driver_id": d["id"], "trip_type": trip["trip_type"]}, "output": perf},
            {"type": "tool_use", "tool": "check_fairness_impact", "input": {"driver_id": d["id"]}, "output": fair},
        ])
        rows.append({"driver": d, "dist": dist, "wl": wl, "perf": perf, "fair": fair})

    max_miles = max(r["dist"]["miles"] for r in rows) or 1.0
    max_hours = max(r["wl"]["hours_this_week"] for r in rows) or 1.0
    for r in rows:
        d = r["driver"]
        prox_score = 1 - (r["dist"]["miles"] / max_miles)
        perf_score = (r["perf"]["avg_rating"] or d["rating"]) / 5.0
        fair_score = 1 - (r["wl"]["hours_this_week"] / max_hours)
        skill_score = 1.0  # eligible by construction
        r["score"] = (
            weights["distance"] * prox_score
            + weights["performance"] * perf_score
            + weights["fairness"] * fair_score
            + weights["skill"] * skill_score
        )
        r["breakdown"] = {
            "distance": round(prox_score, 2),
            "performance": round(perf_score, 2),
            "fairness": round(fair_score, 2),
            "skill": round(skill_score, 2),
        }

    rows.sort(key=lambda r: r["score"], reverse=True)
    top = rows[0]
    chosen = top["driver"]
    explanation = (
        f"{chosen['name']} ({chosen['id']}) wins on a balanced score of "
        f"{round(top['score'], 2)}: {top['dist']['miles']} mi away, "
        f"{top['wl']['hours_this_week']}h this week, rating {chosen['rating']}. "
        f"Fairness check: assigning them shifts fleet variance by "
        f"{top['fair']['variance_change_pct']}%."
    )
    trace.append({"type": "decision", "text": explanation})

    return {
        "assigned_driver_id": chosen["id"],
        "explanation": explanation,
        "score_breakdown": top["breakdown"],
        "top_2_alternatives": [
            {"driver_id": r["driver"]["id"], "reason": f"score {round(r['score'], 2)}, {r['dist']['miles']} mi"}
            for r in rows[1:3]
        ],
        "reasoning_trace": trace,
        "fallback": True,
    }


# ---------- counterfactuals ----------

COUNTERFACTUAL_DIFF_PROMPT = """You are FleetMind explaining a counterfactual to a fleet manager.

Given:
ORIGINAL ASSIGNMENT:
{original}

COUNTERFACTUAL ASSIGNMENT:
{new}

SCENARIO: {scenario}

Write a concise 3-sentence diff explanation covering: (1) what changed,
(2) the concrete tradeoff with numbers (miles, hours, rating, fairness %),
(3) which is preferable for what scenario. No preamble. No bullet lists.
"""


def counterfactual(trip_id: str, scenario_type: str, params: dict[str, Any]) -> dict[str, Any]:
    """Re-run the pipeline with modified inputs and return original vs new + LLM diff."""
    original = db.get_assignment_for_trip(trip_id)

    exclude = list(params.get("exclude_driver_ids", []))
    weights = params.get("weights")
    trip_overrides = None

    scenario_label = scenario_type
    if scenario_type == "exclude_driver" and original:
        exclude.append(original["driver_id"])
        scenario_label = f"exclude assigned driver {original['driver_id']}"
    elif scenario_type == "reweight":
        scenario_label = f"reweight to {weights}"
    elif scenario_type == "change_time":
        # Override the trip's requested_time/trip_type to "night shift" semantics.
        hour = params.get("hour", 23)
        from datetime import datetime as _dt
        trip = db.get_trip(trip_id)
        if trip:
            ts = _dt.fromisoformat(trip["requested_time"]).replace(hour=hour, minute=0)
            trip_overrides = {"requested_time": ts.isoformat(), "trip_type": "airport"}
            scenario_label = f"shift to {hour}:00 (night)"
    elif scenario_type == "custom":
        scenario_label = params.get("text", "custom what-if")
        # Best-effort interpretation: ask the LLM to extract overrides.
        interp = _interpret_custom_scenario(trip_id, scenario_label)
        exclude.extend(interp.get("exclude_driver_ids", []))
        if interp.get("weights"):
            weights = interp["weights"]
        if interp.get("trip_overrides"):
            trip_overrides = interp["trip_overrides"]

    new = assign_trip(trip_id, exclude_driver_ids=exclude, weights=weights, trip_overrides=trip_overrides)

    diff = _diff_explanation(original, new, scenario_label)

    return {
        "scenario_type": scenario_type,
        "scenario_label": scenario_label,
        "params": params,
        "original_driver_id": original["driver_id"] if original else None,
        "original_explanation": original["explanation"] if original else None,
        "new_assignment": new,
        "diff_explanation": diff,
    }


def _diff_explanation(original: dict[str, Any] | None, new: dict[str, Any], scenario: str) -> str:
    if not llm.have_client():
        if not original:
            return f"[stub] No prior assignment to diff against. New choice: {new.get('assigned_driver_id')}."
        if "error" in new:
            return (
                f"Under the scenario '{scenario}', no eligible driver remains. "
                f"Original assignment was {original['driver_id']}."
            )
        return (
            f"Under '{scenario}', the system would pick {new.get('assigned_driver_id')} instead of "
            f"{original['driver_id']}. The new choice's explanation: {new.get('explanation', 'n/a')}"
        )
    return llm.text(
        COUNTERFACTUAL_DIFF_PROMPT.format(
            original=json.dumps(original, default=str)[:1500] if original else "none",
            new=json.dumps(new, default=str)[:1500],
            scenario=scenario,
        ),
        temperature=0.3,
        max_tokens=300,
    )


CUSTOM_INTERP_PROMPT = """You are interpreting a fleet manager's free-text counterfactual into structured overrides.

Trip: {trip_summary}

Manager's what-if: "{text}"

Return a JSON object with any of these fields (omit fields you can't infer):
  exclude_driver_ids: [list of driver IDs to exclude, e.g. ["D-007"]]
  weights: {{"distance": 0-1, "performance": 0-1, "fairness": 0-1, "skill": 0-1}}  // must sum to ~1.0
  trip_overrides: {{ any of: requested_time (ISO), trip_type, required_skills (list) }}

Output only the JSON object, no prose.
"""


def _interpret_custom_scenario(trip_id: str, text: str) -> dict[str, Any]:
    if not llm.have_client():
        return {}
    trip = db.get_trip(trip_id) or {}
    summary = f"{trip.get('id')} {trip.get('pickup_address')} → {trip.get('dropoff_address')} type={trip.get('trip_type')}"
    raw = llm.text(
        CUSTOM_INTERP_PROMPT.format(trip_summary=summary, text=text),
        temperature=0.0,
        max_tokens=300,
    )
    try:
        start = raw.find("{")
        end = raw.rfind("}")
        if start < 0 or end < 0:
            return {}
        return json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return {}
