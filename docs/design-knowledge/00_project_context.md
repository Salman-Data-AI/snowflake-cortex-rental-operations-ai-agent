# Project Context — Start Here

A self-contained primer for anyone, human or LLM, picking up this project without access to the code
or earlier conversations. It explains what the project is, how it is built, where it stands, and which
constraints shape the design. The other design-knowledge documents go deep on one topic each; this
one ties them together and says where each piece is implemented.

| | |
|---|---|
| **Last updated** | 2026-11-28 (Streamlit app: all five panels live and verified, plan 06 done). Earlier, 2026-11-24 (Streamlit in Snowflake app on the container runtime: pool + empty five-panel shell deployed, plan 06, doc 08). Earlier, 2026-11-20 (semantic view v2 + agent update for reviews and tickets deployed; CLI switched to key-pair auth; cost controls verified active at 4 cr; git-write block hook added; AI Observability plan 04 done, doc 07; TruLens on the hand-built RAG approved (O-D7, plan 05), T0–T2 done) |
| **Repo purpose** | Learning repo: build a rental-operations AI assistant on Snowflake, and record *why* each design choice was made |
| **Maintenance** | Kept current per `CLAUDE.md` ("Knowledge docs"): update with every change to objects, results or decisions |

---

## 1. What the project is

**Avelto Rentals** is a fictional car rental company (10 branches, 7 countries). The goal is an AI
assistant for rental operations that can:

1. **Answer policy questions** (cancellation, insurance, roadside help, loyalty, …) from the company's
   policy documents, and say "not covered" when the documents don't answer. This is the **policy RAG**
   (retrieval-augmented generation) track and the current focus.
2. **Answer data questions** ("revenue by branch last month") over a star schema, via a
   Semantic View (`GOLD.avelto_semantic_view`, created 2026-11-19) + Cortex Analyst (planned).
3. **Combine both** in a Cortex Agent (`GOLD.avelto_agent`, created 2026-11-19; run interactively in
   cowork 2026-11-20, every turn traced and readable in SQL: doc 07; formal evaluation deferred).

Everything runs inside Snowflake: SQL pipelines, Cortex AI functions, Cortex Search. The project was
started in Snowflake's CoCo assistant and continued in Claude Code; the SQL in `src/` and `evaluation/`
is the record of what is deployed.

---

## 2. Architecture

```
 data/ (local files) ──scripts/stage_source_files.sh──► @RENTAL_OPS.BRONZE.LANDING (stage)
                                                              │
 BRONZE   raw tables, values stored as written (VARCHAR)       │  FleetOps CSV, BookWave JSON,
          + the original files stay on the stage               ▼  tickets, reviews, policy markdown
 SILVER   cleaned / conformed. Structured: dynamic tables.
          Unstructured: plain tables (CTAS) because AI functions run here, ONCE
          (AI_CLASSIFY, AI_REDACT, AI_SENTIMENT, AI_TRANSLATE, AI_COMPLETE for doc2query)
 GOLD     dynamic tables, no AI calls: star schema + enriched tickets/reviews + policy chunks
          + Cortex Search service (policy_search)
          + semantic view avelto_semantic_view (metrics/dimensions over the star schema)
          + serving procedure answer_policy_question (query-time AI call, the one exception)
 EVALUATION  question sets, eval procedures, per-run results (retrieval and answers)
```

### 2.1 The policy RAG pipeline (current focus)

```
 6 policy .md files ─► BRONZE.bronze_policy_documents (1 row per document)
   ─► SILVER.policy_document_chunks          structure-aware split (c2_structure): 42 chunks, ≤ 512 tokens,
                                             title | section prefix, quality flags
   ─► SILVER.policy_chunk_generated_questions doc2query: 4 AI-written "questions this chunk answers"
                                             per chunk (claude-sonnet-4-5), cached by chunk-text hash
   ─► GOLD.policy_document_chunks (DT)       chunk + questions → search_text
   ─► GOLD.policy_search (Cortex Search)     hybrid: keyword index on search_text + vector index on
                                             AI_EMBED('snowflake-arctic-embed-l-v2.0') + reranker
   ─► GOLD.answer_policy_question (proc)     top-5 chunks → AI_COMPLETE (claude-sonnet-4-5) →
                                             {decision answered|not_covered, answer, cited ids}
                                             with an input-hash cache (GOLD.policy_answer_cache)
```

