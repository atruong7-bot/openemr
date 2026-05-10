-- Idempotent dedup for lab panels persisted via Co-Pilot's intake-form
-- pipeline (handle_lab_results in interface/patient_file/summary/copilot_persist.php).
-- Run once per OpenEMR install that accumulated duplicate lab data before
-- the lab-panel-existing guard landed (commit 2026-05-10).
--
-- Symptom: re-uploading the same lab PDF for the same patient+date created
-- a fresh procedure_order + procedure_report + N procedure_result rows
-- every time. Margaret Chen accumulated 13 procedure_result rows for an
-- 8-test panel (the 5 lipid components persisted twice).
--
-- Strategy: collapse on the natural key (patient_id, date_collected,
-- result_code, result, units). Keep the EARLIEST procedure_result row per
-- key; delete the rest. Then prune any procedure_report whose result rows
-- all got cleaned up. Then prune any procedure_order whose reports all got
-- cleaned up.
--
-- Apply via:
--   docker exec -it <openemr-container> mysql -h "$MYSQL_HOST" \
--     -u "$MYSQL_USER" -p"$MYSQL_PASS" "$MYSQL_DATABASE" \
--     < /opt/copilot/copilot_dedup_labs.sql
-- or, on Railway, via the project's mysql8 service shell.
--
-- Safe to re-run: the natural key uniqueness is preserved after the first
-- pass, so subsequent runs match zero rows.

-- 1) Collapse duplicate procedure_result rows. Keep the lowest
--    procedure_result_id per (patient via procedure_order, date_collected,
--    result_code, result, units) tuple.
DELETE pr1 FROM procedure_result pr1
INNER JOIN procedure_result pr2
  ON pr1.result_code = pr2.result_code
  AND pr1.result      = pr2.result
  AND pr1.units       = pr2.units
  AND pr1.procedure_result_id > pr2.procedure_result_id
INNER JOIN procedure_report rep1 ON rep1.procedure_report_id = pr1.procedure_report_id
INNER JOIN procedure_order  ord1 ON ord1.procedure_order_id  = rep1.procedure_order_id
INNER JOIN procedure_report rep2 ON rep2.procedure_report_id = pr2.procedure_report_id
INNER JOIN procedure_order  ord2 ON ord2.procedure_order_id  = rep2.procedure_order_id
WHERE ord1.patient_id     = ord2.patient_id
  AND ord1.date_collected = ord2.date_collected;

-- 2) Drop now-empty procedure_report rows (no surviving procedure_result
--    children). Limit to Co-Pilot-sourced reports — identifiable by the
--    report_notes prefix the persist code writes.
DELETE rep FROM procedure_report rep
LEFT JOIN procedure_result pr ON pr.procedure_report_id = rep.procedure_report_id
WHERE pr.procedure_result_id IS NULL
  AND rep.report_notes LIKE 'Extracted from document_id=%';

-- 3) Drop now-empty procedure_order rows (no surviving procedure_report
--    children). Limit to Co-Pilot-sourced orders — identifiable by
--    procedure_order_type and the LAB-PANEL placeholder code OR the
--    presence of a procedure_order_code with procedure_name like
--    'Co-Pilot extracted lab panel'.
DELETE ord FROM procedure_order ord
LEFT JOIN procedure_report rep ON rep.procedure_order_id = ord.procedure_order_id
INNER JOIN procedure_order_code poc ON poc.procedure_order_id = ord.procedure_order_id
WHERE rep.procedure_report_id IS NULL
  AND ord.procedure_order_type = 'laboratory_test'
  AND poc.procedure_name = 'Co-Pilot extracted lab panel';

-- 4) Drop the orphaned procedure_order_code rows for any orders we just
--    deleted in step 3 (procedure_order_code has no FK cascade).
DELETE poc FROM procedure_order_code poc
LEFT JOIN procedure_order ord ON ord.procedure_order_id = poc.procedure_order_id
WHERE ord.procedure_order_id IS NULL
  AND poc.procedure_name = 'Co-Pilot extracted lab panel';

-- Verification queries (uncomment to run):
-- SELECT ord.patient_id, ord.date_collected, pr.result_code, pr.result, pr.units, COUNT(*) AS cnt
--   FROM procedure_result pr
--   INNER JOIN procedure_report rep ON rep.procedure_report_id = pr.procedure_report_id
--   INNER JOIN procedure_order  ord ON ord.procedure_order_id  = rep.procedure_order_id
--   WHERE ord.procedure_order_type = 'laboratory_test'
--   GROUP BY ord.patient_id, ord.date_collected, pr.result_code, pr.result, pr.units
--   HAVING cnt > 1;
--
-- SELECT ord.patient_id, ord.date_collected, COUNT(DISTINCT rep.procedure_report_id) AS reports
--   FROM procedure_order ord
--   INNER JOIN procedure_report rep ON rep.procedure_order_id = ord.procedure_order_id
--   WHERE ord.procedure_order_type = 'laboratory_test'
--   GROUP BY ord.patient_id, ord.date_collected
--   HAVING reports > 1;
