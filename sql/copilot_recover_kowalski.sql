-- One-shot recovery for the Kowalski patient_data row after a
-- cross-patient intake upload clobbered the demographics. Restores
-- David Kowalski (the canonical seed identity per
-- agent/scripts/last_seed.json) on the chart with FHIR UUID
-- a1b622c3-3b9d-4970-8d50-7990347a7a95.
--
-- Apply via:
--   docker exec -it <openemr-container> mysql -h "$MYSQL_HOST" \
--     -u "$MYSQL_USER" -p"$MYSQL_PASS" "$MYSQL_DATABASE" \
--     < /opt/copilot/copilot_recover_kowalski.sql
-- or via Railway's openemr service shell.
--
-- Safe to re-run.

UPDATE patient_data
SET
  fname = 'David',
  lname = 'Kowalski',
  DOB   = '1948-06-30',
  sex   = 'Male'
WHERE uuid = UNHEX(REPLACE('a1b622c33b9d49708d507990347a7a95', '-', ''));

-- If the above didn't match a row (the UUID was stored in a different
-- byte format), fall back to matching by the original hex value as
-- ramsey/uuid stores it via UuidRegistry::uuidToBytes:
UPDATE patient_data
SET
  fname = 'David',
  lname = 'Kowalski',
  DOB   = '1948-06-30',
  sex   = 'Male'
WHERE uuid = UNHEX('a1b622c33b9d49708d507990347a7a95');

-- Verification:
-- SELECT pid, fname, lname, DOB, sex, HEX(uuid)
--   FROM patient_data
--   WHERE HEX(uuid) = 'A1B622C33B9D49708D507990347A7A95';
