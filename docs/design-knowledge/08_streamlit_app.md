# 08 — Streamlit in Snowflake app (Container Runtime)

| | |
|---|---|
| **Last updated** | 2026-11-28 (all five panels live and verified; Agent Chat traced end to end: 0.1406 cr per two-tool turn) |
| **Plan** | `docs/plans/06_streamlit_app.md` (gates S0–S3, P1–P5, raw results) |
| **Object** | `RENTAL_OPS.GOLD.AVELTO_OPS_APP` on compute pool `AVELTO_APP_POOL` |

## 1. What it is

A single Streamlit in Snowflake (SiS) app, "Avelto Rental Ops", which gives the project's Gold-layer
objects one user interface. Five panels are stacked top to bottom:

| # | Panel | Backed by | Kind of call |
|---|---|---|---|
| 1 | KPI Tiles | `GOLD.fact_reservations`, `dim_cars`, `dim_branches` | plain SQL (warehouse) |
| 2 | Ticket Triage | `GOLD.support_tickets_enriched` (AI_CLASSIFY category, AI_SENTIMENT label precomputed in Silver) | plain SQL |
| 3 | Policy Search | `GOLD.policy_search` (Cortex Search) | search query (query embedding + serving) |
| 4 | Ask Avelto | Cortex Analyst over `GOLD.avelto_semantic_view` (REST), generated SQL shown next to the answer | 1 Analyst message (≈ 0.067 cr, primer §6) + SQL |
| 5 | Agent Chat | `GOLD.avelto_agent` via the Cortex Agents REST API, streamed, multi-turn | agent run (≈ 0.17 cr per multi-step question, doc 07) |

*(History: on 2026-11-24 only the shell existed.)* Since 2026-11-28 all five panels are wired and verified by the user.

## 2. Container runtime vs warehouse runtime

SiS has two runtimes. The user asked for the container runtime. The comparison below shows why it
fits this app, and what it costs us.

| | Warehouse runtime (`SYSTEM$WAREHOUSE_RUNTIME`, default) | **Container runtime (`SYSTEM$ST_CONTAINER_RUNTIME_PY3_11`)** |
|---|---|---|
| Where the Python runs | on the query warehouse, a personal instance per viewer | one long-running process on a **compute pool** (SPCS), shared by all viewers |
| SQL | same warehouse | `QUERY_WAREHOUSE` (COMPUTE_WH) |
| Packages | Snowflake Anaconda channel | uv: `requirements.txt` / `pyproject.toml`, but **no index by default** (needs the `snowflake.snowpark.pypi_shared_repository` artifact repo or a PyPI EAI) |
| Session | `get_active_session()` | `st.connection("snowflake").session()`; `get_active_session()` not usable |
| `st.cache_data` | per viewer session | **shared across all viewers** (good for KPI tiles) |
| REST APIs (Analyst, Agents) | `_snowflake.send_snow_api_request` | no `_snowflake`; use `requests` + OAuth token from `/snowflake/session/token` |
| Streaming | limited | normal Streamlit (`st.write_stream`), which is why Agent Chat is planned here |
| Idle stop | sleep timer | **no sleep timer**; process ends 3 days after the last viewer |
| Cost driver | warehouse time while open (X-Small 1 cr/h) | pool node time while the service runs (CPU_X64_XS ≈ 0.06 cr/h, rate to confirm) + warehouse per query |

The trade-off: per minute the container is much cheaper, but it runs all the time unless someone
stops it. Section 4 covers that.

## 3. Deployment

```
src/streamlit/avelto_ops_app/*  --snow stage copy-->  @GOLD.streamlit_src/avelto_ops_app/
       --CREATE OR REPLACE STREAMLIT ... FROM (files copied at create)-->  VERSION$n
       --ALTER STREAMLIT ... ADD LIVE VERSION FROM LAST-->  live
```

