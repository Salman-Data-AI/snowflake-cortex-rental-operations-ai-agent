# Snowflake Cortex Rental Operations AI Agent

An AI assistant for the operations team of **Avelto Rentals**, a fictional car rental company with
10 branches in 7 countries. Everything runs inside Snowflake: a Bronze → Silver → Gold pipeline,
Cortex AI functions, a Cortex Search RAG over policy documents, a Semantic View for Cortex Analyst,
a Cortex Agent that combines the two, and a Streamlit in Snowflake app on top.

![Alt text](https://github.com/Salman-Data-AI/snowflake-cortex-rental-operations-ai-agent/blob/ba4131ca0e0ba1e4e7a985e37d5caf573886212f/docs/other-diagrams/Snowflake%20Cortex%20Rental%20AI%20Architecture.png)

The assistant can:

- **Answer policy questions** (cancellation, insurance, roadside help, loyalty, …) from six policy
  documents, with citations, and say *"not covered"* when the documents don't answer.
- **Answer data questions** ("revenue by branch", "unresolved tickets by category") in natural
  language over a star schema, through a Semantic View and Cortex Analyst.
- **Combine both** in one Cortex Agent that routes each part of a question to the right tool.

This is also a learning repo: every design choice, the alternatives considered and the measured
results are written up in [`docs/design-knowledge/`](docs/design-knowledge/00_project_context.md).

---

## Architecture

```
 data/ (CSV, JSON, Markdown) ──► @RENTAL_OPS.BRONZE.LANDING (stage)
                                        │
 BRONZE   raw tables, values stored as written; original files stay on the stage
                                        │
 SILVER   cleaned and conformed
          structured:   dynamic tables
          unstructured: plain tables, where AI functions run ONCE
                        (AI_CLASSIFY, AI_REDACT, AI_SENTIMENT, AI_TRANSLATE, AI_COMPLETE)
                                        │
 GOLD     dynamic tables, no AI calls
          ├─ star schema (fact_reservations + dims)  ──► avelto_semantic_view ──► Cortex Analyst
          ├─ enriched support tickets and reviews    ──┘
          ├─ policy chunks ──► policy_search (Cortex Search) ──► answer_policy_question (proc)
          └─ avelto_agent (Cortex Agent: Analyst tool + Search tool)
                                        │
 APP      avelto_ops_app: Streamlit in Snowflake, container runtime, five panels
 EVAL     question sets, eval procedures and per-run results for retrieval and answers
```

![Alt text](https://github.com/Salman-Data-AI/snowflake-cortex-rental-operations-ai-agent/blob/ba4131ca0e0ba1e4e7a985e37d5caf573886212f/docs/other-diagrams/End-to-End%20Rental%20Operations%20AI%20Architecture.png)

### Policy RAG pipeline

```
 6 policy .md files
   ─► SILVER.policy_document_chunks             structure-aware split: 42 chunks, ≤ 512 tokens
   ─► SILVER.policy_chunk_generated_questions   doc2query: 4 AI-written questions per chunk
   ─► GOLD.policy_document_chunks (DT)          chunk + questions → search_text
   ─► GOLD.policy_search (Cortex Search)        hybrid keyword + vector (arctic-embed-l-v2.0) + reranker
   ─► GOLD.answer_policy_question (procedure)   top-5 chunks → AI_COMPLETE (claude-sonnet-4-5)
                                                → {answered | not_covered, answer, cited chunk ids}
                                                cached by input hash
```

### Gold star schema

![Gold star schema](docs/gold_star_schema_er_v2.png)

Reference: [`docs/GOLD_LAYER_DOCUMENTATION.md`](docs/GOLD_LAYER_DOCUMENTATION.md).

---

## Snowflake features used

| Feature | Where |
|---|---|
| Dynamic Tables (incremental, `TARGET_LAG = '3 minutes'`) | Silver structured, all of Gold |
| Cortex AI functions: `AI_CLASSIFY`, `AI_REDACT`, `AI_SENTIMENT`, `AI_TRANSLATE`, `AI_COMPLETE`, `AI_EMBED` | Silver enrichment of tickets/reviews, doc2query, answer generation, LLM judge |
| Cortex Search (hybrid, user-provided vectors) | `GOLD.policy_search` |
| Semantic View + Cortex Analyst | `GOLD.avelto_semantic_view` (10 metrics, 14 dimensions over reservations, reviews, tickets) |
| Cortex Agent | `GOLD.avelto_agent` (`analyst_reservations` + `search_policies` tools) |
| AI Observability | native agent traces via `SNOWFLAKE.LOCAL.GET_AI_OBSERVABILITY_EVENTS`; TruLens on the hand-built RAG |
| Streamlit in Snowflake (container runtime) | `GOLD.avelto_ops_app` on compute pool `AVELTO_APP_POOL` |

---

## The app

`GOLD.avelto_ops_app` has five panels:

| Panel | What it does |
|---|---|
| **KPI Tiles** | total revenue (USD), one-way rental share, approximate fleet utilization (plain SQL on the star schema) |
| **Ticket Triage** | support tickets with the AI category and AI sentiment computed once in Silver |
| **Policy Search** | ranked Cortex Search hits over the policy chunks |
| **Ask Avelto** | natural-language data questions through Cortex Analyst, with the generated SQL shown |
| **Agent Chat** | streamed, multi-turn Cortex Agent chat that combines data and policy answers |

---

## Results

Two question sets: a **golden set** (38 hand-written questions: 30 answerable, 8 out of scope) used as
a regression check, and a **held-out set** (22 verbatim support tickets and reviews) where design and
calibration choices are judged.

**Retrieval** (`policy_search`)

| Setup | Change | Result |
|---|---|---|
| `v0_baseline` | hybrid search, header-based chunks (35) | hit@1 0.967 on golden |
| `v1_doc2query` | + 4 generated questions per chunk | ranking unchanged; much better score separation |
| `v1b_chunking` | + structure-aware chunking (42 chunks) | golden hit@5 1.000, MRR 0.978 |
| `v1b_chunking` held-out | real customer wording | hit@3 0.93, but score AUC 0.62: **no score threshold can decide "not covered"** |

**Grounded answers** (`a1_grounded_answer`): because retrieval scores can't separate answerable from
out-of-scope questions, the LLM decides whether to abstain.

| | Golden | Held-out |
|---|---|---|
| Correct abstention on out-of-scope questions | 8 / 8 | 7 / 8 |
| False abstention on answerable questions | 0 / 30 | 2 / 14 |
| Strict correctness (human-reviewed) | 29 / 30 | 8 / 14 (lenient 12 / 14) |
| Valid citations | 100 % | 100 % |

LLM judge (`openai-gpt-5.4`) vs human review: Cohen's κ 0.77. Held-out failures were mostly in the
answer step and are recorded as findings rather than fixed, to avoid tuning on the test set.

Details: [doc 01](docs/design-knowledge/01_policy_retrieval_evaluation.md) (retrieval),
[doc 03](docs/design-knowledge/03_grounded_answers_and_abstention.md) (answers),
[doc 04](docs/design-knowledge/04_answer_evaluation_methods.md) (judging methods).

---

## Repository layout

```
data/                    source files: FleetOps CSVs, BookWave JSON, policy markdown, tickets, reviews
src/
  bronze-layer-code/     raw loads           {structured, semi-structured, unstructured}-data/NN_*.sql
  silver-layer-code/     clean + AI enrich   (same split)
  gold-layer-code/       star schema, semantic view, search service, answer procedure, agent/
  streamlit/             app infra SQL, app definition, avelto_ops_app/ (streamlit_app.py, pyproject.toml)
evaluation/              schema RENTAL_OPS.EVALUATION: question sets, eval procedures, runs (NN_*.sql)
observability/trulens/   TruLens wrapper and eval runner for GOLD.answer_policy_question
scripts/                 stage_source_files.sh, deploy_streamlit_app.sh
manual-validations/      ad-hoc checks: cost controls, cost reconciliation, observability queries
results/                 sample output (an agent Deep Research report)
docs/
  design-knowledge/      the explainers: what was built, why, alternatives, decisions (start at 00)
  plans/                 gate-by-gate implementation plans with raw results
  GOLD_LAYER_DOCUMENTATION.md, gold_star_schema_er_v2.png
```

SQL scripts are numbered in run order, rerunnable (`CREATE OR REPLACE` / `IF NOT EXISTS`), and each
starts with a header block (purpose, prerequisites, design notes) and ends with a validation query.

---

## Getting started

### Prerequisites

- A Snowflake account (Enterprise) with Cortex AI available in its region. This project runs in
  AWS US West 2; model availability differs by region (see the constraints table in
  [doc 00 §6](docs/design-knowledge/00_project_context.md)).
- [Snowflake CLI](https://docs.snowflake.com/en/developer-guide/snowflake-cli/index) (`snow`) with a
  connection named `rental-dev` (or set `SNOW_CONNECTION`). Key-pair (JWT) auth is recommended,
  since password logins require MFA.
- An X-Small warehouse (`COMPUTE_WH`) and a role that can create databases, Cortex Search services,
  agents and compute pools.

### Build order

```bash
# 1. Database, schemas, stage, file formats
snow sql -c rental-dev -f src/bronze-layer-code/structured-data/01_setup_database_schema_stage.sql

# 2. Upload data/ to @RENTAL_OPS.BRONZE.LANDING
#    (the COPY FILES ... 'snow://workspace/...' statements in Bronze scripts only work in Snowsight)
scripts/stage_source_files.sh all

# 3. Run the remaining scripts layer by layer, in numeric order:
#    src/bronze-layer-code/**  →  src/silver-layer-code/**  →  src/gold-layer-code/**
snow sql -c rental-dev -f <script.sql>

# 4. Evaluation objects and runs (optional)
#    evaluation/01_… → 18_…

# 5. Streamlit app (creates the compute pool, uploads the app, adds a live version)
scripts/deploy_streamlit_app.sh
```

Notes:

- The snow CLI reads `&name` as a template variable, even in comments; run with
  `--enable-templating NONE` if a script trips on it.
- After a Silver `CREATE TABLE … AS SELECT`, re-run `ALTER TABLE … SET CHANGE_TRACKING = TRUE`; the
  Gold incremental dynamic tables need it.
- TruLens (optional): `python3.12 -m venv .venv-trulens && .venv-trulens/bin/pip install -r observability/trulens/requirements.txt`.

---

## Cost

The project is built to be cheap to run. At $3 per credit, each phase has cost well under 1 credit.

- **All dynamic tables are intentionally SUSPENDED.** Refresh one on demand with
  `ALTER DYNAMIC TABLE <name> REFRESH`.
- **AI functions run once,** in Silver plain tables, never inside a dynamic table refresh. The only
  query-time AI calls are in serving procedures, and each is cached by input hash.
- **Suspend the app's compute pool after use.** A Streamlit container app keeps running for up to 3
  days after the last viewer, and compute pools sit outside the warehouse resource monitor:
  ```sql
  ALTER COMPUTE POOL AVELTO_APP_POOL SET AUTO_RESUME = FALSE;
  ALTER COMPUTE POOL AVELTO_APP_POOL SUSPEND;
  ALTER CORTEX SEARCH SERVICE RENTAL_OPS.GOLD.POLICY_SEARCH SUSPEND;
  ```
- Guardrails: a 4-credit monthly resource monitor on the warehouse and a 10-credit account budget
  (`manual-validations/cost-controls.sql`). Measured costs (Analyst message ≈ 0.067 cr, one two-tool
  agent turn ≈ 0.14 cr) are in [doc 07](docs/design-knowledge/07_ai_observability.md) and
  [doc 08](docs/design-knowledge/08_streamlit_app.md).

---

## Status

| Done | Open |
|---|---|
| Medallion pipeline, AI enrichment of tickets and reviews | Scoring decision for partly-right answers (D-open-1) |
| Retrieval eval: baseline → doc2query → structure-aware chunking | Formal Cortex Agent evaluation |
| Grounded answers with LLM abstention, LLM judge + human review | TruLens full runs (T3) |
| Semantic View v2 (reservations, reviews, tickets) | Search over review/ticket text; time dimension in the semantic view |
| Cortex Agent, AI Observability (native traces + TruLens smoke run) | |
| Streamlit app with all five panels | |

---

## Documentation

Start with [`docs/design-knowledge/00_project_context.md`](docs/design-knowledge/00_project_context.md):
object map, phase status, constraints and platform quirks.

| Doc | Topic |
|---|---|
| [01](docs/design-knowledge/01_policy_retrieval_evaluation.md) | Retrieval evaluation: metrics, question sets, results v0 → v1b → held-out |
| [02](docs/design-knowledge/02_chunking_guidelines.md) | Chunking: how policy documents are split and quality-checked |
| [03](docs/design-knowledge/03_grounded_answers_and_abstention.md) | Grounded answers, abstention, answer cache, answer evaluation |
| [04](docs/design-knowledge/04_answer_evaluation_methods.md) | LLM judge, human validation (kappa), strict vs lenient scoring |
| [05](docs/design-knowledge/05_semantic_views.md) | Semantic View: building blocks, join paths, validation |
| [06](docs/design-knowledge/06_cortex_agent.md) | Cortex Agent: tools, routing instructions, scope |
| [07](docs/design-knowledge/07_ai_observability.md) | AI Observability: agent traces, cost per step, TruLens |
| [08](docs/design-knowledge/08_streamlit_app.md) | Streamlit app: container runtime, compute pool lifecycle, deploy flow, panels |

Implementation plans with raw gate results: [`docs/plans/`](docs/plans/).