---

## 3. Data

| Source | Files | Content |
|---|---|---|
| FleetOps (CSV) | `data/FleetOps/*.csv` (8) | branches, cars, car categories, customers, countries, currencies, branch × category availability, fleet expansion |
| BookWave (JSON) | `data/BookWave/reservations_export.json` | reservations with payment |
| Policy documents | `data/Unstructured/policy_documents/*.md` (6) | cancellation/refund, rental agreement terms, insurance/damage waiver, roadside assistance, driving rules by region, loyalty FAQ |
| Support tickets | `data/Unstructured/support_tickets.csv` | 300 tickets generated from **15 templates** (categories: billing, vehicle issue, refund, roadside, account access, …) |
| Reviews | `data/Unstructured/reviews.csv` | reviews from **32 templates**, some in German / French |

The template structure matters: the held-out evaluation set uses one verbatim instance per template.

---

## 4. Object map (where everything is implemented)

All objects live in database `RENTAL_OPS`. Scripts are numbered in run order and are rerunnable; each
begins with a comment block giving its purpose, prerequisites and design notes.

### 4.1 Pipeline

| Layer | Object(s) | Implemented in |
|---|---|---|
| Bronze | schemas, stage `LANDING`, file formats | `src/bronze-layer-code/structured-data/01_setup_database_schema_stage.sql`, `02_stage_source_files.sql` (Snowsight only; locally `scripts/stage_source_files.sh`) |
| Bronze | `bronze_branches`, `bronze_cars`, `bronze_customers`, … (FleetOps) | `src/bronze-layer-code/structured-data/03_load_fleetops_csv.sql` |
| Bronze | `bronze_bookwave_reservations_raw` | `src/bronze-layer-code/structured-data/04_load_bookwave_json.sql` |
| Bronze | `bronze_support_tickets`, `bronze_reviews` | `src/bronze-layer-code/semi-structured-data/01_…`, `02_…` |
| Bronze | `bronze_policy_documents` | `src/bronze-layer-code/unstructured-data/01_load_policy_documents.sql` |
| Silver | `stg_fleetops_*`, `stg_bookwave_reservations` (DTs) | `src/silver-layer-code/structured-data/01_…` to `03_…` |
| Silver | `support_tickets_enriched` (AI_CLASSIFY category, AI_REDACT body), `reviews_enriched`, `support_ticket_sentiment` (AI_SENTIMENT label per ticket, 2026-11-27) | `src/silver-layer-code/semi-structured-data/01_…`, `02_…`, `03_…` |
| Silver | `policy_document_chunks` (split, prefix, token count, quality flags, `chunking_version`) | `src/silver-layer-code/unstructured-data/01_policy_document_chunks.sql` |
| Silver | `policy_chunk_generated_questions` (doc2query, prompt `d2q_p1`, hash-cached) | `src/silver-layer-code/unstructured-data/02_policy_chunk_generated_questions.sql` |
| Gold | star schema: `fact_reservations`, `dim_*`, `bridge_branch_category_availability` | `src/gold-layer-code/structured-data/01_gold_star_schema.sql`; reference: `docs/GOLD_LAYER_DOCUMENTATION.md` |
| Gold | `avelto_semantic_view` (semantic view: v2: fact_reservations + dims + reviews + tickets, 10 metrics, 14 dimensions) | `src/gold-layer-code/structured-data/02_avelto_semantic_view.sql`; design: doc 05 §3.7 |
| Gold | `support_tickets_enriched`, `reviews_enriched` | `src/gold-layer-code/semi-structured-data/01_…`, `02_…` |
| Gold | `policy_document_chunks` (DT: chunk + questions → `search_text`) | `src/gold-layer-code/unstructured-data/01_policy_document_chunks.sql` |
| Gold | `policy_search` (Cortex Search service) | `src/gold-layer-code/unstructured-data/02_policy_search_service.sql` |
| Gold | `answer_policy_question` (procedure), `policy_answer_cache` (table) | `src/gold-layer-code/unstructured-data/03_answer_policy_question.sql` |
| Gold | `avelto_agent` (Cortex Agent: `analyst_reservations` → semantic view, `search_policies` → `policy_search`) | `src/gold-layer-code/agent/01_avelto_agent.sql`; design: doc 06 |
| App | `AVELTO_APP_POOL` (compute pool, CPU_X64_XS, 1 node), stage `GOLD.streamlit_src`, Streamlit app `GOLD.avelto_ops_app` (container runtime; panels KPI Tiles, Ticket Triage, Policy Search, Ask Avelto, Agent Chat) | `src/streamlit/01_app_infra.sql`, `02_avelto_ops_app.sql`, `src/streamlit/avelto_ops_app/streamlit_app.py`, `scripts/deploy_streamlit_app.sh`; design: doc 08 |
| Ops (read-only) | agent traces: `SNOWFLAKE.LOCAL.GET_AI_OBSERVABILITY_EVENTS(...)` (Snowflake-managed event table, nothing created) + billing `ACCOUNT_USAGE.CORTEX_AGENT_USAGE_HISTORY` | `manual-validations/agent-observability.sql` (discovery §1–3, per-turn summary §4a, drill-down §4b, credits §4c); design: doc 07 |
| Ops (Python) | TruLens wrapper of `GOLD.answer_policy_question` (`.venv-trulens`, py 3.12); `EXTERNAL AGENT RENTAL_OPS.EVALUATION.POLICY_RAG` (created by TruApp in T2) | `observability/trulens/{policy_rag_app.py, run_eval.py, requirements.txt}`, `manual-validations/trulens-observability.sql`; plan 05, doc 07 §5b |

