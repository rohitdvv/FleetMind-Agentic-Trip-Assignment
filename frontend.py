"""Streamlit UI for FleetMind. Talks to the FastAPI backend via HTTP."""
from __future__ import annotations

import os
import math
from datetime import datetime, timezone

import pandas as pd
import plotly.graph_objects as go
import pydeck as pdk
import requests
import streamlit as st

try:
    from streamlit_mic_recorder import speech_to_text
    _HAS_MIC = True
except ImportError:
    _HAS_MIC = False

API = os.getenv("FLEETMIND_API", "http://localhost:8000")

st.set_page_config(page_title="FleetMind", layout="wide", page_icon="🚖")

# Driver status → RGBA colors (green/red/gray + yellow highlight for "chosen")
STATUS_COLOR = {
    "available": [34, 197, 94, 200],
    "busy":      [239, 68, 68, 200],
    "off_duty":  [156, 163, 175, 160],
}
CHOSEN_COLOR = [250, 204, 21, 255]  # yellow
PICKUP_COLOR = [59, 130, 246, 220]  # blue
DROPOFF_COLOR = [168, 85, 247, 220]  # purple


def _api_get(path: str, **params):
    r = requests.get(f"{API}{path}", params=params, timeout=60)
    r.raise_for_status()
    return r.json()


def _api_post(path: str, payload: dict):
    r = requests.post(f"{API}{path}", json=payload, timeout=300)
    r.raise_for_status()
    return r.json()


def _geocode(address: str) -> tuple[float, float] | None:
    """Free geocoding via OpenStreetMap Nominatim. No key required.

    Nominatim asks for an identifying User-Agent — we send one.
    """
    if not address.strip():
        return None
    try:
        r = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": address, "format": "json", "limit": 1},
            headers={"User-Agent": "FleetMind-Demo/1.0 (hack2hire)"},
            timeout=10,
        )
        r.raise_for_status()
        data = r.json()
        if not data:
            return None
        return float(data[0]["lat"]), float(data[0]["lon"])
    except Exception:
        return None


# ---------- visualization helpers ----------

def _fleet_map(drivers: list[dict], trip: dict | None = None,
               chosen_driver_id: str | None = None,
               shortlist_ids: list[str] | None = None) -> pdk.Deck:
    """Live NYC fleet map.

    - Drivers: colored scatter pins (green/red/gray by status).
    - Chosen driver: pulsing yellow ring + glowing arc to pickup.
    - Shortlist: thin white outline so the manager sees "agent considered these".
    - Pickup/dropoff: blue/purple markers with address tooltip.
    """
    shortlist = set(shortlist_ids or [])
    rows = []
    for d in drivers:
        is_chosen = d["id"] == chosen_driver_id
        base_color = CHOSEN_COLOR if is_chosen else STATUS_COLOR.get(d["status"], [150, 150, 150, 180])
        rows.append({
            "lng": d["lng"], "lat": d["lat"],
            "id": d["id"], "name": d["name"], "status": d["status"],
            "rating": d["rating"], "hours": d["hours_this_week"],
            "skills": ", ".join(d.get("skills", [])),
            "color": base_color,
            "radius_m": 380 if is_chosen else (220 if d["id"] in shortlist else 140),
            "line_color": [255, 255, 255, 220] if d["id"] in shortlist else [0, 0, 0, 0],
        })
    driver_df = pd.DataFrame(rows)

    layers = [
        pdk.Layer(
            "ScatterplotLayer", data=driver_df,
            get_position="[lng, lat]",
            get_fill_color="color",
            get_line_color="line_color",
            get_radius="radius_m",
            line_width_min_pixels=2,
            pickable=True,
            radius_min_pixels=5, radius_max_pixels=28,
        ),
    ]

    trip_markers = []
    if trip:
        trip_markers = [
            {"lng": trip["pickup_lng"], "lat": trip["pickup_lat"],
             "label": f"📍 PICKUP: {trip.get('pickup_address', '')}",
             "color": PICKUP_COLOR},
            {"lng": trip["dropoff_lng"], "lat": trip["dropoff_lat"],
             "label": f"🏁 DROPOFF: {trip.get('dropoff_address', '')}",
             "color": DROPOFF_COLOR},
        ]
        layers.append(pdk.Layer(
            "ScatterplotLayer", data=pd.DataFrame(trip_markers),
            get_position="[lng, lat]",
            get_fill_color="color",
            get_radius=500,
            pickable=True,
            radius_min_pixels=9, radius_max_pixels=14,
        ))

        if chosen_driver_id:
            chosen = next((d for d in drivers if d["id"] == chosen_driver_id), None)
            if chosen:
                arc_df = pd.DataFrame([{
                    "from_lng": chosen["lng"], "from_lat": chosen["lat"],
                    "to_lng": trip["pickup_lng"], "to_lat": trip["pickup_lat"],
                    "driver": chosen["name"],
                }])
                layers.append(pdk.Layer(
                    "ArcLayer", data=arc_df,
                    get_source_position="[from_lng, from_lat]",
                    get_target_position="[to_lng, to_lat]",
                    get_source_color=[250, 204, 21, 255],
                    get_target_color=[59, 130, 246, 255],
                    get_width=5,
                ))

    view = pdk.ViewState(latitude=40.76, longitude=-73.97, zoom=10.6, pitch=45, bearing=0)
    return pdk.Deck(
        layers=layers, initial_view_state=view,
        map_style="road",
        tooltip={
            "html": (
                "<b>{id}</b> &mdash; {name}<br/>"
                "status: <b>{status}</b> &nbsp; rating: {rating}⭐<br/>"
                "workload: {hours}h this week<br/>"
                "skills: {skills}<br/>"
                "<i>{label}</i>"
            ),
            "style": {"background": "rgba(20,20,20,0.9)", "color": "white",
                      "font-family": "sans-serif", "border-radius": "4px", "padding": "6px"},
        },
    )


