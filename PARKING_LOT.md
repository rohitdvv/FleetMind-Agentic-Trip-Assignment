# Parking Lot — Deliberately Out of Scope

These were considered and explicitly cut to keep the 4-hour MVP demo-able. Each is a real next step, not a forgotten edge case.

## Cut for time
- **Real-time driver location streaming** — drivers' lat/lng are static seeds. Production would consume a websocket from the driver app.
- **Multi-trip batch optimization** — agent assigns one trip at a time. A real dispatcher needs vehicle-routing-problem (VRP) solving across a queue.
- **Manager auth + multi-tenant** — single-user demo. RBAC, SSO, per-fleet isolation are not modeled.
- **Driver-side mobile UX** — assignment notifications are simulated by an audit log entry only.
- **Live traffic / ETA via Google Maps** — distance is straight-line haversine. Real ETA needs a routing API.
- **Persistent learning loop (Adaptive Optimization)** — the spec mentions "learns over time"; we capture audit data but don't yet retrain or update weights from outcomes.
- **Voice / chat NL queries** — we expose `/query` for typed natural language, but no STT or chat interface.
- **Production observability** — no OpenTelemetry, no Prometheus, no error tracking. Tool calls are logged to SQLite only.

## Architectural calls worth flagging
- **SQLite over Postgres** — single-file simplicity wins for a 4-hour build; the schema ports cleanly.
- **FAISS in-process over Milvus** — Milvus is in the brief's tech stack but heavyweight for 25 drivers; FAISS gives the same semantic-match story with zero infra.
- **Anthropic Claude over Azure OpenAI** — brief lists Azure OpenAI; we use Claude for native tool-use ergonomics. The `llm.py` wrapper is the only swap point.
- **Streamlit over React/Angular** — brief lists React/Angular; Streamlit ships a credible demo UI in a fraction of the time. The FastAPI backend is framework-agnostic.

## Known small gaps
- No retry/backoff on the LLM call — a transient 529 will surface as a 500.
- Counterfactual re-runs are sequential, not cached. Re-running the same scenario hits the LLM twice.
- Evals run synchronously in the request thread; a real CI would run them out-of-band.