### 4.2 Evaluation (schema `RENTAL_OPS.EVALUATION`)

| Object | Purpose | Implemented in |
|---|---|---|
| `policy_golden_questions` | golden set `gq_v2`: 38 hand-written questions (30 answerable, 8 out-of-scope) | `evaluation/02_policy_golden_questions.sql` |
| `policy_holdout_questions`, view `policy_eval_questions` | held-out set `ho_tickets_v1`: 22 verbatim tickets/reviews (14 + 8); the view unions both sets | `evaluation/09_policy_holdout_questions.sql` |
| `policy_retrieval_results`, view `policy_retrieval_summary` | one row per run × question with rank metrics; scorecard view | `evaluation/03_…`, `04_…` |
| `run_policy_retrieval_eval` | retrieval eval procedure (retrieve, then grade) | `evaluation/05_run_policy_retrieval_eval.sql` |
| retrieval runs + reports | v0 / v1 / v1b golden; v1b held-out + calibration | `evaluation/06_…`, `07_…`, `08_…`, `10_…` |
| `policy_answer_results` | one row per run × question: decision, answer, citations, per-row metrics, tokens | `evaluation/11_policy_answer_results.sql` |
| `run_policy_answer_eval` | answer eval procedure (calls `answer_policy_question` per question) | `evaluation/12_run_policy_answer_eval.sql` |
| Gate 3.1 smoke test + schema/plain A/B | 3 questions | `evaluation/13_run_a1_smoke.sql` |
| Gate 3.2 generation run (golden + held-out) | `a1_grounded_answer`, `a1_grounded_answer_holdout` | `evaluation/14_run_a1_grounded_answer.sql` |
| `policy_answer_judgments`, `policy_answer_reviews` | LLM-judge verdicts (correctness + groundedness, cached on input hash); human verdicts keyed on the answer (final labels) | `evaluation/15_policy_answer_judgments.sql` |
| `run_policy_answer_judge` | judge procedure (`judge_p1`, `openai-gpt-5.4`, answered rows only) | `evaluation/16_run_policy_answer_judge.sql` |
| Gate 3.3 judge run + human review | judge on both a1 runs; agreement, strict / lenient / partial credit | `evaluation/17_run_j1_judge.sql`, `18_policy_answer_human_review.sql` |

### 4.3 Key table shapes

