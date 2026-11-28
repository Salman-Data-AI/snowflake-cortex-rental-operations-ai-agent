-- =============================================================
-- Silver Layer | Support tickets: AI_SENTIMENT side table
-- Prereq : silver-layer-code/semi-structured-data/01_support_tickets_enriched.sql
-- Rerunnable (CREATE OR REPLACE). Re-runs AI_SENTIMENT on all 300 tickets
-- (34,313 chars ≈ 9K input tokens, < 0.02 cr). Plain table: AI runs once, not per refresh.
-- Design notes (doc 08 P-D2, plan 06 P2):
--   * Separate table instead of a new column in SILVER.support_tickets_enriched:
--     rebuilding that CTAS would re-run AI_CLASSIFY + AI_REDACT on every ticket.
--   * Input = the PII-REDACTED ticket_body from Silver (no PII sent to the model again;
--     the redaction placeholders do not carry sentiment).
--   * Output = overall label, same extraction as SILVER.reviews_enriched:
--     positive | negative | neutral | mixed | unknown. A label, not a numeric score.
--   * ticket_id kept as written in Silver (VARCHAR) so the Gold DT joins on the raw key.
-- =============================================================

CREATE OR REPLACE TABLE RENTAL_OPS.SILVER.support_ticket_sentiment AS
SELECT
    ticket_id,
    AI_SENTIMENT(ticket_body):categories[0]:sentiment::STRING AS sentiment
FROM RENTAL_OPS.SILVER.support_tickets_enriched;

-- CTAS resets change tracking; the Gold incremental DT needs it.
ALTER TABLE RENTAL_OPS.SILVER.support_ticket_sentiment SET CHANGE_TRACKING = TRUE;

-- Validate: expect 300 rows, 300 distinct ticket_ids, 0 NULL sentiment, labels in the 5-value set
SELECT COUNT(*)                   AS row_count,
       COUNT(DISTINCT ticket_id)  AS distinct_ticket_ids,
       COUNT_IF(sentiment IS NULL) AS null_sentiment,
       COUNT_IF(sentiment NOT IN ('positive', 'negative', 'neutral', 'mixed', 'unknown')) AS unexpected_labels
FROM RENTAL_OPS.SILVER.support_ticket_sentiment;

-- Distribution (informational)
SELECT sentiment, COUNT(*) AS tickets
FROM RENTAL_OPS.SILVER.support_ticket_sentiment GROUP BY 1 ORDER BY 2 DESC;