- `scripts/deploy_streamlit_app.sh` runs `01_app_infra.sql` (pool + stage, IF NOT EXISTS), uploads
  every file under `src/streamlit/avelto_ops_app/`, then runs `02_avelto_ops_app.sql`. Use
  `--skip-infra` for code-only redeploys.
- A code change is deployed by rerunning the script: `CREATE OR REPLACE` copies the files again.
  A stage upload alone does not change the running app.
- **A `pyproject.toml` is mandatory** (found 2026-11-27): without it the app fails at load with "Installing
  dependencies failed because the pyproject.toml file does not exist". The docs describe the file as optional, and
  DESCRIBE shows `default_packages = python==3.11.*, snowflake-snowpark-python, streamlit`.
- **uv always needs an index**, even when the listed packages are preinstalled. With no index the load fails with a DNS
  error on `pypi.org/simple/streamlit/` (the container has no egress). Fix: `ARTIFACT_REPOSITORIES =
  (snowflake.snowpark.pypi_shared_repository)`, Snowflake's PyPI proxy. It needs no EAI, but it needs the database role
  `SNOWFLAKE.PYPI_REPOSITORY_USER` (ACCOUNTADMIN has it). With an artifact repository the app can't also use an EAI.
  That's fine here: Analyst and Agents are Snowflake's own REST APIs.
- **Unpinned resolution is very slow:** first install through the shared repository: "Resolved 59 packages in 11m 45s"
  (2026-11-27), then ~95 MiB of wheels (pyarrow 52.5 MiB). While uv runs, the container is READY but Streamlit isn't
  serving, and Snowsight shows a misleading "Unable to connect to the Snowflake backend … SYSTEM$ALLOWLIST()". Check with
  `SELECT SYSTEM$GET_SERVICE_LOGS('<db>.<schema>.<service>', 0, '<container>', 150)`. The service name is
  `STPLATSTREAMLIT…`, from `SHOW SERVICES IN COMPUTE POOL`. The query needs the warehouse.
- **Exact top-level pins roughly halve resolution** (6m 30s vs 11m 45s, same 59 packages). Every container start pays this cost
  (after each redeploy or pool resume), so a redeploy-to-usable cycle is ≈ 7 min on a warm node and ≈ 12 min after a cold start.
- **Never ship a `uv.lock`.** It records absolute `files.pythonhosted.org` wheel URLs. uv skips resolution and downloads from them
  directly, which bypasses the proxy, so it fails on DNS in a retry loop (tested 2026-11-27).
- **The stage must mirror the repo.** `CREATE STREAMLIT … FROM` copies everything in the folder, so a file deleted locally stays
  live until it's removed from the stage. The deploy script runs `REMOVE @…/avelto_ops_app/` before uploading.
- **Snowsight caches error pages:** after a redeploy, open the app URL fresh. The retry button on an old error page can show the
  dead service's error.

## 4. Cost control: the lifecycle trap

- The app is a **service** on `AVELTO_APP_POOL`. Opening it in Snowsight resumes the pool
  (`AUTO_RESUME = TRUE`). The service then runs until **3 days after the last viewer**.
- `AUTO_SUSPEND_SECS = 1800` (user choice) only applies when **no** service runs on the pool. It
  is a backstop, not the main control.
- **Main control:** after each review, run `ALTER COMPUTE POOL AVELTO_APP_POOL SUSPEND`.
  **An open browser tab resumes the pool again** (auto-resume, seen 2026-11-28: STOPPING → ACTIVE). For a reliable stop, run
  `SET AUTO_RESUME = FALSE` before `SUSPEND`, and `SET AUTO_RESUME = TRUE` (or `RESUME`) at the start of the next session.
  The state at 2026-11-28 wrap-up was exactly that, with `POLICY_SEARCH` serving and indexing suspended too (plan 06 §3a).
  Left running for 3 days, the app would cost ≈ 3 × 24 × 0.06 ≈ 4–5 cr, the whole monthly
  warehouse monitor budget (the monitor does not cover compute pools).
