# FleetMind — Agentic Trip Assignment

GenAI-powered automated trip assignment built for **Deloitte Hack2Hire UC24.1**.

Manual trip dispatching causes uneven driver workloads, scheduling conflicts, and slow/opaque decisions. FleetMind automates assignment with a tool-using LLM agent that produces a fair decision **plus a full reasoning trace** the manager can audit, override, and explore counterfactually.

---

## Headline features

1. **Agentic Assignment with Visible Reasoning Trace** — an LLM agent calls 5 tools (availability, distance, workload, historical performance, fairness impact), and every tool call + thought + decision is streamed live to the UI.
2. **Counterfactual Explorer** — three pre-built what-ifs (exclude driver, reweight fairness, shift to night) plus a free-text NL what-if. Each re-runs the pipeline and shows an LLM-generated diff explanation.
3. **Voice-driven NL queries** — 🎤 speak a question on the Ask tab (*"Who is free for JFK at eleven PM?"*) and the browser's Web Speech API transcribes it locally → LLM writes SQL → answer rendered. Zero API key, hands-free for dispatchers on a busy floor.
4. **Bonus:** rules-engine pre-filter, manager override flow with audit trail, 10-scenario eval suite, NL→SQL query box, live fleet map with assignment arc, multi-objective radar chart.

---

## Architecture

```
      🎤 voice (browser Web Speech API)  ──▶ ┐
      ⌨️ typed input                       ──▶ │
                        ┌─────────────────────────────────┐
                        │   Streamlit UI (frontend.py)    │
                        │  Dispatch · Drivers · Audit ·   │
                        │           Evals · Ask           │
                        │  📍 Nominatim geocoder          │
                        │  🗺️ Pydeck map  📊 Plotly       │
                        └────────────────┬────────────────┘
                                         │  HTTP / JSON
                                         ▼
                        ┌─────────────────────────────────┐
                        │     FastAPI  (backend.py)       │
                        │  /trips · /counterfactual ·     │
                        │  /override · /query · /evals    │
                        └────────────────┬────────────────┘
                                         │
              ┌──────────────────────────┼──────────────────────────┐
              ▼                          ▼                          ▼
   ┌────────────────────┐   ┌────────────────────────┐   ┌──────────────────┐
   │  Rules Engine      │   │   Agent Loop           │   │  Eval Suite      │
   │  (agent._eligible) │──▶│   (agent._agent_loop)  │   │  (evals.py)      │
   │  • status filter   │   │  OpenAI function-call  │   │  10 hermetic     │
   │  • skill match     │   │  loop, max 8 turns     │   │  scenarios       │
   │  • exclusion list  │   │                        │   └──────────────────┘
   └────────────────────┘   └────────────┬───────────┘
                                         │ tool dispatch
                                         ▼
                        ┌─────────────────────────────────┐
                        │   5 Tools  (tools.py)           │
                        │  check_driver_availability      │
                        │  calculate_distance (haversine) │
                        │  get_driver_workload            │
                        │  query_historical_performance   │
                        │  check_fairness_impact (var Δ)  │
                        └────────────────┬────────────────┘
                                         │
                                         ▼
                        ┌─────────────────────────────────┐
                        │   Data Layer  (db.py)           │
                        │   SQLite — fleetmind.db         │
                        │   drivers · trips · assignments │
                        │   historical_trips · audit_log  │
                        └────────────────┬────────────────┘
                                         │  (writes every decision,
                                         │   tool call, override,
                                         │   and rating outcome)
                                         ▼
                        ┌─────────────────────────────────┐
                        │  Adaptive Optimization Loop     │
                        │  (planned — V2)                 │
                        │  • nightly batch reads          │
                        │    audit_log + historical_trips │
                        │  • re-fits scoring weights from │
                        │    outcomes (rating, overrides) │
                        │  • detects drift in workload    │
                        │    variance → tightens fairness │
                        │  • feeds new weights back into  │
                        │    agent.py default profile     │
                        └─────────────────────────────────┘

                        LLM client: llm.py → OpenAI Chat Completions
                        (graceful fallback to deterministic scorer if no key)
```

### Adaptive Optimization (planned)

The current MVP **collects** the data an adaptive loop needs but does not yet retrain. Every assignment, manager override, counterfactual run, and historical trip rating is persisted to SQLite — that's the foundation for a continuous-learning loop.