def _score_radar(score_breakdown: dict, title: str = "") -> go.Figure:
    """4-axis radar for the multi-objective score — much more striking than a bar chart."""
    cats = ["Distance", "Performance", "Fairness", "Skill"]
    keys = ["distance", "performance", "fairness", "skill"]
    vals = [float(score_breakdown.get(k, 0) or 0) for k in keys]
    r = vals + [vals[0]]
    theta = cats + [cats[0]]
    fig = go.Figure(data=go.Scatterpolar(
        r=r, theta=theta, fill="toself",
        line=dict(color="rgb(250,204,21)", width=3),
        fillcolor="rgba(250,204,21,0.35)",
        name=title or "score",
        hovertemplate="%{theta}: %{r:.2f}<extra></extra>",
    ))
    fig.update_layout(
        polar=dict(
            radialaxis=dict(visible=True, range=[0, 1], tickvals=[0.25, 0.5, 0.75, 1.0],
                            gridcolor="rgba(200,200,200,0.3)"),
            angularaxis=dict(gridcolor="rgba(200,200,200,0.3)"),
            bgcolor="rgba(0,0,0,0)",
        ),
        showlegend=False,
        height=300,
        margin=dict(l=40, r=40, t=30, b=20),
        paper_bgcolor="rgba(0,0,0,0)",
        title=dict(text=title, x=0.5, font=dict(size=14)),
    )
    return fig


def _workload_bubble(df: pd.DataFrame) -> go.Figure:
    """Interactive scatter: hours_this_week vs rating, bubble sized by total_trips, colored by status."""
    color_map = {"available": "#22c55e", "busy": "#ef4444", "off_duty": "#9ca3af"}
    colors = df["status"].map(color_map).fillna("#6b7280")

    fig = go.Figure()
    for status, sub in df.groupby("status"):
        fig.add_trace(go.Scatter(
            x=sub["hours_this_week"], y=sub["rating"],
            mode="markers+text",
            marker=dict(
                size=sub["total_trips"] / 20 + 8,
                color=color_map.get(status, "#6b7280"),
                line=dict(width=1, color="white"),
                opacity=0.85,
            ),
            text=sub["id"],
            textposition="top center",
            textfont=dict(size=9),
            name=status,
            customdata=sub[["name", "trips_this_week", "total_trips"]].values,
            hovertemplate=(
                "<b>%{text}</b> — %{customdata[0]}<br/>"
                "hours this week: %{x}<br/>"
                "rating: %{y:.2f} ⭐<br/>"
                "trips this week: %{customdata[1]}<br/>"
                "total trips: %{customdata[2]}<extra></extra>"
            ),
        ))

    mean_hours = df["hours_this_week"].mean()
    fig.add_vline(x=mean_hours, line_dash="dash", line_color="#f59e0b",
                  annotation_text=f"fleet mean {mean_hours:.1f}h",
                  annotation_position="top")
    fig.update_layout(
        height=480,
        xaxis_title="Hours this week →",
        yaxis_title="Rating ⭐",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        margin=dict(l=40, r=20, t=40, b=40),
        hovermode="closest",
    )
    return fig


