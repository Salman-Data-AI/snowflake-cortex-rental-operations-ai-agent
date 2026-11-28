-- =============================================================
-- Gold Layer | Support tickets enriched (Dynamic Table, TARGET_LAG = 3 minutes)
-- Source: RENTAL_OPS.SILVER.support_tickets_enriched (AI_CLASSIFY + AI_REDACT already applied)
--       + RENTAL_OPS.SILVER.support_ticket_sentiment (AI_SENTIMENT label, added 2026-11-27, plan 06 P2)
-- Prereq: silver-layer-code/semi-structured-data/01_support_tickets_enriched.sql
--         silver-layer-code/semi-structured-data/03_support_ticket_sentiment.sql
-- Typed, business-ready; no AI calls here, so refreshes cost no AI tokens.
-- Grain: 1 row per ticket. Joins to GOLD dims via customer_id / reservation_id.
-- Rerun: CREATE OR REPLACE rebuilds the DT (INITIALIZE = ON_CREATE = one refresh), then it is
--        SUSPENDED again (project rule: all DTs stay suspended for cost).
-- Downstream: GOLD.avelto_semantic_view (tickets table) reads this DT by name.
-- =============================================================

CREATE SCHEMA IF NOT EXISTS RENTAL_OPS.GOLD;

-- Silver sources are regular tables: enable change tracking for incremental refresh
ALTER TABLE RENTAL_OPS.SILVER.support_tickets_enriched SET CHANGE_TRACKING = TRUE;
ALTER TABLE RENTAL_OPS.SILVER.support_ticket_sentiment SET CHANGE_TRACKING = TRUE;

CREATE OR REPLACE DYNAMIC TABLE RENTAL_OPS.GOLD.support_tickets_enriched
  TARGET_LAG = '3 minutes' WAREHOUSE = COMPUTE_WH REFRESH_MODE = INCREMENTAL INITIALIZE = ON_CREATE
AS
SELECT
    TRY_TO_NUMBER(TRIM(t.ticket_id))      AS ticket_id,
    TRY_TO_NUMBER(TRIM(t.customer_id))    AS customer_id,      -- FK -> dim_customers.id
    TRY_TO_NUMBER(TRIM(t.reservation_id)) AS reservation_id,   -- FK -> fact_reservations.id (NULL when not given)
    TRIM(t.category)                      AS category,         -- category assigned in source system
    TRIM(t.ai_category)                   AS ai_category,      -- AI_CLASSIFY on raw ticket text
    s.sentiment                           AS ai_sentiment,     -- AI_SENTIMENT label on redacted text (Silver)
    TRIM(t.channel)                       AS channel,
    TRIM(t.status)                        AS status,
    TRY_TO_DATE(TRIM(t.created_date))     AS created_date,
    t.ticket_body::STRING                 AS ticket_body       -- PII-redacted (AI_REDACT); cast from VARIANT
FROM RENTAL_OPS.SILVER.support_tickets_enriched t
LEFT JOIN RENTAL_OPS.SILVER.support_ticket_sentiment s ON s.ticket_id = t.ticket_id;

-- Keep the project rule: dynamic tables stay suspended (one-off REFRESH when needed).
ALTER DYNAMIC TABLE RENTAL_OPS.GOLD.support_tickets_enriched SUSPEND;

-- Validate: row count must equal Silver (300) and Bronze; every ticket has a sentiment
SELECT
    (SELECT COUNT(*) FROM RENTAL_OPS.BRONZE.bronze_support_tickets)   AS bronze_rows,
    (SELECT COUNT(*) FROM RENTAL_OPS.SILVER.support_tickets_enriched) AS silver_rows,
    (SELECT COUNT(*) FROM RENTAL_OPS.GOLD.support_tickets_enriched)   AS gold_rows,
    (SELECT COUNT_IF(ai_sentiment IS NULL) FROM RENTAL_OPS.GOLD.support_tickets_enriched) AS gold_null_sentiment;
-- Expect: refresh_mode INCREMENTAL, scheduling_state SUSPENDED
SHOW DYNAMIC TABLES LIKE 'SUPPORT_TICKETS_ENRICHED' IN SCHEMA RENTAL_OPS.GOLD;