| Table | Key columns |
|---|---|
| `policy_golden_questions` / `policy_holdout_questions` | `question_id` (pq_NN / ho_NN), `question`, `question_style` (direct, paraphrase, casual, ticket, review, out_of_scope), `is_answerable`, `expected_document_id`, `expected_section_header`, `expected_chunk_ids`, `expected_evidence` (verbatim spans), `expected_answer`, `dataset_version`; held-out adds `source_type`, `source_id`, `source_category`, `language` |
| `GOLD.policy_document_chunks` | `chunk_id` (`<document>_<NN>`), `document_id`, `document_title`, `section_header`, `chunk_text` (raw, for citation), `search_text` (indexed: context + chunk + generated questions), `document_type`, `chunking_version`, `is_quality_flagged` |
| `policy_retrieval_results` | `run_id`, `setup_version`, `question_id`, `retrieved_chunk_ids`, `scores`, `first_hit_rank`, `hit_at_1/3/5`, `reciprocal_rank`, `top_reranker_score`, `raw_response` (full list: doc 01 §5.3) |
| `policy_answer_results` | `run_id`, `setup_version`, `retrieval_setup`, `question_set`, `question_id`, `model`, `output_mode`, `prompt_version`, `retrieved_chunk_ids`, `decision`, `answer`, `cited_chunk_ids`, `uncovered_parts`, `decision_correct`, `citation_valid`, `citation_hit`, `expected_in_top_k`, tokens, latency, `cached`, `call_status` |
| `GOLD.policy_answer_cache` | `input_sha` (PK: SHA2 of model, output mode and full prompt), the parsed answer fields, tokens, `raw_response` |

---

## 5. Where the project stands

