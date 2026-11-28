# 06 — Streamlit in Snowflake app (Container Runtime): Avelto Rental Ops

| | |
|---|---|
| **Date** | 2026-11-24 |
| **Branch** | `feat/setup-streamlit-app` |
| **Scope** | One SiS app on the **container runtime**, five panels stacked top to bottom: KPI Tiles, Ticket Triage, Policy Search, Ask Avelto, Agent Chat. S1/S2 = empty shell; P1–P5 wire one panel each |
| **Status** | **Done 2026-11-28**: S0–S3 and P1–P5 deployed and user-verified; P5 verified end to end (app log, trace, billing 0.1406 cr). Follow-ups in doc 08 §7 |
| **Working mode** | One gate at a time; files + DDL shown and approved before running; results reviewed before the next gate |

## 1. Readiness facts (S0, checked 2026-11-24, metadata only, ≈ 0 cr)

| Check | Result |
|---|---|
| `SHOW COMPUTE POOLS` | `SYSTEM_COMPUTE_POOL_CPU` exists (CPU_X64_S, min 1 / max 150, auto-suspend 600 s, SUSPENDED); also `SYSTEM_COMPUTE_POOL_GPU`. So SPCS is enabled on this account |
| `DEFAULT_STREAMLIT_COMPUTE_POOL` | `SYSTEM_COMPUTE_POOL_CPU` (default value) |
| `SHOW STREAMLITS IN ACCOUNT` | none |
| External access integrations | none |
| Stages in `GOLD` | none |
| `SHOW CORTEX SEARCH SERVICES` (GOLD) | `POLICY_SEARCH` indexing ACTIVE, serving ACTIVE; search column `SEARCH_TEXT`, attribute `DOCUMENT_TYPE`; columns incl. `CHUNK_ID, DOCUMENT_TITLE, SECTION_HEADER, CHUNK_TEXT` |

Docs facts (docs.snowflake.com: create-streamlit, runtime-environments, dependency-management, secrets-and-configuration, limitations, billing, sleep-timer):