| Signal already captured | Future use in adaptive loop |
|---|---|
| `assignments.score_breakdown` + `historical_trips.rating` | Re-fit per-trip-type performance weights from realized ratings |
| `audit_log` events of type `overridden` | Down-weight drivers the manager keeps overriding; surface systemic mismatches |
| `drivers.hours_this_week` distribution over time | Detect variance drift → auto-tighten fairness weight at peak hours |
| `assignments.reasoning_trace` | Mine which tool evidence most often led to good vs. bad outcomes |

**Why it's V2, not V1:** the 4-hour window prioritized a defensible decision pipeline + visible reasoning trace over an offline retraining job that wouldn't run during a live demo. The schema is intentionally shaped so a nightly batch job can plug in without migrations. See [PARKING_LOT.md](PARKING_LOT.md).

### Request flow — single trip assignment

```
1. Manager submits trip            → POST /trips/request
2. Backend persists trip (status=pending)
3. Rules engine pre-filters drivers (available + skill-match + not-excluded)
4. Agent loop:
     loop until model returns final JSON (or 8 turns):
        - send messages + tool schemas to OpenAI
        - if model returned tool_calls: dispatch each, append outputs, continue
        - if model returned content: try to parse final JSON decision
5. Backend persists assignment + reasoning_trace
6. Backend bumps driver workload counters, writes audit_log row
7. Response: { assigned_driver, explanation, score_breakdown, reasoning_trace }
8. UI streams the trace, shows score chart, exposes counterfactual buttons
```

### Counterfactual flow

```
Manager clicks scenario  → POST /trips/{id}/counterfactual
   scenario_type ∈ { exclude_driver, reweight, change_time, custom }

If custom: an LLM call interprets the free text into structured overrides
           (exclude_driver_ids, weights, trip_overrides).

Pipeline re-runs with modified inputs.
A second LLM call writes a 3-sentence diff explanation
   covering what changed, the numerical tradeoff, and which is preferable.
```

### Sequence diagram — single trip assignment

```
Manager       Streamlit       FastAPI         Rules         Agent          Tools         OpenAI         SQLite
  │              │              │              │              │              │              │              │
  │ ─click──────▶│              │              │              │              │              │              │
  │              │ ─POST /trips/request──────▶ │              │              │              │              │
  │              │              │ ─insert trip (status=pending) ─────────────────────────────────────────▶ │
  │              │              │ ─eligible? ─▶│              │              │              │              │
  │              │              │              │ ─list_drivers ──────────────────────────────────────────▶ │
  │              │              │              │ ◀── 25 rows ─────────────────────────────────────────────│
  │              │              │ ◀── shortlist (top 5 by haversine) ─                                     │
  │              │              │ ─assign_trip ──────────────▶│              │              │              │
  │              │              │              │              │ ─chat(messages, tools)────▶│              │
  │              │              │              │              │ ◀── tool_calls=[…] ──      │              │
  │              │              │              │              │ ─dispatch tool ─▶│              │              │
  │              │              │              │              │              │ ─SELECT…──────────────────▶ │
  │              │              │              │              │              │ ◀── rows ───────────────────│
  │              │              │              │              │ ◀── tool result ─│              │              │
  │              │              │              │              │      (loop until model emits final JSON,    │
  │              │              │              │              │       or MAX_AGENT_TURNS=6 reached)         │
  │              │              │              │              │ ─chat(...)────────────────▶│              │
  │              │              │              │              │ ◀── final JSON decision ─  │              │
  │              │              │ ◀── {driver, explanation, trace, breakdown} ─                            │
  │              │              │ ─INSERT assignment + audit_log ─────────────────────────────────────────▶│
  │              │              │ ─UPDATE driver counters ─────────────────────────────────────────────────▶│
  │              │ ◀── 200 OK + reasoning_trace ──                                                          │
  │ ◀── render map, radar, trace timeline ──                                                                │
```

### Component responsibilities