def _haversine_miles(lat1, lon1, lat2, lon2) -> float:
    R = 3958.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


# ---------- sidebar ----------
with st.sidebar:
    st.title("🚖 FleetMind")
    st.caption("Agentic Trip Assignment")
    tab = st.radio("Navigate", ["Dispatch", "Drivers", "Audit Log", "Evals", "Ask"], index=0)
    st.divider()
    st.caption(f"API: `{API}`")
    try:
        _api_get("/")
        st.success("Backend online", icon="✅")
    except Exception as e:
        st.error(f"Backend offline: {e}", icon="❌")


# ---------- shared helpers ----------

def _render_trace(trace: list[dict]):
    """Render the agent reasoning trace as a vertical timeline."""
    for step in trace:
        t = step.get("type")
        if t == "prompt":
            with st.expander("📋 Prompt sent to agent", expanded=False):
                st.code(step["text"])
        elif t == "tool_use":
            inp = step.get("input", {})
            inp_str = ", ".join(f"{k}={v!r}" for k, v in inp.items())
            st.markdown(f"🔧 **{step['tool']}**({inp_str})")
            st.json(step["output"], expanded=False)
        elif t == "thought":
            st.markdown(f"🧠 _{step['text']}_")
        elif t == "decision":
            st.success(f"✅ {step['text']}")
        elif t == "system_nudge":
            st.warning(f"⚙️ {step['text']}")
        else:
            st.write(step)