- `RUNTIME_NAME = 'SYSTEM$ST_CONTAINER_RUNTIME_PY3_11'` (only container runtime; Python 3.11). App code runs on the
  **compute pool**; SQL it issues runs on `QUERY_WAREHOUSE` (required, or the app won't run).
- `FROM` = internal named stage path; files are **copied at CREATE time**. App is not live until
  `ALTER STREAMLIT … ADD LIVE VERSION FROM LAST` (or the owner opens it in Snowsight).
- Dependencies: uv, `requirements.txt` or `pyproject.toml`. **No package index by default**; needs the
  `snowflake.snowpark.pypi_shared_repository` artifact repository or a PyPI EAI. Streamlit (≥ 1.50), Snowpark and
  `requests` are preinstalled.
- Session: `st.connection("snowflake").session()`; `get_active_session()` is **not** usable. No `_snowflake` module.
  `st.cache_data` is shared across all viewers. Owner's rights by default.
- `st.set_page_config(page_title / page_icon / menu_items)` unsupported (`layout="wide"` is fine).
- REST calls (Cortex Analyst documented; Cortex Agent `:run` by inference) use the token in
  `/snowflake/session/token` with `Authorization: Bearer …` + `X-Snowflake-Authorization-Token-Type: OAUTH`.
- **Lifecycle / cost trap:** the app is a long-running service. Only after **3 days without viewers** does the
  Streamlit process stop and the pool suspend per its `AUTO_SUSPEND_SECS`. **Sleep timers are not supported.**
- Not stated in the docs read: GA vs preview status, trial-account rules. S2 deploy is the real test.

## 2. Design

### 2.1 Decisions

| # | Decision | Choice | Alternatives / why |
|---|---|---|---|
| S-D1 | Compute pool | **User 2026-11-24: smaller dedicated pool, auto-suspend 30 min.** `AVELTO_APP_POOL`: `CPU_X64_XS`, 1/1 nodes, `AUTO_SUSPEND_SECS=1800`, `INITIALLY_SUSPENDED=TRUE` | `SYSTEM_COMPUTE_POOL_CPU` (CPU_X64_S, shared, max 150 nodes) rejected: larger, and suspending it is blunt. **Caveat:** auto-suspend only fires when no service runs on the pool; the app service lives until 3 days after the last viewer, so the explicit suspend (S-D6) is the real control |
| S-D2 | Object location | `RENTAL_OPS.GOLD.avelto_ops_app` + stage `RENTAL_OPS.GOLD.streamlit_src` (folder `avelto_ops_app/`) | Serving layer = GOLD (like the agent and `answer_policy_question`). Separate `APP` schema: cleaner grants, but one more schema for one object |
| S-D3 | Dependencies | No dependency file for the shell (preinstalled Streamlit + Snowpark + `requests`) → no artifact repository, no EAI. Revisit per panel | P3 can use SQL `SEARCH_PREVIEW` or Snowpark's `Root` API (in `snowflake.core`, which may not be preinstalled: check at P3) |
| S-D4 | Layout | **User 2026-11-24: panels stacked top to bottom** in the order KPI Tiles, Ticket Triage, Policy Search, Ask Avelto, Agent Chat; each a bordered container | Tabs / 2×2 grid (my earlier proposal) superseded |
| S-D5 | File location | **User 2026-11-24:** app code `src/streamlit/avelto_ops_app/`; DDL `src/streamlit/01_app_infra.sql`, `02_avelto_ops_app.sql`; deploy `scripts/deploy_streamlit_app.sh` | Explicit SQL + `snow stage copy` instead of `snow streamlit deploy` (container-runtime fields unverified in our CLI; "SQL in src/ is the record") |
| S-D6 | Cost control | After each review: `ALTER COMPUTE POOL AVELTO_APP_POOL SUSPEND` (S2 verifies this stops the app service) | Relying on the 3-day idle stop ≈ 3 days of pool time per opening |
| S-D7 | Ask Avelto meaning | **User 2026-11-24: Ask Avelto = Cortex Analyst over `GOLD.avelto_semantic_view`**, generated SQL shown next to the answer | My S0 panel map had it on `answer_policy_question` (policy RAG); superseded. The policy RAG proc is not in the app for now |

### 2.2 Panel specs (user 2026-11-24) and implementation notes

| Gate | Panel | Spec | Implementation | Per-use cost |
|---|---|---|---|---|
| P1 | **KPI Tiles** (top) | Read directly from Gold: total revenue, utilization by branch, one-way rental share (customer-facing) | Revenue = `SUM(fact_reservations.total_amount_usd)` (semantic view check value 1,514,210.12). One-way share = `COUNT_IF(pickup_branch_id <> return_branch_id) / COUNT(*)` (check: 1818 / 2000 = 90.9 %). **Utilization: no definition in Gold yet → Q1.** One query, `st.cache_data(ttl=…)` shared across viewers | 1 warehouse burst per cache miss |
| P2 | **Ticket Triage** | Most recent tickets with AI_CLASSIFY category and AI_SENTIMENT score | `GOLD.support_tickets_enriched` ordered by `created_date DESC` (date only, tie-break `ticket_id DESC`), `st.dataframe`. **Tickets have no AI_SENTIMENT column today** (only reviews do, as a label) → Q2: needs a Silver AI step (CLAUDE.md: AI only in Silver CTAS), then a Gold DT update | Warehouse burst per cache miss; one-off AI for ~300 tickets |
| P3 | **Policy Search** | Text box → `GOLD.policy_search`, top-ranked chunks | `SNOWFLAKE.CORTEX.SEARCH_PREVIEW('RENTAL_OPS.GOLD.POLICY_SEARCH', json)` via Snowpark, columns `chunk_id, document_title, section_header, chunk_text`, limit 5 (Phase 3: top 3–5). Query is embedded with arctic-embed-l-v2.0 (user-provided vectors) | 1 query embedding + warehouse |
| P4 | **Ask Avelto** | NL question → Cortex Analyst over `avelto_semantic_view`; SQL next to answer | REST `POST /api/v2/cortex/analyst/message` with `semantic_view`, session token; run returned SQL on COMPUTE_WH; `st.columns`: answer/result table left, SQL right. Known limit: no time dimension | 1 Analyst message + warehouse |
| P5 | **Agent Chat** | Multi-turn chat via Cortex Agents REST API, streamed | `POST /api/v2/databases/RENTAL_OPS/schemas/GOLD/agents/AVELTO_AGENT:run` with `stream: true`, `requests(stream=True)` SSE parse → `st.write_stream`; history in `st.session_state`, sent back as `messages`. Endpoint, event names and host URL inside the container are **verified against the docs at P5** (inference so far). Agent budget 60 s / 16k tokens per turn | ≈ 0.17 cr per multi-step question (plan 04 estimate) |

All Gold DTs stay SUSPENDED; panels read current contents. AI credits: agent `:run` was blocked on 2026-11-19
(error 399588); AI calls worked again on 2026-11-20 (TruLens T2). Re-check at P4/P5.

### 2.3 S1 files (written 2026-11-24, not deployed)

```
src/streamlit/avelto_ops_app/streamlit_app.py  # 5 stacked bordered panels, placeholders, no queries
src/streamlit/01_app_infra.sql                 # AVELTO_APP_POOL (XS, 1 node, 1800 s) + GOLD.streamlit_src stage
src/streamlit/02_avelto_ops_app.sql            # CREATE OR REPLACE STREAMLIT + ADD LIVE VERSION + validation
scripts/deploy_streamlit_app.sh                # 01 → upload app files → 02  (--skip-infra for code redeploys)
```

## 3. Gates

| Gate | What | Snowflake cost (est.) |
|---|---|---|
| S0 | Readiness checks + docs | ≈ 0 (metadata) — **done** |
| S1 | Files + DDL written, shown | 0 — **done** |
| S2 | Run `scripts/deploy_streamlit_app.sh`; SHOW/DESCRIBE validation; open in Snowsight, check 5 empty panels; `ALTER COMPUTE POOL … SUSPEND`; confirm app service stops | CPU_X64_XS ≈ 0.06 cr/h (rate to confirm) × ~0.5–1 h ≈ 0.03–0.06 cr; shell runs no SQL → **≈ 0.03–0.06 cr (~$0.10–0.20)**; 0 AI. Left running 3 days ≈ 4–5 cr |
| S3 | Knowledge docs: new `docs/design-knowledge/08_streamlit_app.md`; primer object map, phase table, quirks, reading order, "Last updated" | 0 |
| P1–P5 | One panel per gate, in spec order; each: code → show → deploy → review | per §2.2 |

## 3a. S2 results (2026-11-23 22:55 PST = 2026-11-24 06:55 UTC)

- `scripts/deploy_streamlit_app.sh` ran clean: pool `AVELTO_APP_POOL` created (SUSPENDED, CPU_X64_XS, 1/1, auto-suspend 1800, auto-resume true);
  stage `GOLD.STREAMLIT_SRC` (directory enabled); `streamlit_app.py` uploaded (1,824 B); app created; live version created.
- `DESCRIBE STREAMLIT`: main_file `streamlit_app.py`, runtime `SYSTEM$ST_CONTAINER_RUNTIME_PY3_11`, compute_pool `AVELTO_APP_POOL`,
  query_warehouse `COMPUTE_WH`, default_packages `python==3.11.*, snowflake-snowpark-python, streamlit`, version `VERSION$1`, live version present.
  url_id `v6oszcdxeawd23r3xmcn`.
- Finding: `SHOW STREAMLITS` has a column `idle_auto_shutdown_time_seconds` (None). Possibly a per-app idle stop; not in the docs read. Check before use.
- **First open (2026-11-27, PST) failed**: Snowsight showed "The selected compute pool is unable to start your app … pool is full … account limits …".
  Metadata check (≈ 0 cr): pool ACTIVE, 1 service `STPLATSTREAMLIT886142724` RUNNING; service created 20:32:10, pool resumed 20:32:11,
  container start 20:37:00 (READY, restart_count 0). Diagnosis: **cold start ≈ 5 min** (node provisioning + image pull) exceeded
  Snowsight's load wait; not a limit or code error. Fix: reload once the container is READY.
- **Second open (reload) failed**: "Installing dependencies failed because the pyproject.toml file does not exist. Please create it."
  The container runtime *requires* a dependency file, although the docs describe it as optional and DESCRIBE lists default packages.
  Fix: `src/streamlit/avelto_ops_app/pyproject.toml` (name, version, requires-python >=3.11, unpinned `streamlit` +
  `snowflake-snowpark-python`, i.e. preinstalled only, no index). Redeployed with `--skip-infra` (VERSION$1 of the
  replaced app; the old service was dropped by CREATE OR REPLACE). If uv cannot resolve without an index → fallback:
  attach `snowflake.snowpark.pypi_shared_repository` (S-D3 revisited, needs approval).
- **Third open failed**: "Failed to retrieve packages from the package server. Have you enabled External Access Integration (EAI)? …
  Failed to fetch: https://pypi.org/simple/streamlit/ … dns error". uv resolves against an index even for preinstalled packages;
  the container has no egress. Metadata check: `SNOWFLAKE.SNOWPARK.PYPI_SHARED_REPOSITORY` exists (PIP), ACCOUNTADMIN holds
  `SNOWFLAKE.PYPI_REPOSITORY_USER`. **Fix (user approved 2026-11-27):** `ARTIFACT_REPOSITORIES = (snowflake.snowpark.pypi_shared_repository)`
  in `02_avelto_ops_app.sql`, redeployed; SHOW STREAMLITS artifact_repositories = `["snowflake.snowpark.pypi_shared_repository"]`.
  Rejected: empty `dependencies = []` (undocumented whether Streamlit is still found; blocks later packages).
- **Fourth open**: Snowsight "Unable to connect to the Snowflake backend … SYSTEM$ALLOWLIST()". Not a network problem:
  the container was READY (20:56:58 PST, 0 restarts), but `SYSTEM$GET_SERVICE_LOGS` showed it stuck at "Installing Python
  dependencies". uv log (05:08:50Z): **"Resolved 59 packages in 11m 45s"**, then downloaded snowpark (1.9 MiB), botocore
  (16.1), pyarrow (52.5), connector (2.8), streamlit (10.7), pandas (11.8); "Application dependencies installed successfully";
  "Starting the Streamlit process" at 21:08:50 PST. Cause: unpinned resolution through the shared PyPI repository is slow,
  and it repeats on every container start. Proposed next: pin versions + ship a `uv.lock` (generated locally) so uv skips resolution.
- **uv.lock experiment (2026-11-27, failed, reverted):** pinned `streamlit==1.67.0`, `snowflake-snowpark-python==1.58.0` + locally
  generated `uv.lock` (59 packages, 4 s locally). Container: "Resolved 59 packages in 1ms", then every wheel download failed with a DNS
  error on `files.pythonhosted.org`. The lock stores absolute wheel URLs, which bypass the proxy. Crash loop every ~5 s. Reverted: lock
  deleted locally and from the stage (`snow stage remove` rejected the path; SQL `REMOVE @…/uv.lock` worked). One redeploy carried the
  stale lock because CREATE STREAMLIT copies the whole stage folder, so the deploy script now runs `REMOVE @…/avelto_ops_app/` before
  uploading. The browser kept showing the dead service's error page; a fresh open of the URL fixed that.
- **P1 deployed (user approved 2026-11-27):** KPI Tiles. Container start (pins, no lock): service created 21:28:18 PST, "Resolved 59
  packages in **6m 30s**" (unpinned: 11m 45s), ~95 MiB downloaded, Streamlit started 21:34:59, first Snowflake connection 21:35:03.
  Pre-deploy SQL check: revenue 1,514,210.12 USD, one-way 1,818 / 2,000 = 90.9 %, utilization 7.9–12.7 % by branch
  (window 2023-08-12 → 2025-09-16 = 766 days; 210 cars; top Juarezview/Osaka 12.7 %, bottom Adamstad/Munich and Suttonburgh/Charlotte 7.9 %).
  User check 2026-11-27: "KPI panel looks right". **P1 done.**
- **P2 Ticket Triage (user approved 2026-11-27, ~21:40 PST):**
  1. `SILVER.support_ticket_sentiment` (new, `src/silver-layer-code/semi-structured-data/03_…`): AI_SENTIMENT on the redacted
     ticket text, 300 calls (34,313 chars ≈ 9K tokens). Validation 300 / 300 distinct / 0 NULL / 0 unexpected labels.
     Distribution **neutral 174, negative 87, positive 39** (no mixed / unknown). Change tracking on.
  2. `GOLD.support_tickets_enriched` recreated with `ai_sentiment` (LEFT JOIN), then SUSPENDED: bronze = silver = gold = 300,
     0 NULL ai_sentiment, INCREMENTAL, SUSPENDED. Semantic view still resolves: ticket_count 300, unresolved 223 (unchanged).
  3. App redeployed with the P2 panel (stage-clear step: removed 2, uploaded 2). Opened 22:09 PST: "Resolved 59 packages in 7m 38s"
     (pins; previous start 6m 30s), Streamlit started 22:17:44. User check: "Ticket Triage panel looks right". **P2 done.**
- **P3 Policy Search (user approved 2026-11-27, deployed ~22:31 PST):** form (question + top k 3/5/10) → `SEARCH_PREVIEW` on
  `GOLD.policy_search`, request JSON escaped like `answer_policy_question` (backslash and quote doubled), FLATTEN to rank / chunk_id /
  title / section / chunk_text / reranker score; cached per (question, k). Local pre-test (question with an apostrophe and double quotes): 5 chunks,
  rank 1 `rental_agreement_terms_02`. Observed: the reranker score is not monotonic in rank (rank 2 −6.78, rank 3 −4.95), so it is shown
  only as an uncalibrated detail. Started 23:07:51 PST ("Resolved 59 packages in 8m 42s"). User: "It works". **P3 done.**
- Finding (P3 start log): the base image already has streamlit 1.66.1 / snowpark 1.55.3; uv removed 46 and installed 22 packages, with
  download and install < 2 s. The 6.5–8.7 min goes on per-package index requests through the proxy, so pinning all 59 packages was dropped
  (it would not cut the request count).
- **P4 Ask Avelto (user approved 2026-11-27, deployed ~23:20 PST, NOT YET TESTED):** REST `POST https://$SNOWFLAKE_HOST/api/v2/cortex/analyst/message`,
  `"semantic_view": "RENTAL_OPS.GOLD.AVELTO_SEMANTIC_VIEW"`, token `/snowflake/session/token` (Bearer + OAUTH header, documented pattern);
  answer + result (generated SQL wrapped in `LIMIT 1000`) left, SQL + request_id right; cache per question. `requests` declared in pyproject.
  **Session paused by the user ~23:30 PST:** watcher stopped, `ALTER COMPUTE POOL AVELTO_APP_POOL SUSPEND` → SUSPENDED, 0 services, 0 nodes
  (S-D6 suspend path verified).
- **Resumed 2026-11-28 04:26 PST** (user opened the app): cold start, node ≈ 4 min, "Resolved 59 packages in 5m 56s", Streamlit 04:36:13.
  Credits reconciled to 11-28 00:00: **0.505 cr** (WH 0.220, pool 0.210 [11-24 08–10h 0.030 = a one-off open; 11-27 21–24h 0.180 ≈ 0.06 cr/h],
  AI_SENTIMENT 0.075 [est. < 0.02], serverless task 0.049).
- **P4 verified 04:41:07:** app service user ran the Analyst SQL `SEMANTIC_VIEW(RENTAL_OPS.GOLD.AVELTO_SEMANTIC_VIEW METRICS revenue_usd
  DIMENSIONS country) ORDER BY revenue_usd DESC LIMIT 1` wrapped in `LIMIT 1000`: SUCCESS, 1 row (request_id a563012c…). User: tested.
  **P4 done.** Latent bug found in the same log line: Analyst ends the statement with a `-- Generated by Cortex Analyst (request_id …)`
  comment, so the wrapper now puts the closing `)` on its own line (it only worked because a newline followed the comment).
- **P5 Agent Chat (user approved 2026-11-28, deployed ~04:50 PST with the P4 wrapper fix):** `agents/AVELTO_AGENT:run`, `stream: true`,
  SSE parser (unit-tested locally on a synthetic stream), `st.write_stream` on `response.text.delta`, status from `response.status` /
  `response.tool_use`, fallback to the final `response` aggregate, history = last 3 exchanges sent as messages, Clear chat.
  Cold start 05:36 (Snowsight again showed the misleading "pool is unable to start your app"; node ≈ 1 min,
  "Resolved 59 packages in 5m 51s"), Streamlit 05:43:16. User 2026-11-28: **"Agent Chat works"**.
  **Trace / credit check (05:48–06:05 PST), not yet confirmed:** `GET_AI_OBSERVABILITY_EVENTS(... AVELTO_AGENT ...)` and the raw
  `SNOWFLAKE.LOCAL.AI_OBSERVABILITY_EVENTS` table hold **no events after 2026-11-20**, also after a 10-min poll; query history shows no agent
  tool SQL on COMPUTE_WH after 05:43 (only the app's page-load queries); `CORTEX_AGENT_USAGE_HISTORY` latest row 2026-11-19 (lag);
  `CORTEX_ANALYST_USAGE_HISTORY` has today's P4 call (hour 04:00). Open: whether agent runs made through the app's container OAuth token are traced
  at all, or the events/billing are just late. Next check: billing history after the ACCOUNT_USAGE lag; show `run_id` / `request_id` in the chat.
- **Run-id change (user approved 2026-11-28, deployed 06:30 PST):** each reply shows tools / run_id / request_id; one `AGENT_TURN` JSON line per
  turn on stdout (ids, tools, SSE event counts, token usage; no chat text, no token). Started 07:06:26 ("Resolved 59 packages in 6m 33s").
  **Verified turn 07:09:02 PST**, question "Which pickup country has the most revenue, and what is the late-return policy?":
  - App log: request_id `8bd9ef8a-4c82-492f-aac6-3f020fabfaa5`, HTTP 200, 48 `response.text.delta` (streaming works), 9 tool uses,
    4 `response.warning`, 1 `response.table`, 2 `response.text.annotation`, 1 `response.suggested_queries`; orchestration claude-sonnet-4-5,
    input 183,486 tokens (cache read 144,453, cache write 38,981), output 1,694. `run_id` = null: not under `response.metadata` (field location open).
  - Trace (per-turn summary §4a): SUCCESS, 6 planning steps, 30.2 s, sequence `analyst_ctx > search > search > analyst_sql > search > analyst_sql >
    search > analyst_sql > search` (5 searches, 3 SQL, 1 error correction). 27 events, so app-made runs ARE traced.
  - Query history: 3 agent SQL statements as the app service user on COMPUTE_WH: 2 FAILED_WITH_ERROR (text redacted), the third SUCCESS (1 row).
  - Billing (`CORTEX_AGENT_USAGE_HISTORY`, already in): **185,180 tokens, 0.1406 cr**, which matches the ≈ 0.17 cr/turn estimate.
  - So the earlier 05:44 "works" turn left no trace, SQL or billing; it most likely never reached the agent (unexplained, not reproduced).
  **P5 done.** Not rendered by the panel yet: warnings, the agent's table, citations (annotations), suggested queries.
- **Wrap-up 2026-11-28 ~07:25 PST (user: "suspend the pool and anything that costs me money"):** the first `SUSPEND` went STOPPING,
  then back to ACTIVE: an open browser tab auto-resumed the pool. Fix: `ALTER COMPUTE POOL AVELTO_APP_POOL SET AUTO_RESUME = FALSE` + `SUSPEND`
  → **SUSPENDED, 0 nodes** (the app's service stays listed, suspended). `POLICY_SEARCH`: `SUSPEND SERVING` + `SUSPEND INDEXING` → both SUSPENDED
  (search, Policy Search panel, `answer_policy_question` and the agent's search tool are offline until resumed). Already suspended: COMPUTE_WH,
  SNOWFLAKE_LEARNING_WH, SYSTEM$STREAMLIT_NOTEBOOK_WH, 19 / 19 dynamic tables, both system pools. Not touched: Snowflake-owned
  `SNOWFLAKE.CORTEX_BASE_MODELS_REFRESH_TASK`. **To bring the app back:** `ALTER COMPUTE POOL AVELTO_APP_POOL SET AUTO_RESUME = TRUE`
  (or `RESUME`), `ALTER CORTEX SEARCH SERVICE RENTAL_OPS.GOLD.POLICY_SEARCH RESUME SERVING` (+ `RESUME INDEXING` only if chunks change).
- Pending: open in Snowsight (pool resumes), check the 5 panels, then `ALTER COMPUTE POOL AVELTO_APP_POOL SUSPEND` and confirm the pool shows SUSPENDED / 0 services.

## 4. Questions (decided 2026-11-24: user "proceed with recommended options")

1. **Q1 (P1) Utilization by branch definition.** Gold has no fleet availability over time. Options:
   (a) rented car-days at the pickup branch ÷ (cars with `current_branch_id` = branch × days in the reservation date range)
   — `current_branch_id` is a snapshot, so one-way rentals blur it;
   (b) same numerator ÷ (`dim_branches.capacity` × days) — capacity is parking slots, not cars;
   (c) share of each branch's offered categories (`bridge_branch_category_availability`) with ≥ 1 rental — not a time measure.
   **Decided: (a)**, labelled "approx." in the tile help text (doc 08 P-D1).
2. **Q2 (P2) Ticket sentiment.** Proposal: new Silver CTAS `SILVER.support_ticket_sentiment` (ticket_id + `AI_SENTIMENT(ticket_body)` label,
   ~300 calls, one-off) joined into `GOLD.support_tickets_enriched` (DT recreate + one-off REFRESH). Not rebuilding
   `SILVER.support_tickets_enriched`, which would re-run AI_CLASSIFY + AI_REDACT. AI_SENTIMENT returns **labels**
   (positive / negative / neutral / mixed), not a numeric score; a −1..1 score would need legacy
   `SNOWFLAKE.CORTEX.SENTIMENT` (may be blocked here, like `EMBED_TEXT_*`). **Decided: Silver side table, label** (doc 08 P-D2).