| Component | Owns | Does NOT own |
|---|---|---|
| `frontend.py` (Streamlit) | All visualization (map, radar, bubble, trace timeline), session state, manager input forms, geocoding via Nominatim, voice STT (browser Web Speech API) | Business logic, LLM calls, persistence |
| `backend.py` (FastAPI) | HTTP routing, pydantic input validation, request → agent orchestration, response shaping | Visualization, LLM client construction, scoring math |
| `agent.py` | Rules engine, distance shortlist, OpenAI tool-use loop, counterfactual orchestration, deterministic fallback scorer | Tool implementations, raw DB access |
| `tools.py` | The 5 tool functions + OpenAI function-call schemas + dispatcher | Decision-making, scoring weights |
| `db.py` | Schema, all SQL, JSON column (de)serialization, row → dict mapping | Business rules, query interpretation |
| `llm.py` | Provider auto-detection (Azure v1 / OpenAI / stub), GPT-5.x parameter handling, retry-free chat call | Prompt engineering, tool dispatch |
| `evals.py` | Hermetic eval scenarios, mock-patched DB, pass/fail reporting | Live data, scoring logic |
| `seed_data.py` | Synthetic generation (drivers, historical trips, demo trips), Faker setup, NYC bbox | Schema definition |

The dependency graph is strictly downward — `frontend → backend → agent → {tools, llm} → db`. No back-edges. Anything can be swapped without touching the layers above it.

### Scaling story (from 25 → 10,000 drivers, 1,000 trips/min)

| Bottleneck | Today | At 10× | At 100× | Mitigation |
|---|---|---|---|---|
| Rules engine (`_eligible_drivers`) | O(N) Python loop | ~250 drivers, ~ms | ~10k drivers, ~30 ms | Move to SQL `WHERE` clause with skill JSON1 indexes; ~1 ms |
| Distance shortlist (`_shortlist_by_distance`) | O(N) haversine | fine | starts to matter | Pre-built H3 / R-tree spatial index on driver positions |
| LLM tool-use loop | ~5 candidates × 4 tools = ~20 tool calls per assignment, ~6 sec | constant in fleet size — only candidate count changes | constant | **Already** capped by `SHORTLIST_SIZE=5` and `MAX_AGENT_TURNS=6` |
| SQLite writes | single-writer, fine for 1 dispatcher | concurrent writes contend | breaks | Postgres + connection pooling; `assignments` becomes append-only, partitioned by day |
| Synchronous request thread | OK for demo | head-of-line blocking | unacceptable | Move agent loop behind a job queue (Redis/RQ or Celery); UI subscribes to status via SSE/websocket |
| Audit log | INSERT per event | OK | hot table | Stream to Kafka topic; SQLite becomes the operational read-replica |
| LLM cost / latency | ~$0.001/trip, ~6 sec | budget impact | unacceptable | Add a cheap rerank step (deterministic scorer picks top-2; LLM only chooses between them); cache identical (skills, time-bucket, neighborhood) decisions |

The architecture is **constant-cost in fleet size for the LLM**, which is the only expensive component. Linear-cost components (rules engine, shortlist) are cheap and easily indexed. There is no single piece of the design that has to be re-thought above 100× scale — every step has a known production swap.

### Deployment topology

```
                           ┌──────────────────────────┐
                           │  Operator's browser      │
                           │  (Chrome / Edge)         │
                           └────────────┬─────────────┘
                                        │  HTTPS
                                        ▼
                ┌──────────────────────────────────────────────┐
                │  Load balancer (AWS ALB / nginx)             │
                │  TLS termination, sticky session for         │
                │  Streamlit websocket                         │
                └────────┬─────────────────────┬───────────────┘
                         │                     │
              ┌──────────▼──────────┐   ┌──────▼──────────────┐
              │  Streamlit pod(s)   │   │  FastAPI pod(s)     │
              │  port 8501          │   │  port 18080         │
              │  ENV:               │   │  ENV:               │
              │   FLEETMIND_API     │   │   AZURE_OPENAI_*    │
              │  /healthz           │   │   DATABASE_URL      │
              │                     │   │  /healthz           │
              └─────────┬───────────┘   └──────────┬──────────┘
                        │ HTTP                     │
                        └──────────┬───────────────┘
                                   ▼
                       ┌────────────────────────────┐
                       │  Postgres (managed RDS)    │
                       │  drivers · trips ·         │
                       │  assignments ·             │
                       │  historical_trips ·        │
                       │  audit_log                 │
                       └─────────────┬──────────────┘
                                     │  nightly batch
                                     ▼
                       ┌────────────────────────────┐
                       │  Adaptive optimizer (cron) │
                       │  reads audit_log +         │
                       │  historical_trips,         │
                       │  re-fits weights, writes   │
                       │  to a `weight_profiles`    │
                       │  table the agent reads     │
                       └────────────────────────────┘

External services:
  • Azure OpenAI (gpt-5.1 deployment)  — agent + counterfactual + NL→SQL
  • OpenStreetMap Nominatim            — address geocoding (rate-limited; replace with Mapbox in prod)

Health/observability (V2):
  • OpenTelemetry traces span the FastAPI request → tool calls → OpenAI call
  • Prometheus scrapes /metrics from the FastAPI pod (request rate, p95 latency, tool-call count)
  • Grafana dashboards for the dispatcher's "fleet health" view
```