# ---------- DISPATCH ----------
def render_dispatch():
    st.header("Dispatch")
    pending = _api_get("/trips", status="pending").get("trips", [])
    pending_options = {f"{t['id']} — {t['pickup_address']} → {t['dropoff_address']}": t["id"] for t in pending}

    col_a, col_b = st.columns([1, 1])
    with col_a:
        with st.expander("▶ Use a seeded demo trip", expanded=bool(pending_options)):
            if pending_options:
                choice = st.selectbox("Pending trips", list(pending_options.keys()))
                if st.button("Assign this trip", type="primary", use_container_width=True):
                    with st.spinner("Agent investigating candidates..."):
                        result = _api_post(f"/trips/{pending_options[choice]}/assign", {})
                    st.session_state["last_assignment"] = result
                    st.session_state.pop("last_cf", None)
            else:
                st.info("No pending trips. Run `python seed_data.py`.")
    with col_b:
        with st.expander("▶ Submit a custom trip", expanded=False):
            st.caption("Just type the addresses — coordinates are looked up automatically when you click Submit.")

            pickup_addr = st.text_input("Pickup address", value="Times Square, Manhattan", key="pickup_addr_in")
            dropoff_addr = st.text_input("Dropoff address", value="JFK Airport, Queens", key="dropoff_addr_in")

            skills = st.multiselect("Required skills",
                                    ["hazmat", "night_shift", "airport_certified", "long_haul",
                                     "passenger_van", "refrigerated"])
            trip_type = st.selectbox("Trip type", ["standard", "airport", "hazmat", "long_haul"])

            with st.expander("Advanced: override coordinates manually"):
                c1, c2 = st.columns(2)
                manual_p_lat = c1.number_input("Pickup lat (optional)", value=0.0, format="%.5f", key="manual_p_lat")
                manual_p_lng = c2.number_input("Pickup lng (optional)", value=0.0, format="%.5f", key="manual_p_lng")
                manual_d_lat = c1.number_input("Dropoff lat (optional)", value=0.0, format="%.5f", key="manual_d_lat")
                manual_d_lng = c2.number_input("Dropoff lng (optional)", value=0.0, format="%.5f", key="manual_d_lng")
                st.caption("Leave at 0 to auto-geocode the address. Non-zero values override geocoding.")

            if st.button("Submit new trip", type="primary", use_container_width=True):
                # Resolve pickup coords: manual override > geocode > error
                if manual_p_lat != 0 or manual_p_lng != 0:
                    pickup_coords = (manual_p_lat, manual_p_lng)
                    p_source = "manual"
                else:
                    with st.spinner(f"Geocoding pickup '{pickup_addr}'..."):
                        pickup_coords = _geocode(pickup_addr)
                    p_source = "geocoded"

                if manual_d_lat != 0 or manual_d_lng != 0:
                    dropoff_coords = (manual_d_lat, manual_d_lng)
                    d_source = "manual"
                else:
                    with st.spinner(f"Geocoding dropoff '{dropoff_addr}'..."):
                        dropoff_coords = _geocode(dropoff_addr)
                    d_source = "geocoded"

                if not pickup_coords:
                    st.error(f"❌ Couldn't geocode pickup address: '{pickup_addr}'. Try a more specific name (e.g. 'Brooklyn Bridge, NYC') or set coordinates manually.")
                    st.stop()
                if not dropoff_coords:
                    st.error(f"❌ Couldn't geocode dropoff address: '{dropoff_addr}'. Try a more specific name or set coordinates manually.")
                    st.stop()

                st.success(f"✅ Pickup ({p_source}): {pickup_coords[0]:.4f}, {pickup_coords[1]:.4f}  •  "
                           f"Dropoff ({d_source}): {dropoff_coords[0]:.4f}, {dropoff_coords[1]:.4f}")

                payload = {
                    "pickup_lat": pickup_coords[0], "pickup_lng": pickup_coords[1],
                    "dropoff_lat": dropoff_coords[0], "dropoff_lng": dropoff_coords[1],
                    "pickup_address": pickup_addr, "dropoff_address": dropoff_addr,
                    "required_skills": skills,
                    "requested_time": datetime.now(timezone.utc).isoformat(),
                    "trip_type": trip_type,
                }
                with st.spinner("Agent investigating candidates..."):
                    try:
                        result = _api_post("/trips/request", payload)
                        st.session_state["last_assignment"] = result
                        st.session_state.pop("last_cf", None)
                        st.success(f"🎉 Assigned {result.get('assigned_driver_name')} ({result.get('assigned_driver_id')})")
                    except requests.HTTPError as e:
                        st.error(f"Assignment failed: {e.response.text}")
                    except requests.ReadTimeout:
                        st.error("Backend timed out (>5min). The agent is still running — refresh in a moment.")

    result = st.session_state.get("last_assignment")
    if not result:
        st.info("👆 Submit or pick a trip above to see the agent run.")
        return

    st.divider()

    # ---------- LIVE FLEET MAP ----------
    drivers = _api_get("/drivers").get("drivers", [])
    trip = None
    try:
        trip = _api_get(f"/trips/{result.get('trip_id')}").get("trip")
    except Exception:
        pass
    chosen_id = result.get("assigned_driver_id")
    shortlist_ids = [a.get("driver_id") for a in (result.get("top_2_alternatives") or []) if a.get("driver_id")]
    if chosen_id:
        shortlist_ids.append(chosen_id)

    st.subheader("🗺️ Live Fleet Map")
    legend_cols = st.columns([1, 1, 1, 1, 3])
    legend_cols[0].markdown("🟡 **Chosen**")
    legend_cols[1].markdown("🟢 Available")
    legend_cols[2].markdown("🔴 Busy")
    legend_cols[3].markdown("⚪ Off-duty")
    legend_cols[4].markdown("🔵 Pickup &nbsp; 🟣 Dropoff &nbsp; ⚪ White ring = agent shortlist")

    st.pydeck_chart(_fleet_map(drivers, trip=trip, chosen_driver_id=chosen_id, shortlist_ids=shortlist_ids),
                    use_container_width=True)

    # Trip tele-metrics row
    if trip and chosen_id:
        chosen = next((d for d in drivers if d["id"] == chosen_id), None)
        if chosen:
            m1, m2, m3, m4, m5 = st.columns(5)
            dist = _haversine_miles(chosen["lat"], chosen["lng"], trip["pickup_lat"], trip["pickup_lng"])
            trip_len = _haversine_miles(trip["pickup_lat"], trip["pickup_lng"], trip["dropoff_lat"], trip["dropoff_lng"])
            m1.metric("🚗 Driver → pickup", f"{dist:.2f} mi")
            m2.metric("📏 Trip length", f"{trip_len:.2f} mi")
            m3.metric("⭐ Driver rating", f"{chosen['rating']:.2f}")
            m4.metric("⏱️ Hours this wk", f"{chosen['hours_this_week']}h")
            m5.metric("👥 Eligible pool", f"{result.get('eligible_count', '—')}")

    st.divider()
    left, right = st.columns([1, 1])

    with left:
        st.subheader("Assignment")
        c1, c2 = st.columns(2)
        c1.metric("Driver", result.get("assigned_driver_name", "—"))
        c2.metric("Driver ID", result.get("assigned_driver_id", "—"))

        st.write(result.get("explanation", ""))

        sb = result.get("score_breakdown") or {}
        if sb:
            st.caption("Score breakdown (multi-objective)")
            st.plotly_chart(_score_radar(sb, title=""), use_container_width=True,
                            config={"displayModeBar": False})

        alts = result.get("top_2_alternatives") or result.get("top_alternatives") or []
        if alts:
            st.caption("Top alternatives")
            st.dataframe(pd.DataFrame(alts), use_container_width=True, hide_index=True)

        # Override controls
        with st.expander("✋ Override assignment"):
            options = [f"{d['id']} — {d['name']}" for d in drivers]
            new_driver = st.selectbox("Reassign to", options)
            reason = st.text_input("Reason", "Manager preference")
            if st.button("Submit override"):
                trip_id = result.get("trip_id")
                _api_post(f"/trips/{trip_id}/override",
                          {"new_driver_id": new_driver.split(" — ")[0], "reason": reason})
                st.success("Override logged in audit trail.")

    with right:
        st.subheader("🧠 Agent Reasoning Trace")
        if result.get("fallback"):
            st.info("Running deterministic scorer (no OPENAI_API_KEY set).")
        st.caption(f"{len(result.get('reasoning_trace', []))} steps · {result.get('turns', 'n/a')} agent turns")
        with st.container(height=600):
            _render_trace(result.get("reasoning_trace", []))

    # ---------- counterfactuals ----------
    st.divider()
    st.subheader("🔀 Counterfactual Explorer")
    trip_id = result.get("trip_id")
    cols = st.columns(3)
    if cols[0].button("What if assigned driver was unavailable?", use_container_width=True):
        with st.spinner("Re-running pipeline..."):
            st.session_state["last_cf"] = _api_post(
                f"/trips/{trip_id}/counterfactual",
                {"scenario_type": "exclude_driver", "params": {}})
    if cols[1].button("What if fairness weighted higher?", use_container_width=True):
        with st.spinner("Re-running pipeline..."):
            st.session_state["last_cf"] = _api_post(
                f"/trips/{trip_id}/counterfactual",
                {"scenario_type": "reweight",
                 "params": {"weights": {"distance": 0.15, "performance": 0.15,
                                        "fairness": 0.60, "skill": 0.10}}})
    if cols[2].button("What if this were a night shift?", use_container_width=True):
        with st.spinner("Re-running pipeline..."):
            st.session_state["last_cf"] = _api_post(
                f"/trips/{trip_id}/counterfactual",
                {"scenario_type": "change_time", "params": {"hour": 23}})

    custom = st.text_input("Or ask a custom what-if (e.g. 'exclude D-007 and require hazmat')")
    if st.button("Run custom") and custom:
        with st.spinner("Interpreting and re-running..."):
            st.session_state["last_cf"] = _api_post(
                f"/trips/{trip_id}/counterfactual",
                {"scenario_type": "custom", "params": {"text": custom}})

    cf = st.session_state.get("last_cf")
    if cf:
        st.markdown(f"**Scenario:** _{cf.get('scenario_label', cf.get('scenario_type'))}_")
        new = cf.get("new_assignment", {}) or {}
        st.info("💬 " + (cf.get("diff_explanation", "") or ""))

        # Side-by-side cards with delta arrows
        orig_id = cf.get("original_driver_id")
        new_id = new.get("assigned_driver_id")
        orig_drv = next((d for d in drivers if d["id"] == orig_id), None)
        new_drv = next((d for d in drivers if d["id"] == new_id), None)

        cc_left, cc_mid, cc_right = st.columns([5, 1, 5])
        with cc_left:
            st.markdown("##### 📍 Original")
            if orig_drv and trip:
                orig_dist = _haversine_miles(orig_drv["lat"], orig_drv["lng"],
                                             trip["pickup_lat"], trip["pickup_lng"])
                st.markdown(f"**{orig_drv['name']}**  `{orig_id}`")
                k1, k2, k3 = st.columns(3)
                k1.metric("Distance", f"{orig_dist:.1f} mi")
                k2.metric("Rating", f"{orig_drv['rating']:.2f}⭐")
                k3.metric("Hours/wk", f"{orig_drv['hours_this_week']}h")
            else:
                st.metric("Driver", orig_id or "—")
            st.caption(cf.get("original_explanation", "") or "")

        with cc_mid:
            st.markdown("<div style='text-align:center;font-size:48px;padding-top:40px;'>→</div>",
                        unsafe_allow_html=True)

        with cc_right:
            st.markdown("##### 🔀 Counterfactual")
            if "error" in new:
                st.error(f"No eligible driver: {new['error']}")
            elif new_drv and trip:
                new_dist = _haversine_miles(new_drv["lat"], new_drv["lng"],
                                            trip["pickup_lat"], trip["pickup_lng"])
                orig_dist_ref = orig_dist if orig_drv else new_dist
                st.markdown(f"**{new_drv['name']}**  `{new_id}`")
                k1, k2, k3 = st.columns(3)
                k1.metric("Distance", f"{new_dist:.1f} mi",
                          delta=f"{new_dist - orig_dist_ref:+.1f} mi", delta_color="inverse")
                k2.metric("Rating", f"{new_drv['rating']:.2f}⭐",
                          delta=f"{new_drv['rating'] - (orig_drv['rating'] if orig_drv else new_drv['rating']):+.2f}")
                k3.metric("Hours/wk", f"{new_drv['hours_this_week']}h",
                          delta=f"{new_drv['hours_this_week'] - (orig_drv['hours_this_week'] if orig_drv else new_drv['hours_this_week']):+.1f}h",
                          delta_color="inverse")
            else:
                st.metric("Driver", new_id or "—")
            if new.get("explanation"):
                st.caption(new["explanation"])

        # Radar overlay: original vs new
        sb_new = new.get("score_breakdown") or {}
        if sb_new:
            st.caption("Counterfactual score breakdown")
            st.plotly_chart(_score_radar(sb_new, title="Counterfactual"),
                            use_container_width=True, config={"displayModeBar": False})

        if new.get("reasoning_trace"):
            with st.expander("See counterfactual reasoning trace"):
                _render_trace(new["reasoning_trace"])


