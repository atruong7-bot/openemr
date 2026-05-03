--
-- Clinical Co-Pilot audit log.
--
-- Purpose-built table for the AI agent's per-turn audit trail (separate from
-- OpenEMR's existing `api_log` and `audit_master`). One row per /chat turn:
-- who asked, about whom, when, with what tools, did verification pass, and
-- a deep-link to the corresponding Langfuse trace for full reconstruction.
--
-- HIPAA / PHI rationale (AUDIT.md §1.2 — api_log already stores full PHI
-- response bodies and any backup carries that exposure forward):
-- this table stores SHA-256 hashes of the prompt and reply text, never the
-- text itself. Lengths are kept so cost/regression analysis can quantify
-- input/output size without reading content. The Langfuse trace URL is the
-- escape hatch for full reconstruction during a compliance investigation
-- and can be revoked separately from the database (rotate Langfuse keys
-- and the trace becomes unreadable; rotating the DB row is independent).
--
-- Retention: this table is the source of truth for "did Dr. X access
-- patient Y on date Z?". A 7-year retention window is the conservative
-- HIPAA default for medical records access logs; ARCHITECTURE.md ties
-- the actual retention policy to the deployment's BAA. The
-- (patient_uuid, created_at) and (user_id, created_at) indexes both
-- support efficient retention queries.
--
-- Inserted by `interface/patient_file/summary/copilot_audit_log.php`,
-- which is the only authorized writer (the agent POSTs each turn there
-- with its embed-token signature; the PHP endpoint verifies the token
-- and inserts).
--
-- @package   OpenEMR
-- @link      https://www.open-emr.org
-- @author    Andrew Truong <andytruong221@gmail.com>
-- @copyright Copyright (c) 2026 Andrew Truong <andytruong221@gmail.com>
-- @license   https://github.com/openemr/openemr/blob/master/LICENSE GNU General Public License 3
--

CREATE TABLE IF NOT EXISTS `copilot_audit_log` (
  `id`                     bigint(20)   NOT NULL AUTO_INCREMENT,
  `created_at`             timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  -- Physician identity from the verified embed token (OpenEMR users.id).
  `user_id`                bigint(20)   NOT NULL,
  -- FHIR Patient resource id the chart was scoped to.
  `patient_uuid`           char(36)     NOT NULL,
  -- Per-conversation identifier (UUIDv4) the agent generates.
  `session_id`             varchar(64)  NOT NULL,
  -- SHA-256 hex of the user prompt and the final agent reply. PHI-safe.
  `prompt_hash`            char(64)     NOT NULL,
  `reply_hash`             char(64)     NOT NULL,
  -- Length lets us reason about input/output volume without storing text.
  `prompt_length`          int          NOT NULL,
  `reply_length`           int          NOT NULL,
  -- Tool-call surface for this turn.
  `tool_call_count`        smallint     NOT NULL DEFAULT 0,
  `tool_call_names`        varchar(255) DEFAULT NULL,
  -- Verification layer result.
  `verification_passed`    tinyint(1)   DEFAULT NULL,
  `verification_rewritten` tinyint(1)   DEFAULT NULL,
  -- Deep-link to the Langfuse trace that has the full per-turn detail.
  `trace_url`              varchar(512) DEFAULT NULL,
  -- Cost / model accounting.
  `model`                  varchar(64)  DEFAULT NULL,
  `input_tokens`           int          DEFAULT NULL,
  `output_tokens`          int          DEFAULT NULL,
  `cache_read_tokens`      int          DEFAULT NULL,
  `cache_creation_tokens`  int          DEFAULT NULL,
  `total_duration_ms`      int          DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_user_created`    (`user_id`, `created_at`),
  KEY `idx_patient_created` (`patient_uuid`, `created_at`),
  KEY `idx_session`         (`session_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;