- **Cold start ≈ 5 min.** Resuming a suspended dedicated pool provisions a new node and pulls the runtime image
  (2026-11-27: service created 20:32:10, container READY 20:37:00). Snowsight stops waiting before that and shows
  "The selected compute pool is unable to start your app … pool is full … account limits". The message is
  misleading. Check `SHOW SERVICES IN COMPUTE POOL AVELTO_APP_POOL` + `SHOW SERVICE CONTAINERS IN SERVICE <svc>`;
  once the container is READY, reload. This is the cost of suspending after each review: every session starts
  with a ~5 min wait. Keeping the pool warm would avoid it, at ≈ 1.4 cr/day.
- `SHOW STREAMLITS` has a column `idle_auto_shutdown_time_seconds` (value `None`). It may be a
  per-app idle shutdown, which would be better than suspending by hand. It is not covered in the docs
  read on 2026-11-24, so check it before relying on it.

- **Actuals (ACCOUNT_USAGE, reconciled 2026-11-28):** pool `AVELTO_APP_POOL` 0.2097 cr in total. 11-24 08:00–10:00 PST
  0.030 cr: the app was opened once, outside these sessions. 11-27 21:00–24:00 PST 0.180 cr for ≈ 3 h ACTIVE, ≈ 0.06 cr/h, which
  matches the CPU_X64_XS estimate. Ticket AI_SENTIMENT (300 rows, one query) billed **0.0752 cr**, ~4× my "< 0.02 cr" estimate:
  budget AI_SENTIMENT at ≈ 0.25 cr per 1,000 short texts, not per token.

## 5. Decision log