# ---------- DRIVERS ----------
def render_drivers():
    st.header("Drivers")
    drivers = _api_get("/drivers").get("drivers", [])
    df = pd.DataFrame(drivers)
    if df.empty:
        st.info("No drivers seeded yet — run `python seed_data.py`.")
        return

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Total drivers", len(df))
    c2.metric("Available", int((df["status"] == "available").sum()))
    c3.metric("Busy", int((df["status"] == "busy").sum()))
    c4.metric("Avg hours / wk", f"{df['hours_this_week'].mean():.1f}")
    c5.metric("Workload variance", f"{df['hours_this_week'].var():.1f}")

    tab_bubble, tab_hist, tab_map, tab_table = st.tabs(
        ["🫧 Performance × workload", "📊 Workload histogram", "🗺️ Live map", "📋 Table"]
    )

    with tab_bubble:
        st.caption("Each bubble is a driver. X = hours this week (fairness signal), Y = rating, "
                   "size = lifetime trips, color = current status. Bubbles below & right are over-loaded; "
                   "above & left are under-utilized high performers.")
        st.plotly_chart(_workload_bubble(df), use_container_width=True,
                        config={"displayModeBar": False})

    with tab_hist:
        chart_df = (df[["id", "hours_this_week"]]
                    .set_index("id")
                    .sort_values("hours_this_week", ascending=False))
        st.bar_chart(chart_df)
        avg = df["hours_this_week"].mean()
        st.caption(f"Fleet mean: {avg:.1f}h. Bars above the mean are over-loaded; "
                   "bars below are under-utilized — the fairness signal the agent uses.")

    with tab_map:
        st.caption("Live positions across NYC. Filter by status or skill.")
        fc1, fc2 = st.columns(2)
        status_filter = fc1.multiselect("Status", sorted(df["status"].unique()),
                                         default=sorted(df["status"].unique()))
        all_skills = sorted({s for skills in df["skills"] for s in skills})
        skill_filter = fc2.multiselect("Has skill (any of)", all_skills)
        shown = df[df["status"].isin(status_filter)]
        if skill_filter:
            shown = shown[shown["skills"].apply(lambda sk: any(s in sk for s in skill_filter))]
        st.pydeck_chart(_fleet_map(shown.to_dict("records")), use_container_width=True)
        st.caption(f"Showing {len(shown)} / {len(df)} drivers.")

    with tab_table:
        st.dataframe(
            df[["id", "name", "status", "skills", "rating",
                "trips_this_week", "hours_this_week", "total_trips"]],
            use_container_width=True, hide_index=True,
        )