For the demo, **all of this collapses into two `python` processes on `localhost`** — but no piece of the design assumes single-machine. Stateless services, externalized DB, env-config — already 12-factor.

### Data model (SQLite)

| Table | Purpose |
|---|---|
| `drivers` | id, name, lat/lng, skills (JSON), rating, trips_this_week, hours_this_week, status, total_trips |
| `trips` | id, pickup/dropoff lat-lng + addresses, required_skills (JSON), requested_time, trip_type, status |
| `assignments` | trip_id, driver_id, assigned_at, **reasoning_trace** (JSON), explanation, score_breakdown (JSON) |
| `historical_trips` | id, driver_id, trip_type, rating, completed_at — feeds `query_historical_performance` |
| `audit_log` | event_type (assigned / overridden / counterfactual / queried), details (JSON), timestamp |

### File map

| File | Responsibility |
|---|---|
| [backend.py](backend.py) | FastAPI app, all 11 routes, pydantic request models |
| [frontend.py](frontend.py) | Streamlit UI — 5 tabs (Dispatch, Drivers, Audit Log, Evals, Ask) |
| [agent.py](agent.py) | Rules engine + OpenAI tool-use loop + counterfactual orchestrator + deterministic fallback |
| [tools.py](tools.py) | The 5 agent tools + OpenAI function-call schemas + dispatcher |
| [db.py](db.py) | SQLite schema, row helpers, all CRUD primitives |
| [llm.py](llm.py) | OpenAI client wrapper, stub-safe when no `OPENAI_API_KEY` |
| [seed_data.py](seed_data.py) | 25 drivers (Faker, NYC bbox, uneven workloads), 15 historical trips, 3 demo trips |
| [evals.py](evals.py) | 10 hermetic eval scenarios with mock-patched DB |
| [requirements.txt](requirements.txt) | Loose pins (Python 3.14 friendly) |
| [PARKING_LOT.md](PARKING_LOT.md) | Deliberate scope cuts and architectural calls |

---

## Production / real-time architecture (Uber-scale)

The diagram above is the MVP. For a real ride-hailing or fleet-ops product — millions of drivers streaming GPS every 2-5 s, tens of thousands of concurrent trip requests, sub-second matching, global multi-region — this is what the system becomes. Every layer below is a **battle-tested choice**, with the canonical tool named so the design is defensible to any SRE.