| Phase | What | setup_version | Headline result |
|---|---|---|---|
| 0 | Claude Code setup, snow CLI, cost tracking | — | done |
| 1 | Retrieval eval framework + golden set + baseline | `v0_baseline` | hit@1 0.967 (gq_v2); one miss (pq_05, rank 24) |
| 2 | doc2query | `v1_doc2query` | ranking unchanged; median answerable rank-1 score −3.94 → −1.25 |
| 2b | Structure-aware chunking (35 → 42 chunks) | `v1b_chunking` | hit@5 1.000, MRR 0.978; golden score separation +0.71 |
| 2a | Held-out set (tickets/reviews) + calibration check | `v1b_chunking_ho` | hit@3 0.93, but score AUC 0.62: **no score threshold works** |
| 3 | Grounded answers with LLM abstention + answer-level eval | `a1_grounded_answer` (+ `_holdout`) | **Done** (Gate 3.4): golden OOS abstention 8/8, false abstention 0/30, strict correctness 29/30 (human-reviewed); held-out 7/8, 2/14, strict 8/14 (lenient 12/14); citations 100% valid; judge–human κ 0.77. Held-out failures mostly answer-step, recorded as findings (no `ga_p2`: leakage-and-fix loop). Phase cost ≈ 0.64 cr. Next: scoring decision D-open-1, then the Cortex Agent stage |
| 4 | Query rewrite (conditional) | `v2_query_rewrite` | **not triggered** at Gate 3.4 (failures are answer-step); parked |
| SV | Semantic View over the reservations star schema | — | **Created** 2026-11-19: revenue USD, reservation count, avg rental days, one-way rentals by country, region, branch (pickup), car category, currency. Totals match the fact table (2,000 / 1,514,210.12 USD / 7.415 / 1,818). No time dimension yet. **v2 deployed 2026-11-20:** + reviews (count, avg rating, negative share by sentiment / stars / language / review date) and tickets (count, unresolved by category / channel / status / created date), joined via reservation; validated (1,400 / 3.689 / 301 negative; 300 / 223 unresolved; no fan-out) |
| AG | Cortex Agent over semantic view + policy search | — | **Created** 2026-11-19: `claude-sonnet-4-5` orchestration, routing numbers → Analyst, documents → search, both → combine. Search covers policies only (reviews/tickets not indexed; user chose to deploy policy-only). Not yet run on questions. 2026-11-20: spec update deployed so review/ticket *numbers* route to Analyst (doc 06 §3.6); review text search still open. 2026-11-20: user ran it in cowork (5 turns, all `SUCCESS`) |
| OBS | AI Observability for the agent (plan 04, gates O1 + O2) | — | **Done** 2026-11-20: native agent traces (not TruLens) read via `GET_AI_OBSERVABILITY_EVENTS`; span names/keys discovered from real rows; per-turn summary works. 5 cowork turns = 2.03 M tokens (one 20-step Deep Research turn 1.22 M); one billed request = 0.168 cr. Semantic view rejected 2 Analyst queries for double counting. TruLens on the hand-built RAG not pursued *(superseded the same day, see OBS-T)*. Doc 07 |
| OBS-T | TruLens / TruApp on `GOLD.answer_policy_question` (plan 05, O-D7) | — | **In progress** 2026-11-20: T0 (py 3.12 venv, `sqlalchemy<2.1` pin), T1 (wrapper dry run), T2 done: `EXTERNAL AGENT EVALUATION.POLICY_RAG`, run `t2_smoke_20261120` on 3 questions, 4 metrics by `openai-gpt-5.4` (26 judge calls). Answered: groundedness/answer rel./correctness 1.0; context relevance 0.27–0.53 (top-5 precision); correct abstention gets groundedness 0 → split by `is_answerable`. Next: T3 full runs = separate decision once T2 credits are in. Doc 07 §5b |
| APP | Streamlit in Snowflake app, container runtime (plan 06) | — | **All five panels live and verified** 2026-11-28 (P4 Analyst, P5 streamed Agent Chat; one two-tool agent turn = 0.1406 cr, traced end to end). P1 KPI Tiles done, P2 Ticket Triage deployed 2026-11-27 (ticket AI_SENTIMENT side table in Silver: 87 / 300 negative; Gold ticket DT gains `ai_sentiment`, kept suspended) (after 3 dependency fixes: pyproject mandatory, PyPI artifact repo, no uv.lock; container start ≈ 7 min). **Shell deployed** 2026-11-24: `GOLD.avelto_ops_app` on dedicated pool `AVELTO_APP_POOL` (XS, 1 node, auto-suspend 1800 s), five stacked placeholder panels, no SQL yet. Decided: utilization = car-days ÷ (cars at branch × days), approx.; ticket sentiment = new Silver AI_SENTIMENT side table (label). Next: P1 KPI Tiles → P5 Agent Chat. Doc 08 |
| later | Agent evaluation (Cortex Agent evaluations, doc 07 §7; budget first); feedback search service; time dimension | — | separate planning |

Plans: `docs/plans/02_policy_rag_roadmap_revision.md` (why the roadmap changed, Phase 2–2a results),
`docs/plans/03_phase3_grounded_answers.md` (Phase 3 gates), `docs/plans/04_ai_observability.md`
(agent observability gates and raw results), `docs/plans/05_trulens_observability.md` (TruLens on the hand-built RAG), `docs/plans/06_streamlit_app.md` (Streamlit app gates). `01_…` is historical.

---

## 6. Constraints and platform quirks that shape the design