# ---------- AUDIT ----------
def render_audit():
    st.header("Audit Log")
    events = _api_get("/audit/recent").get("events", [])
    if not events:
        st.info("No audit events yet.")
        return
    rows = []
    for e in events:
        rows.append({
            "time": e["timestamp"],
            "event": e["event_type"],
            "assignment_id": e.get("assignment_id"),
            "details": e["details"],
        })
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


# ---------- EVALS ----------
def render_evals():
    st.header("Evaluation Suite")
    st.caption("10 deterministic scenarios validating the rules + scoring.")
    if st.button("Run all", type="primary"):
        with st.spinner("Running 10 scenarios..."):
            st.session_state["evals"] = _api_get("/evals/run")
    res = st.session_state.get("evals")
    if not res:
        st.info("Click 'Run all' to execute the 10 scenarios.")
        return
    rows = res.get("results", [])
    df = pd.DataFrame(rows)
    icon_map = {"pass": "🟢", "fail": "🔴", "pending": "🟡"}
    df["icon"] = df["status"].map(icon_map)
    passed = (df["status"] == "pass").sum()
    st.metric("Passing", f"{passed} / {len(df)}")
    st.dataframe(df[["icon", "id", "description", "status", "detail"]],
                 use_container_width=True, hide_index=True)