```
  ┌────────────────────────────────┐   ┌────────────────────────────────┐
  │  Dispatcher console (web)      │   │  Driver mobile apps (iOS/And.) │
  │  React + Mapbox                │   │  GPS ping every 2-5 s          │
  │  🎤 Voice command stack:        │   │  Heartbeat + status            │
  │   • Browser Web Speech API     │   │  🎤 In-app voice notes →        │
  │     (ad-hoc NL queries)        │   │   OpenAI Whisper /             │
  │   • OpenAI Whisper / Azure     │   │   Azure Speech-to-Text         │
  │     Speech (dispatch commands) │   │   (high-accuracy, noisy cab    │
  │   • TTS readback (Polly /      │   │   environment)                 │
  │     ElevenLabs) for confirmation│  └────────────────┬───────────────┘
  └────────────┬───────────────────┘                    │
               │                                         │
               └─────────────────┬───────────────────────┘
                                 │  gRPC / HTTP/2  (MQTT for mobile)
                                 ▼
                      ┌──────────────────────────────────────────────┐
                      │  API Gateway  (Envoy / AWS API Gateway)      │
                      │  mTLS · rate limit · auth (OIDC / JWT)       │
                      └────────┬────────────────────┬────────────────┘
                               │                    │
                               ▼                    ▼
          ┌────────────────────────────┐   ┌──────────────────────────┐
          │  Location Ingest Service   │   │  Rider Request Service   │
          │  (Go + gRPC)               │   │  (Go + gRPC)             │
          └─────────────┬──────────────┘   └────────────┬─────────────┘
                        │                                │
                        ▼                                ▼
          ┌────────────────────────────────────────────────────────────┐
          │  Event streaming backbone                                  │
          │  Apache Kafka  (or AWS Kinesis / GCP Pub/Sub)              │
          │  topics:  driver.location   trip.requested                 │
          │           trip.assigned     trip.completed                 │
          │           driver.status     audit.events                   │
          └──┬──────────────┬─────────────────────┬────────────────┬───┘
             │              │                     │                │
             ▼              ▼                     ▼                ▼
  ┌─────────────────┐ ┌─────────────────────┐ ┌─────────────────┐ ┌──────────────┐
  │ Stream Proc.    │ │ Matching Engine     │ │ Notification    │ │ Data Lake    │
  │ Apache Flink    │ │ (Go/Rust, gRPC)     │ │ Service         │ │ Apache Hudi  │
  │ — windowed agg  │ │ — DISCO-style       │ │ — APNs / FCM    │ │ on S3        │
  │ — ETA updates   │ │   dispatch          │ │ — WebSocket     │ │ (+ Iceberg)  │
  │ — surge signal  │ │ — reads geo index   │ │   push to       │ │ Presto/Trino │
  │ — fraud detect  │ │ — calls ranker      │ │   rider/driver  │ │ for ad-hoc   │
  └───────┬─────────┘ └─────────┬───────────┘ └─────────────────┘ └──────────────┘
          │                     │
          │                     │  "top 20 drivers within 2 km"
          ▼                     ▼
  ┌───────────────────────────────────────────┐
  │  Spatial & state cache                    │
  │  Redis Cluster  + H3 hex-index            │
  │  (Uber's H3 lib — 15 resolutions, O(1)    │
  │   neighbor lookup; drop-in for S2/geohash)│
  │  GEOADD  · GEOSEARCH  · TTL 30 s per ping │
  └───────────────┬───────────────────────────┘
                  │
                  ▼
  ┌────────────────────────────────────────────────────────────────┐
  │  Ranker Service (this is where FleetMind's agent lives)        │
  │  1. Deterministic pre-rank: cost = α·ETA + β·fairness +        │
  │     γ·driver_score   (sub-10 ms, ML model via ONNX)            │
  │  2. LLM tie-break ONLY for complex cases (hazmat, VIP,         │
  │     exceptions)  —  cache by (skills, geohash, hour_bucket)    │
  │  3. Feature store pull for driver & rider features             │
  │                                                                 │
  │  Feature store:  Feast  (online: Redis; offline: Parquet/S3)   │
  │  Model serving:  Seldon Core / BentoML / NVIDIA Triton         │
  │  Model training: Michelangelo-style (Kubeflow + MLflow)        │
  └───────────────┬────────────────────────────────────────────────┘
                  │
                  ▼
  ┌────────────────────────────────────────────────────────────────┐
  │  Persistence                                                   │
  │  • Postgres (managed RDS / Cloud SQL)   — trips, users, fleets │
  │  • Cassandra / ScyllaDB                 — high-write events    │
  │     (driver_state, trip_events, audit_log)                     │
  │  • CockroachDB / YugabyteDB             — globally distributed │
  │     SQL for multi-region active-active                         │
  │  • ClickHouse                           — OLAP for dashboards  │
  └────────────────────────────────────────────────────────────────┘

  ┌────────────────────────────────────────────────────────────────┐
  │  Workflow orchestration:   Temporal  (Uber-originated Cadence) │
  │  — long-running sagas: reassignment on driver no-show,         │
  │    cancellation refunds, multi-stop trips                      │
  │                                                                 │
  │  Routing & ETA:            Valhalla / OSRM self-hosted,        │
  │                            Mapbox Directions as fallback       │
  │                            (Google Maps costly at Uber scale)  │
  │                                                                 │
  │  Observability:            Jaeger (traces), M3 (metrics),      │
  │                            ELK / OpenSearch (logs),            │
  │                            OpenTelemetry SDK everywhere        │
  │                                                                 │
  │  Feature flags / config:   LaunchDarkly / Unleash              │
  │  CI/CD:                    Argo CD + GitHub Actions            │
  │  Container orchestration:  Kubernetes (EKS/GKE),               │
  │                            service mesh: Istio or Linkerd      │
  │  CDC into data lake:       Debezium → Kafka → Hudi             │
  └────────────────────────────────────────────────────────────────┘
```