| Constraint | Effect on the design |
|---|---|
| **Cost:** Enterprise edition, $3/credit; X-Small warehouse (1 cr/h, 60 s minimum per resume) | All dynamic tables are **intentionally suspended**; refreshes are one-off `ALTER DYNAMIC TABLE … REFRESH`. Each gate's work is batched into one script. Every LLM call per row is cached by input hash. Account cost controls (`manual-validations/cost-controls.sql`), **active** (verified 2026-11-20): resource monitor `RENTAL_OPS_MONTHLY` **4 cr/month** on `COMPUTE_WH` = hard stop (notify 75%, suspend 100%, suspend immediately 110%; created 2026-11-19); account budget 10 cr/month = alerts only, covers AI. *(History: the script and this doc said 5 cr and "not yet run"; the user had set 4 cr when running it, so the script was aligned to 4.)* Open: `notify_users` on the monitor and the budget email recipient are not set, so no alert reaches anyone yet. Model restriction rejected: `CORTEX_MODELS_ALLOWLIST` is deprecated (only `NONE` accepted; per-model `CORTEX-MODEL-ROLE-*` grants replace it), and ACCOUNTADMIN, which this project runs as, always has access to all models, so neither would cap anything |
| **AI calls only in Silver plain tables** (run once, not on every refresh) | Gold dynamic tables never call AI. Exception: query-time answering in GOLD **procedures** (one call per user query), with a cache |
| CTAS resets change tracking | Re-run `ALTER TABLE … SET CHANGE_TRACKING = TRUE` after a Silver CTAS (Gold incremental DTs need it) |
| Legacy `SNOWFLAKE.CORTEX.EMBED_TEXT_*` is **blocked** on this account | Cortex Search uses **user-provided vectors**: `AI_EMBED('snowflake-arctic-embed-l-v2.0', …)` + `VECTOR INDEXES col (query_model = …)`; chunks ≤ 512 tokens |
| `SEARCH_PREVIEW` needs **constant arguments** | Search calls inside procedures are built as dynamic SQL |
| `AI_COMPLETE`'s `model` must be a **string literal** | Dynamic SQL, with the model checked against an allowlist |
| `AI_COMPLETE` structured output fails **silently with NULL** | NULL is stored as `call_status = 'failed'`, never counted as an abstention, never cached |
| OpenAI models return JSON only if the schema has `"additionalProperties": false` | All schemas include it |
| Usable models (AWS_US_WEST_2, Gate 3.0) | Generator `claude-sonnet-4-5`; judge `openai-gpt-5.4` (fallback `mistral-large3`). `gemini-3.1-pro`, `openai-gpt-4.1` return NULL in JSON mode; `llama4-maverick` errors; `openai-gpt-5.5` is listed but not allowed |
| Cost actuals for AI calls | `CORTEX_FUNCTIONS_USAGE_HISTORY` returns no AI_COMPLETE rows on this account; use `ACCOUNT_USAGE.CORTEX_AI_FUNCTIONS_USAGE_HISTORY` (per query: credits + token `METRICS`). Eval loops that call the LLM per question keep the warehouse running for the whole loop: in Phase 3 the warehouse (0.378 cr) cost more than the AI calls (0.258 cr). Queries: `manual-validations/cost-reconciliation.sql` |
| snow CLI legacy templating reads `&name` as a variable, even in comments | Write "Q and A", not the ampersand form, or run with `--enable-templating NONE` |
| **MFA required for password logins** (since the account upgrade, 2026-11-19) | The `rental-dev` password connection (snow CLI) and the password session-token REST helper both fail: "Multi-factor authentication is required for this account". Programmatic access needs MFA enrolment plus key-pair (JWT), a programmatic access token, or MFA with token caching **Resolved 2026-11-20:** `rental-dev` uses key-pair auth (`authenticator = SNOWFLAKE_JWT`, private key in `~/.config/snowflake/keys/`, outside the repo; public key set with `ALTER USER … SET RSA_PUBLIC_KEY`). REST calls: `snow connection generate-jwt`. `.gitignore` blocks `*.p8`, `*.pem`, `*rsa_key*` |
| *(history)* **Trial account: included AI credits exhausted** (2026-11-19, error `399588` on the first agent run; account upgraded the same day) | Cortex Agent runs (and probably all AI_* calls) are blocked until the account is upgraded. Metadata DDL (CREATE AGENT etc.) still works. Doc 06 §4.1. The AI allowance is separate from the $400 trial balance: on 2026-11-19 the balance still had **$326.84** while AI-type usage totalled ≈ 22.3 cr, of which **20.4 cr was the CoCo Snowsight assistant** (2026-11-10/11), AI functions 1.69 cr, AI services (Cortex Analyst) 0.20 cr. Cortex Analyst bills ≈ 0.067 cr per message (3 messages = 0.201 cr) |
| **No automated git writes** (user decision 2026-11-20: every commit, push and merge is made by hand) | Project hook in `.claude/settings.json` (PreToolUse on Bash) runs `.claude/hooks/block_git_writes.py`, which denies `git commit` / `push` / `merge` / `pull` / `cherry-pick` / `revert` / `am` (also with `-C dir` and other global options, and inside `&&` chains) and `gh pr merge`. Read-only git (`status`, `diff`, `log`, `merge-base`) passes. `pull`, `cherry-pick`, `revert` and `am` are included because they also create commits or merges. A permission deny rule was the alternative, rejected because prefix rules miss `git -C … commit` and chained commands. Known false positive: a heredoc or multi-line string with a line starting `git commit` (e.g. a script writing docs) is blocked; use the Edit tool for such text |
| **SiS container runtime: the app runs until 3 days after the last viewer** (no sleep timer); pool auto-suspend only applies with no service running; compute pools are outside the warehouse resource monitor | Suspend `AVELTO_APP_POOL` by hand after each review (`SET AUTO_RESUME = FALSE` then `SUSPEND`, because an open app tab auto-resumes it; state at 2026-11-28 wrap-up: pool and `POLICY_SEARCH` suspended, auto-resume off); forgotten ≈ 4–5 cr. Container apps need a `pyproject.toml` plus a package index (artifact repo `snowflake.snowpark.pypi_shared_repository`, no EAI). First open after a suspend takes ≈ 5 min (Snowsight may show a misleading "pool is unable to start your app" error; reload when the container is READY). App code uses `st.connection("snowflake")` (no `get_active_session`, no `_snowflake`); REST calls use the session token file. Doc 08 §2, §4 |
| `snow://workspace/…` paths only work in Snowsight | Local staging uses `scripts/stage_source_files.sh` |