# ---------- ASK (NL query) ----------
def render_ask():
    st.header("Ask FleetMind")
    st.caption("Natural-language questions over the fleet database. The LLM writes SQL, we execute, then summarize. "
               "Type, click an example, or 🎤 **speak your question** (browser STT, no API key).")

    examples = [
        "Which 5 drivers have the highest workload this week?",
        "How many drivers are airport_certified and available?",
        "What's the average rating across all drivers?",
        "Who's free for JFK at 11pm?",
    ]
    cols = st.columns(len(examples))
    for i, ex in enumerate(examples):
        if cols[i].button(ex, use_container_width=True, key=f"ex_{i}"):
            st.session_state["nl_q"] = ex

    # ---------- Voice input ----------
    if _HAS_MIC:
        mic_col, hint_col = st.columns([1, 3])
        with mic_col:
            spoken = speech_to_text(
                start_prompt="🎤 Speak",
                stop_prompt="⏹️ Stop",
                language="en",
                use_container_width=True,
                just_once=True,
                key="voice_input",
            )
        with hint_col:
            st.caption("Click 🎤 Speak, ask aloud (e.g. _'Who is free for JFK at eleven PM?'_), then click ⏹️ Stop. "
                       "Works in Chrome / Edge. Browser will ask for mic permission once.")
        if spoken:
            st.session_state["nl_q"] = spoken
            st.success(f"🗣️ Heard: _\"{spoken}\"_")
    else:
        st.caption("⚠️ Install `streamlit-mic-recorder` to enable voice input.")

    q = st.text_input("Your question", value=st.session_state.get("nl_q", ""), key="ask_q_input")

    ask_clicked = st.button("Ask", type="primary")
    # Also auto-ask if a voice transcript just arrived (one-shot via session flag)
    voice_just_in = bool(spoken) if _HAS_MIC else False

    if (ask_clicked or voice_just_in) and q:
        with st.spinner("Thinking..."):
            res = _api_post("/query", {"question": q})
        st.markdown(f"**Answer:** {res.get('answer', '')}")
        if res.get("sql"):
            with st.expander("Generated SQL"):
                st.code(res["sql"], language="sql")
        rows = res.get("rows") or []
        if rows:
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


# ---------- router ----------
{
    "Dispatch": render_dispatch,
    "Drivers": render_drivers,
    "Audit Log": render_audit,
    "Evals": render_evals,
    "Ask": render_ask,
}[tab]()