### Layer-by-layer tech justification

| Concern | Tool | Why this one |
|---|---|---|
| **Real-time ingest (10M+ events/sec)** | **Apache Kafka** | Durable, replayable, partition key = `driver_id` → in-order per driver. Uber, LinkedIn, Netflix all use it. Alternative: AWS Kinesis (managed), Pulsar (tiered storage) |
| **Stream processing** | **Apache Flink** | Stateful, exactly-once, event-time windows. Uber's choice over Spark for sub-second latency. Used for ETA recompute + surge signal + fraud detection |
| **Spatial index for "nearest drivers"** | **H3 + Redis GEO** | H3 is Uber's own hexagonal hierarchical index — O(1) neighbor lookup, 15 resolutions, no great-circle distortion. Redis GEO for the hot cache. Alternative: PostGIS (durable but slower), Google S2 |
| **Match-engine language** | **Go or Rust** | Sub-ms latency, no GC pauses (Rust) or minimal (Go). Uber rewrote critical paths from Node/Python to Go. Python is fine for the ranker, not the matcher |
| **RPC between services** | **gRPC (HTTP/2 + protobuf)** | Strong schemas, bi-directional streaming, small wire format. Uber, Google, Lyft all standardized on gRPC. REST only at the edge |
| **High-write event store** | **Cassandra / ScyllaDB** | Driver location events, trip events, audit log — append-only, massive write throughput, tunable consistency. Scylla is C++ rewrite, 10× faster, drop-in compatible |
| **Transactional DB** | **Postgres** (managed) | Trips, users, fleets — ACID needs. Augment with **CockroachDB** or **YugabyteDB** for multi-region active-active |
| **Analytics / OLAP** | **ClickHouse** | Columnar, sub-second over billions of rows, the cheapest $/query at scale. For the fleet-ops dashboard. Alternative: Pinot (real-time OLAP, Uber uses it) |
| **Data lake format** | **Apache Hudi** on S3 | Uber-originated — upserts + incremental queries on S3. Keeps a queryable history of every trip + every driver-ping. Alternative: Iceberg (Netflix), Delta Lake (Databricks) |
| **Ad-hoc SQL over the lake** | **Presto / Trino** | Query Hudi/Iceberg directly, no ETL. For data scientists exploring historical patterns |
| **ML feature store** | **Feast** | Online (Redis) + offline (Parquet) with guaranteed consistency between training and serving. Open source, used at scale at Gojek, Robinhood |
| **Model serving** | **Seldon Core** / **BentoML** / **NVIDIA Triton** | K8s-native inference, autoscaling, A/B testing, shadow traffic. Triton if GPU-bound (vision/LLM); Seldon/BentoML for tabular |
| **LLM serving (in-house)** | **vLLM** / **TensorRT-LLM** | Continuous batching, paged attention — 10-20× throughput vs naive serving. For self-hosted open models. Keep Azure OpenAI as the managed option |
| **Speech-to-text (dispatcher)** | **Browser Web Speech API** for ad-hoc, **OpenAI Whisper** / **Azure AI Speech** / **Deepgram** for command-grade | Web Speech is free + on-device but Chrome-only and routes through Google. For business-critical voice dispatch you want server-side STT with confidence scores, custom vocab (driver/location names), and SLA. Deepgram has the lowest streaming latency (~300 ms) |
| **Text-to-speech (readback)** | **AWS Polly** / **ElevenLabs** / **Azure TTS** | "Assigning trip T-447 to driver D-019, ETA 6 minutes." Closes the loop hands-free for dispatchers on a noisy floor. Polly is cheapest; ElevenLabs sounds natural |
| **Voice activity / wake word** | **Picovoice Porcupine** | "Hey FleetMind…" wake-word so the mic isn't always-on. On-device, no cloud. Works on the dispatcher console + driver tablet |
| **Workflow orchestration** | **Temporal** | Durable workflows for multi-step sagas (driver no-show → retry → refund). Uber-originated as Cadence. Alternative: Airflow (batch-only) |
| **Routing / ETA** | **Valhalla** or **OSRM** (self-hosted) | Google Maps breaks the budget at Uber-scale requests. OSM-based, tile-sharded, deployable per region. Uber has a fork of Graphhopper internally |
| **Distributed tracing** | **Jaeger** (+ **OpenTelemetry** SDK) | Uber-originated. Every request gets a trace ID; follow it across 40 microservices |
| **Metrics** | **M3** (or **Prometheus** + **Thanos**) | M3 is Uber's — billions of time series. Prometheus for smaller fleets |
| **Logs** | **OpenSearch** (or ELK) | Centralized, searchable, retention tiers |
| **Container orchestration** | **Kubernetes** (EKS / GKE) + **Istio** | De facto standard; Istio for mTLS, traffic shifting, circuit breaking |
| **CI/CD** | **Argo CD** + GitHub Actions | GitOps — cluster state = what's in Git |
| **Feature flags** | **LaunchDarkly** / **Unleash** | Ship matching-algorithm changes dark, canary 1% of trips, auto-rollback on regression |