| # | Date | Decision | Evidence / alternatives |
|---|---|---|---|
| S-D1 | 2026-11-24 | Dedicated pool `AVELTO_APP_POOL`: CPU_X64_XS, 1 node, auto-suspend 1800 s (user: "smaller pool, auto-suspend after 30 mins") | Rejected: `SYSTEM_COMPUTE_POOL_CPU` (exists, CPU_X64_S, max 150 nodes, shared with system workloads, 3 apps/node). It needs no DDL, but it is larger and you can't suspend it for this app alone |
| S-D2 | 2026-11-24 | App and stage in `GOLD` (serving layer) | Alternative: separate `APP` schema. Cleaner grants, but one more schema for a single object |
| S-D3b | 2026-11-27 | Exact top-level pins, no `uv.lock` (lock tested and rejected: absolute PyPI URLs bypass the proxy). Pins: resolution 11m 45s → 6m 30s. Alternatives not yet tried: pinning all 59 packages; a private index whose URL could be locked against |
| S-D3 | 2026-11-24, revised twice 2026-11-27 | *(history: (1) no dependency file → "pyproject.toml does not exist"; (2) pyproject with preinstalled packages, no index → DNS error on pypi.org.)* Now: `pyproject.toml` + artifact repository `snowflake.snowpark.pypi_shared_repository` (user approved); no EAI. Rejected: empty `dependencies = []` (undocumented, blocks later packages); PyPI EAI (needs network rule + integration; the shared repo is the documented default) | Preinstalled Streamlit + Snowpark + `requests` cover the shell, SQL panels and REST calls. Revisit if a panel needs `snowflake.core` or another package |
| S-D4 | 2026-11-24 | Panels stacked vertically in the order KPI, Triage, Search, Ask, Agent (user spec) | My proposal of a KPI row + tabs (chat panels need height) was superseded by the user's layout |
| S-D5 | 2026-11-24 | Code in `src/streamlit/avelto_ops_app/`; deploy via explicit SQL + `snow stage copy` | `snow streamlit deploy` + `snowflake.yml` rejected: container-runtime fields unverified in our CLI, and the repo rule is that SQL in `src/` is the record |
| S-D6 | 2026-11-24 | Explicit pool suspend after each review | See §4 |
| S-D7 | 2026-11-24 | "Ask Avelto" = Cortex Analyst over the semantic view, with SQL shown (user spec) | My S0 draft had it on `GOLD.answer_policy_question` (policy RAG). That procedure is not in the app for now |
| P-D1 | 2026-11-24 | Utilization by branch = rented car-days of reservations picked up at the branch ÷ (cars with `current_branch_id` = branch × days in the reservation date range), labelled "approx." (user: "recommended options") | Rejected: (b) `dim_branches.capacity` × days, because capacity is parking slots, not cars; (c) share of offered categories with ≥ 1 rental, because it is not a time measure. Known bias: `current_branch_id` is a snapshot, and 1,818 of 2,000 rentals are one-way, so cars move between branches |
| P-D4 | 2026-11-27 | Ask Avelto: non-streaming Analyst call (one JSON reply), single-turn, cache per question; the app runs the generated SQL itself (owner's rights, LIMIT 1000) and shows it side by side | Streaming Analyst rejected: the SQL arrives in a single event anyway, and the answer text is short. Multi-turn left to P5 (the agent) |
| P-D5 | 2026-11-28 | Agent Chat: stream SSE into `st.write_stream`; stateless multi-turn (last 3 exchanges re-sent as messages); no cache | Threads API (`thread_id` / `parent_message_id`) rejected for now: it needs a thread-create call and stored ids, while stateless history is enough for a demo chat. Unbounded history rejected: tokens grow with every turn (≈ 0.17 cr/turn already) |
| P-D3 | 2026-11-27 | Policy Search uses SQL `SEARCH_PREVIEW` from Snowpark, shows `chunk_text`, top k default 5, runs only on form submit; reranker score shown as a relative detail | Rejected: the `snowflake.core` Python `Root` search API (an extra package means a longer uv resolve on every start); showing `search_text` (it contains the doc2query questions, which are not policy); a score cut-off (Phase 2a: held-out AUC 0.62, no threshold works; the score is also not monotonic in the final rank) |
| P-D2 result | 2026-11-27 | Ran: 300 tickets, ≈ 9K tokens; neutral 174, negative 87, positive 39 (reviews for comparison: 301 / 1,400 negative). Input = redacted text, so no PII goes to the model again. Triage loads all 300 rows once and filters client-side (no per-filter query) | Alternative: SQL per filter change, rejected because each change would resume the warehouse |
| P-D2 | 2026-11-24 | Ticket sentiment = new Silver CTAS `SILVER.support_ticket_sentiment` (ticket_id + `AI_SENTIMENT` label, ~300 calls, once), joined into `GOLD.support_tickets_enriched`. Shown as a label (user: "recommended options") | Rejected: rebuilding `SILVER.support_tickets_enriched`, which would re-run AI_CLASSIFY + AI_REDACT on 300 rows; a numeric −1..1 score from legacy `SNOWFLAKE.CORTEX.SENTIMENT`, which may be blocked like `EMBED_TEXT_*`, and which differs from the reviews' AI_SENTIMENT label |

## 6. Implementation map

| What | Object | File |
|---|---|---|
| Compute pool | `AVELTO_APP_POOL` (account-level) | `src/streamlit/01_app_infra.sql` |
| App source stage | `RENTAL_OPS.GOLD.STREAMLIT_SRC` (folder `avelto_ops_app/`) | `src/streamlit/01_app_infra.sql` |
| App | `RENTAL_OPS.GOLD.AVELTO_OPS_APP`, artifact repo `SNOWFLAKE.SNOWPARK.PYPI_SHARED_REPOSITORY` | `src/streamlit/02_avelto_ops_app.sql` |
| App code | `streamlit_app.py` (shell: 5 bordered panels) | `src/streamlit/avelto_ops_app/streamlit_app.py` |
| Dependencies | uv project (mandatory in container runtime) | `src/streamlit/avelto_ops_app/pyproject.toml` |
| Deploy | — (clears the stage folder, uploads, CREATE OR REPLACE + live version) | `scripts/deploy_streamlit_app.sh` |
| P1 KPI Tiles | queries `KPI_SQL`, `UTIL_SQL` on `fact_reservations`, `dim_cars`, `dim_branches`; `st.cache_data(ttl=3600)` shared | `src/streamlit/avelto_ops_app/streamlit_app.py` (`render_kpi_panel`) |
| P2 sentiment (Silver AI) | `RENTAL_OPS.SILVER.support_ticket_sentiment` (ticket_id, sentiment label) | `src/silver-layer-code/semi-structured-data/03_support_ticket_sentiment.sql` |
| P2 Gold column | `GOLD.support_tickets_enriched.ai_sentiment` (LEFT JOIN, DT kept SUSPENDED) | `src/gold-layer-code/semi-structured-data/01_support_tickets_enriched.sql` |
| REST helper | `rest_headers()`, `rest_url()`: token `/snowflake/session/token` (Bearer + OAUTH), host `SNOWFLAKE_HOST` | `streamlit_app.py` |
| P4 Ask Avelto | `ask_analyst()` → `/api/v2/cortex/analyst/message` with `semantic_view`; `run_generated_sql()` (closing paren on its own line, LIMIT 1000) | `streamlit_app.py` (`render_ask_panel`) |
| P5 Agent Chat | `agent_stream()` + `sse_events()` → `/api/v2/databases/RENTAL_OPS/schemas/GOLD/agents/AVELTO_AGENT:run` (stream) | `streamlit_app.py` (`render_agent_panel`) |
| P3 Policy Search | `policy_search_sql()` → `SEARCH_PREVIEW` (constant-argument literal), `st.form`, cache per (question, k) | `src/streamlit/avelto_ops_app/streamlit_app.py` (`render_search_panel`) |
| P2 Ticket Triage | `TICKETS_SQL` (all 300 rows, shared cache), pandas filters on sentiment / category / count | `src/streamlit/avelto_ops_app/streamlit_app.py` (`render_triage_panel`) |

## 6b. Verifying an agent turn made from the app

The app writes one `AGENT_TURN` JSON line per turn to stdout. It holds the request id, tools, SSE event counts and token usage,
never chat text or the token. That line joins three Snowflake sources:
1. **Container log:** `SELECT SYSTEM$GET_SERVICE_LOGS('RENTAL_OPS.GOLD.<STPLATSTREAMLIT…>', 0, '<stplatstreamlit…>', 500)`.
2. **Trace:** `manual-validations/agent-observability.sql` §4a, matched on `request_id`. App-made runs are traced (27 events for one turn).
3. **Billing:** `ACCOUNT_USAGE.CORTEX_AGENT_USAGE_HISTORY` by `request_id`. On 2026-11-28 it arrived within minutes.

First verified turn (2026-11-28): a two-part question took 6 planning steps and 30 s, made 5 policy searches and 3 SQL attempts
(2 failed, 1 error correction), used 185,180 tokens and cost **0.1406 cr**. The agent over-calls search, which is a finding for doc 06 and
is not changed here. The agent's own SQL runs as the app's service user on COMPUTE_WH, with the query text redacted in the history.

## 7. Open items

- *(done)* S2 visual check; suspending the pool stops the app service (verified 2026-11-27: SUSPENDED, 0 services).
- Agent Chat does not render the agent's `response.warning` (4 in the verified turn), `response.table`, citations (`response.text.annotation`) or suggested queries yet.
- `run_id` is not under `response.metadata`; find its real location (the request id is enough for joins).
- Pool auto-suspend: still IDLE about 50 min after the last service went away on 2026-11-28, past the 1800 s auto-suspend; check how that interacts with a SiS app.
- Agent over-calls search (5 calls for one policy part): tune the agent instructions (doc 06), separately.
- `idle_auto_shutdown_time_seconds`: check what it does (§4).
- *(done)* P5 endpoint, SSE events and host checked against the docs and verified live.
- Compute pool credits are outside the `RENTAL_OPS_MONTHLY` warehouse monitor; only the 10 cr account budget (alerts only) sees them.
