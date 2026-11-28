-- =============================================================
-- Serving Layer (app) | Streamlit in Snowflake app: Avelto Rental Ops (container runtime)
-- Purpose : one app with five stacked panels (KPI Tiles, Ticket Triage, Policy Search,
--           Ask Avelto, Agent Chat). S1 = empty shell; panels are wired gate by gate.
-- Prereq  : src/streamlit/01_app_infra.sql (AVELTO_APP_POOL, GOLD.streamlit_src)
--           + app files uploaded to @RENTAL_OPS.GOLD.streamlit_src/avelto_ops_app/
--           (scripts/deploy_streamlit_app.sh does both steps, then runs this file).
-- Rerun   : CREATE OR REPLACE re-copies the staged files (= how code updates are deployed),
--           then ADD LIVE VERSION FROM LAST makes that version live.
-- Design notes (plan docs/plans/06_streamlit_app.md):
--   * RUNTIME_NAME SYSTEM$ST_CONTAINER_RUNTIME_PY3_11: app code runs on the compute pool;
--     SQL issued by the app runs on QUERY_WAREHOUSE (COMPUTE_WH, X-Small).
--   * pyproject.toml is MANDATORY in the container runtime (load fails without it), and uv
--     needs a package index even for preinstalled packages (no index = DNS error on pypi.org).
--     Index = Snowflake's PyPI proxy SNOWFLAKE.SNOWPARK.PYPI_SHARED_REPOSITORY (needs database
--     role SNOWFLAKE.PYPI_REPOSITORY_USER; ACCOUNTADMIN has it). No EAI (S-D3, revised 2026-11-27).
--     Apps with an artifact repository cannot also use an EAI.
--   * Owner's rights (ACCOUNTADMIN owns the app): queries run as the owner.
--   * No ampersand anywhere in this file: it breaks `snow sql -f`.
-- =============================================================

CREATE OR REPLACE STREAMLIT RENTAL_OPS.GOLD.avelto_ops_app
  FROM '@RENTAL_OPS.GOLD.streamlit_src/avelto_ops_app'
  MAIN_FILE = 'streamlit_app.py'
  QUERY_WAREHOUSE = COMPUTE_WH
  RUNTIME_NAME = 'SYSTEM$ST_CONTAINER_RUNTIME_PY3_11'
  COMPUTE_POOL = AVELTO_APP_POOL
  ARTIFACT_REPOSITORIES = (snowflake.snowpark.pypi_shared_repository)
  TITLE = 'Avelto Rental Ops'
  COMMENT = 'Avelto rental-operations app: KPI tiles, ticket triage, policy search, Cortex Analyst, Cortex Agent chat.';

ALTER STREAMLIT RENTAL_OPS.GOLD.avelto_ops_app ADD LIVE VERSION FROM LAST;

-- ---------- Validation ----------
-- Expect: one row AVELTO_OPS_APP, title 'Avelto Rental Ops', query_warehouse COMPUTE_WH
SHOW STREAMLITS LIKE 'AVELTO_OPS_APP' IN SCHEMA RENTAL_OPS.GOLD;
-- Expect: main_file streamlit_app.py, runtime_name SYSTEM$ST_CONTAINER_RUNTIME_PY3_11,
--         compute_pool AVELTO_APP_POOL, a live version present
DESCRIBE STREAMLIT RENTAL_OPS.GOLD.avelto_ops_app;