### Where FleetMind's pieces map in this world

| MVP piece (today) | Production equivalent |
|---|---|
| `agent.py` rules engine | Dedicated **Filter Service** (Go, gRPC) reading Redis geo-index + skill bitmap |
| `agent.py` LLM tool-use loop | **Ranker Service** — ONNX-exported gradient-boosted model for the 99% of trips; LLM call only for exception routes (hazmat, VIP, multi-stop) with Redis cache keyed on `(skills, geohash, hour_bucket)` |
| `tools.py` per-candidate queries | Batch-vectorized feature lookup from **Feast online store** (1 RTT for all candidates, not N) |
| SQLite `drivers.lat/lng` | Redis GEO + H3 index, driver-ping-refreshed every 2-5 s |
| SQLite `audit_log` | Kafka `audit.events` topic → Hudi table on S3; the operational store is a compacted Cassandra partition |
| Streamlit UI | React + Mapbox for the manager console; native mobile for drivers |
| Browser Web Speech API on the Ask tab | Production voice stack: **Deepgram** or **Whisper** for STT (server-side, custom vocab of driver IDs and street names) + **Picovoice Porcupine** wake word + **AWS Polly / ElevenLabs** TTS readback. Same UX, much higher accuracy in noise. |
| Single FastAPI process | 15-20 microservices behind Envoy, deployed via Argo CD to a multi-region K8s fleet |
| `evals.py` | Offline eval pipeline in **MLflow** + shadow-traffic A/B via LaunchDarkly before any ranker change goes live |

### Real-time SLAs this architecture meets

| Operation | Target p95 | How |
|---|---|---|
| Driver location ingest → geo-index updated | < 2 s | Kafka → Flink → Redis GEO in one hop |
| Trip request → assignment sent to driver | < 800 ms | Filter (Redis) 20 ms + Ranker (ONNX) 30 ms + Notify (WebSocket) 50 ms + network |
| Surge price recomputed | < 30 s | Flink sliding window over `trip.requested` / `driver.status` |
| Full audit queryable in dashboards | < 1 min | CDC → Kafka → Hudi compaction; ClickHouse materialized view refresh |
| Multi-region failover | < 90 s | CockroachDB majority quorum across 3 regions; stateless services spin up from warm K8s pools |

### What you'd invest in first (if given $1M and 3 engineers)