---

## 7. Evaluation principles (apply to every phase)

- **Two question sets.** Golden (`gq_v2`, hand-written from the documents) is the **regression check**.
  Held-out (`ho_tickets_v1`, verbatim tickets) is where **design and calibration choices are judged**:
  the golden set is saturated for ranking (29/30 at rank 1) and mildly contaminated (4 near-copies
  among doc2query questions).
- **Labels survive re-chunking:** each answerable question carries verbatim evidence spans, and chunk ids
  are re-derived from them by a validation query.
- **Every run is tagged** with a `setup_version` and stored per question; metrics are frozen at insert time.
  `v*` = retrieval setups (`policy_retrieval_results`), `a*` = answer setups (`policy_answer_results`),
  each answer row names its retrieval setup in `retrieval_setup`. Held-out runs: suffix `_holdout`
  (older `v1b_chunking_ho` kept). Details: doc 03 §7.4.
- **No tuning on the exam:** prompts are fixed before the first run; the first run is the headline; at
  most one revision, only for a failure class; labels are never changed after seeing results.

---

## 8. Reading order

| Read | For |
|---|---|
| this doc | the map: what exists, where, why the constraints |
| `01_policy_retrieval_evaluation.md` | how retrieval is measured, metrics, results v0 → v1b → held-out |
| `02_chunking_guidelines.md` | how documents are split and quality-checked, and why |
| `03_grounded_answers_and_abstention.md` | the answer step: decision history from baseline to now, cache, output format, answer evaluation |
| `04_answer_evaluation_methods.md` | how answers are judged: LLM judge, human validation (kappa), scoring partly-right answers (strict/lenient, partial credit, nuggets, claim-level), randomness, small-sample intervals |
| `05_semantic_views.md` | the semantic view over the star schema: building blocks, role-playing branch, join paths, validation |
| `06_cortex_agent.md` | the Cortex Agent: tools, routing instructions, why search is policy-only, open items |
| `07_ai_observability.md` | how agent turns are traced, trace anatomy, how to query traces and credits, first findings (cost per step), TruLens: why dropped for the agent, why adopted for the hand-built RAG (O-D7), where the agent evaluation will live |
| `08_streamlit_app.md` | the Streamlit app: container vs warehouse runtime, compute pool and lifecycle cost trap, deploy flow, panel map, KPI and sentiment decisions |
| `docs/plans/02_…`, `03_…`, `04_…` | gate-by-gate plans and raw results |
| `CLAUDE.md` | working rules, conventions, cost tracking |

For implementation questions, each design doc has an **Implementation map** listing the files that
implement it; the SQL files' header comments explain the logic in plain language.
