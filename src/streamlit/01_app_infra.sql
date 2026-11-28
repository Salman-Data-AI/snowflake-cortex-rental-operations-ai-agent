-- =============================================================
-- Serving Layer (app) | Infra for the Streamlit in Snowflake app (container runtime)
-- Purpose : dedicated compute pool for the app + internal stage holding the app files.
-- Prereq  : none (SPCS enabled on the account: SYSTEM_COMPUTE_POOL_CPU exists, checked 2026-11-24).
-- Rerun   : IF NOT EXISTS (keeps the pool and the staged files). Metadata only;
--           the pool is created SUSPENDED, so this file costs ~0 credits.
-- Design notes (plan docs/plans/06_streamlit_app.md, S-D1):
--   * CPU_X64_XS, 1 node: the smallest CPU family; caps spend at one node.
--     A non-system pool runs one app per node, which is all we need.
--   * AUTO_SUSPEND_SECS = 1800 (user decision 2026-11-24). Auto-suspend only applies
--     when NO service runs on the pool. A SiS container app stays up until 3 days
--     after its last viewer, so this is a backstop, not the cost control:
--     after each review, suspend the pool explicitly (see the end of this file).
--   * The stage holds src/streamlit/avelto_ops_app/* at avelto_ops_app/ (uploaded by
--     scripts/deploy_streamlit_app.sh). CREATE STREAMLIT copies the files at create time.
--   * No ampersand anywhere in this file: it breaks `snow sql -f`.
-- =============================================================

CREATE COMPUTE POOL IF NOT EXISTS AVELTO_APP_POOL
  MIN_NODES = 1
  MAX_NODES = 1
  INSTANCE_FAMILY = CPU_X64_XS
  AUTO_SUSPEND_SECS = 1800
  AUTO_RESUME = TRUE
  INITIALLY_SUSPENDED = TRUE
  COMMENT = 'Avelto Rental Ops Streamlit app (container runtime). Suspend after each review.';

CREATE STAGE IF NOT EXISTS RENTAL_OPS.GOLD.streamlit_src
  DIRECTORY = (ENABLE = TRUE)
  COMMENT = 'Source files of Streamlit in Snowflake apps (one folder per app).';

-- ---------- Validation ----------
-- Expect: AVELTO_APP_POOL, state SUSPENDED (or IDLE/ACTIVE if the app runs), CPU_X64_XS, 1/1 nodes, auto_suspend_secs 1800
SHOW COMPUTE POOLS LIKE 'AVELTO_APP_POOL';
-- Expect: one stage STREAMLIT_SRC
SHOW STAGES LIKE 'STREAMLIT_SRC' IN SCHEMA RENTAL_OPS.GOLD;

-- ---------- Cost control (run by hand after each review, not part of the deploy) ----------
-- ALTER COMPUTE POOL AVELTO_APP_POOL SUSPEND;
