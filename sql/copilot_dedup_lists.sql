-- Idempotent dedup for the `lists` table — run once per patient that has
-- accumulated duplicate Co-Pilot-derived intake-form rows (allergy /
-- medication / medical_problem). Keeps the EARLIEST row per
-- (pid, type, title) and deletes the rest.
--
-- Use case: before the dedupe-on-insert guard landed in copilot_persist.php
-- (commit ~2026-05-09), every intake-form upload for the same patient
-- created a fresh duplicate row. Margaret Chen accumulated 3x dupes of
-- every Penicillin / Sulfa / shellfish allergy + every family history
-- entry + every current medication.
--
-- Apply via:
--   docker exec -it <openemr-container> mysql -h "$MYSQL_HOST" \
--     -u "$MYSQL_USER" -p"$MYSQL_PASS" "$MYSQL_DATABASE" \
--     < /opt/copilot/copilot_dedup_lists.sql
-- or, on Railway, via the project's mysql8 service shell.
--
-- Safe to re-run: a deduped table has each (pid, type, title) appear
-- exactly once, so the DELETE clause matches zero rows on a second run.

-- 1) Allergies
DELETE l1 FROM lists l1
INNER JOIN lists l2
  ON l1.pid = l2.pid
  AND l1.type = l2.type
  AND LOWER(l1.title) = LOWER(l2.title)
  AND l1.id > l2.id
WHERE l1.type = 'allergy';

-- 2) Medications
DELETE l1 FROM lists l1
INNER JOIN lists l2
  ON l1.pid = l2.pid
  AND l1.type = l2.type
  AND LOWER(l1.title) = LOWER(l2.title)
  AND l1.id > l2.id
WHERE l1.type = 'medication';

-- 3) Medical problems (includes family-history rows persisted as medical_problem)
DELETE l1 FROM lists l1
INNER JOIN lists l2
  ON l1.pid = l2.pid
  AND l1.type = l2.type
  AND LOWER(l1.title) = LOWER(l2.title)
  AND l1.id > l2.id
WHERE l1.type = 'medical_problem';

-- Verification query (uncomment to run):
-- SELECT pid, type, title, COUNT(*) AS cnt FROM lists
--   WHERE type IN ('allergy','medication','medical_problem')
--   GROUP BY pid, type, title HAVING cnt > 1;