1. **Kafka + Flink + Redis-geo** pipeline — unlocks everything else. Without real-time location, nothing scales.
2. **Filter + Ranker split** — deterministic filter in Go, ML ranker behind ONNX. Get the LLM out of the 800 ms critical path; reserve it for exception trips only.
3. **Feast feature store** — so the same features feed training and online scoring. Skip this and you get training-serving skew (the #1 cause of production ML regressions).
4. **Temporal for sagas** — as soon as you have multi-step trip lifecycles (cancellations, reassignments, refunds), hand-rolled state machines will break.
5. **Jaeger + OTel from day one** — distributed tracing is un-retrofittable. Add it before you have 10 services, not after.

The MVP's modules were designed so that each one has a clear production counterpart — nothing is a dead end.

---

## Tech stack

- **Python 3.11+** (built and tested on 3.14)
- **FastAPI + Uvicorn** — async backend
- **Streamlit** — single-file demo UI
- **SQLite** — single-file persistence
- **Azure OpenAI / OpenAI** (`gpt-5.1` / `gpt-4o-mini`) — agentic tool-use loop, counterfactual diff, NL→SQL
- **Pydeck (deck.gl)** — live NYC fleet map with drivers, pickup/dropoff, assignment arc
- **Plotly** — score radar, workload bubble chart
- **OpenStreetMap Nominatim** — free address geocoding for custom trips
- **streamlit-mic-recorder** — 🎤 voice input on the Ask tab via the **browser Web Speech API** (no API key, on-device)
- **Faker** — synthetic seed data

The brief lists Azure OpenAI / React / Milvus / Postgres — all swappable behind the existing modules. See [PARKING_LOT.md](PARKING_LOT.md) for the rationale on each.

---

## Run it

**One-time setup** (in `C:\Users\Participant\Downloads\Trip Assignment`):
```bash
pip install -r requirements.txt
python seed_data.py
```

Optional — set your OpenAI key for the real agent + NL query (without it, a deterministic scorer runs and the demo still works end-to-end):
```bash
echo OPENAI_API_KEY=sk-your-key-here > .env
```

**Terminal 1 — backend** (use port 18080 to avoid conflicts with common dev servers):
```bash
python -m uvicorn backend:app --port 18080 --reload
```
Verify: `curl http://localhost:18080/` should return `{"service":"FleetMind","status":"ok"}`.

**Terminal 2 — frontend** (point Streamlit at the backend, then launch):

PowerShell:
```powershell
$env:FLEETMIND_API = "http://localhost:18080"
streamlit run frontend.py
```

cmd.exe:
```cmd
set FLEETMIND_API=http://localhost:18080
streamlit run frontend.py
```

Git Bash / macOS / Linux:
```bash
FLEETMIND_API=http://localhost:18080 streamlit run frontend.py
```

Open the URL Streamlit prints (default http://localhost:8501). Sidebar should show "✅ Backend online".

**One-click on Windows:** double-click [run.bat](run.bat) — it opens both servers in separate windows.

### Troubleshooting

- **"Backend offline" in the sidebar** → terminal 1 is not running, or you forgot to set `FLEETMIND_API` in terminal 2 before `streamlit run`.
- **`[winerror 10048]` on backend start** → port 18080 already in use. Pick another (e.g. `--port 8210`) and update `FLEETMIND_API` to match.
- **`ModuleNotFoundError`** → run `pip install -r requirements.txt` again; ensure you're in the project directory.
- **`fleetmind.db` empty / "No drivers seeded"** → run `python seed_data.py`.
- **`uvicorn: command not found`** → use `python -m uvicorn ...` (already in the snippet above).

---

## Demo path (5 minutes)

1. **Dispatch** → "Use a seeded demo trip" → pick `T-001` (JFK, night) → **Assign this trip**. Watch the trace stream on the right.
2. Scroll to **Counterfactual Explorer** → *"What if assigned driver was unavailable?"* → diff explanation appears.
3. **Drivers** tab → workload bar chart with mean line — the fairness signal the agent uses.
4. **Evals** tab → **Run all** → 10/10 green.
5. **Ask** tab → *"Which 5 drivers have the highest workload?"* (requires API key).

---

## API reference

| Method | Path | Description |
|---|---|---|
| `GET`  | `/` | Health check |
| `POST` | `/trips/request` | Create trip and run agent → returns assignment + trace |
| `GET`  | `/trips?status=` | List trips, optionally filter by status |
| `GET`  | `/trips/{id}` | Trip detail + most recent assignment |
| `POST` | `/trips/{id}/assign` | Run agent on an already-pending trip |
| `POST` | `/trips/{id}/counterfactual` | Re-run with `{scenario_type, params}` |
| `POST` | `/trips/{id}/override` | Manager reassigns; logs to audit |
| `GET`  | `/drivers` | List all drivers |
| `GET`  | `/drivers/{id}` | Single driver |
| `POST` | `/query` | Natural-language question → SQL → answer |
| `GET`  | `/evals/run` | Run the 10 scenarios → pass/fail rows |
| `GET`  | `/audit/recent?limit=` | Last N audit events |

Interactive docs at http://localhost:8000/docs.
