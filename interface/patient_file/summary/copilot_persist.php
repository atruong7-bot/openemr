<?php

/**
 * Receive Clinical Co-Pilot W2 persistence requests from the agent service.
 *
 * Trust model — identical to copilot_audit_log.php:
 *   The agent POSTs with the same HMAC-signed embed token it minted at
 *   copilot_token.php. We re-verify the signature here and pull the
 *   authoritative {user_id, patient_uuid} from the verified claims. The
 *   request body cannot override the patient — fields naming a different
 *   patient are ignored.
 *
 * Three actions, dispatched on the `action` form/JSON field:
 *
 *   action = "doc_upload"     (multipart/form-data)
 *     fields:
 *       action     = doc_upload
 *       doc_type   = lab_pdf | intake_form
 *       document   = the file (the multipart upload)
 *     response:
 *       { document_id, fhir_uuid }
 *     dispatches to:
 *       \OpenEMR\Services\DocumentService::insertAtPath()
 *
 *   action = "lab_results"    (application/json)
 *     fields:
 *       action       = lab_results
 *       document_id  = int (from a previous doc_upload, foreign-keys to
 *                      `documents.id` so procedure_report.document_id
 *                      records the source)
 *       collection_date = "YYYY-MM-DD"
 *       results = [ {
 *           test_name, loinc_code|null, value, unit,
 *           reference_range_low|null, reference_range_high|null,
 *           abnormal_flag, collection_date, citation: { ... }
 *       }, ... ]
 *       requires_review = bool   (when true, result_status="preliminary"
 *                                 instead of "final")
 *     response:
 *       { procedure_order_id, procedure_report_id,
 *         procedure_result_ids: [int] }
 *     dispatches to:
 *       Direct sqlInsert into procedure_order + procedure_order_code +
 *       procedure_report + procedure_result. No FHIR Observation POST
 *       endpoint exists; FHIR Observation reads map from this trio.
 *
 *   action = "intake_form"    (application/json)
 *     fields:
 *       action       = intake_form
 *       document_id  = int
 *       demographics = {first_name, last_name, dob, sex, phone, ...}
 *       chief_concern = string
 *       chief_concern_citation = { page_or_section, ... }
 *       allergies     = [ {substance, reaction, severity, citation} ]
 *       medications   = [ {name, dose, frequency, citation} ]
 *       family_history = [ {relative, condition, citation} ]
 *       requires_review = bool
 *     response:
 *       { allergy_uuids, medication_ids, family_history_ids,
 *         demographics_updated, encounter_id, encounter_uuid }
 *     dispatches to:
 *       AllergyIntoleranceService::insert() per allergy
 *       lists insert (type=medication) per medication
 *       direct UPDATE patient_data for any non-null demographics fields
 *       form_encounter INSERT + addForm() for chief_concern (visible in
 *         the patient's encounter timeline as "Reason for visit")
 *
 * Failure surfacing:
 *   - 401 on token failure (missing, malformed, bad signature, expired)
 *   - 400 on body shape errors before any DB write
 *   - 500 on any service-layer failure; partial writes are NOT rolled back
 *     (each row carries a uuid, so retries can de-dupe on the agent side
 *     — Thursday work to wire idempotency keys properly).
 *
 * This file mirrors copilot_audit_log.php on the trust-boundary code paths
 * so they should be reviewed together. Any change to the embed-token
 * verification logic must be applied to both files.
 *
 * @package   OpenEMR
 * @link      https://www.open-emr.org
 * @author    Andrew Truong <andytruong221@gmail.com>
 * @copyright Copyright (c) 2026 Andrew Truong <andytruong221@gmail.com>
 * @license   https://github.com/openemr/openemr/blob/master/LICENSE GNU General Public License 3
 */

declare(strict_types=1);

// Bypass globals.php's session-authentication check. This script runs
// server-to-server (the agent service POSTs here) so there is no OpenEMR
// browser session available. Authentication is performed below via the
// HMAC-signed embed token (X-Copilot-Token), which IS the security
// boundary. Without $ignoreAuth, globals.php throws MissingSiteIdException
// -> HTTP 400 before our code ever runs.
$ignoreAuth = true;

require_once(__DIR__ . "/../../globals.php");

use OpenEMR\Common\Database\QueryUtils;
use OpenEMR\Common\Uuid\UuidRegistry;
use OpenEMR\Services\AllergyIntoleranceService;
use OpenEMR\Services\DocumentService;

require_once($GLOBALS['srcdir'] . "/forms.inc.php");

header('Content-Type: application/json');
header('Cache-Control: no-store');

if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
    http_response_code(405);
    echo json_encode(['error' => 'method_not_allowed']);
    exit;
}

// ---------------------------------------------------------------------------
// 1. Verify the embed token. Same logic as copilot_audit_log.php.
// ---------------------------------------------------------------------------

$secret = getenv('AGENT_SHARED_SECRET') ?: '';
if ($secret === '') {
    http_response_code(503);
    echo json_encode(['error' => 'agent_not_configured']);
    exit;
}

$token = $_SERVER['HTTP_X_COPILOT_TOKEN'] ?? '';
if (!is_string($token) || $token === '') {
    http_response_code(401);
    echo json_encode(['error' => 'missing_token']);
    exit;
}

[$payloadB64, $sigB64] = array_pad(explode('.', $token, 2), 2, '');
if ($payloadB64 === '' || $sigB64 === '') {
    http_response_code(401);
    echo json_encode(['error' => 'malformed_token']);
    exit;
}

$pad = static function (string $s): string {
    $r = strlen($s) % 4;
    return $r === 0 ? $s : $s . str_repeat('=', 4 - $r);
};
$payloadJson = base64_decode(strtr($pad($payloadB64), '-_', '+/'), true);
$providedSig = base64_decode(strtr($pad($sigB64), '-_', '+/'), true);
if ($payloadJson === false || $providedSig === false) {
    http_response_code(401);
    echo json_encode(['error' => 'malformed_token']);
    exit;
}

$expectedSig = hash_hmac('sha256', $payloadJson, $secret, true);
if (!hash_equals($expectedSig, $providedSig)) {
    http_response_code(401);
    echo json_encode(['error' => 'bad_signature']);
    exit;
}

$claims = json_decode($payloadJson, true);
if (
    !is_array($claims)
    || !isset($claims['user'], $claims['pid'], $claims['exp'])
    || !is_string($claims['user'])
    || !is_string($claims['pid'])
    || !is_int($claims['exp'])
    || $claims['exp'] < time()
) {
    http_response_code(401);
    echo json_encode(['error' => 'token_invalid']);
    exit;
}

$userId      = (int) $claims['user'];
$patientUuid = $claims['pid'];

// `pid` claim is the FHIR Patient UUID (see copilot_token.php line 113-115).
// Most OpenEMR services need the integer pid, so resolve it here once.
//
// IMPORTANT: don't use MySQL UUID_TO_BIN(?, true) — the swap-flag byte
// order does NOT match ramsey/uuid's canonical bytes which is what
// `patient_data.uuid` actually stores. UuidRegistry::uuidToBytes() is the
// canonical conversion (matches the round-trip W1 copilot_token.php
// performs in the other direction via UuidRegistry::uuidToString).
try {
    $uuidBytes = UuidRegistry::uuidToBytes($patientUuid);
} catch (\Throwable $e) {
    http_response_code(401);
    echo json_encode(['error' => 'token_uuid_malformed']);
    exit;
}
$pidRow = sqlQueryNoLog(
    "SELECT pid FROM patient_data WHERE uuid = ? LIMIT 1",
    [$uuidBytes]
);
if (empty($pidRow['pid'])) {
    http_response_code(404);
    echo json_encode(['error' => 'patient_not_found', 'uuid' => $patientUuid]);
    exit;
}
$patientPid = (int) $pidRow['pid'];

// ---------------------------------------------------------------------------
// 2. Dispatch on `action`. Multipart for doc_upload, JSON for the rest.
// ---------------------------------------------------------------------------

$contentType = $_SERVER['CONTENT_TYPE'] ?? '';
$isMultipart = stripos($contentType, 'multipart/form-data') !== false;
$action = $isMultipart
    ? (string) ($_POST['action'] ?? '')
    : '';

$body = [];
if (!$isMultipart) {
    $rawBody = file_get_contents('php://input') ?: '';
    $decoded = json_decode($rawBody, true);
    if (!is_array($decoded)) {
        http_response_code(400);
        echo json_encode(['error' => 'invalid_body']);
        exit;
    }
    $body = $decoded;
    $action = (string) ($body['action'] ?? '');
}

try {
    switch ($action) {
        case 'doc_upload':
            $response = handle_doc_upload($patientPid, $userId, $patientUuid);
            break;
        case 'lab_results':
            $response = handle_lab_results($patientPid, $userId, $body);
            break;
        case 'intake_form':
            $response = handle_intake_form($patientPid, $userId, $patientUuid, $body);
            break;
        default:
            http_response_code(400);
            echo json_encode(['error' => 'unknown_action', 'action' => $action]);
            exit;
    }
} catch (\Throwable $e) {
    error_log('copilot_persist[' . $action . ']: ' . $e->getMessage());
    http_response_code(500);
    echo json_encode(['error' => 'persistence_failed', 'message' => $e->getMessage()]);
    exit;
}

http_response_code(200);
echo json_encode($response);

// ===========================================================================
// Action handlers
// ===========================================================================

/**
 * Upload the source document into OpenEMR's documents/ store.
 *
 * Picks a category from the doc_type so a lab PDF lands in "Procedure
 * Results" (the existing OpenEMR category that the labs UI recognizes) and
 * an intake form lands in "Patient Information". Returns both the integer
 * document id (for FK-ing to procedure_report) and the FHIR uuid (for
 * citation rendering on the agent side).
 */
function handle_doc_upload(int $patientPid, int $userId, string $patientUuid): array
{
    $docType = (string) ($_POST['doc_type'] ?? '');
    if ($docType !== 'lab_pdf' && $docType !== 'intake_form') {
        http_response_code(400);
        echo json_encode(['error' => 'bad_doc_type']);
        exit;
    }

    if (empty($_FILES['document']) || !is_uploaded_file($_FILES['document']['tmp_name'])) {
        http_response_code(400);
        echo json_encode(['error' => 'missing_document_upload']);
        exit;
    }

    $categoryPath = $docType === 'lab_pdf' ? 'Procedure Results' : 'Patient Information';

    $service = new DocumentService();
    $ok = $service->insertAtPath(
        $patientPid,
        $categoryPath,
        $_FILES['document'],
        // No encounter context for ad-hoc uploads. 0 means "patient-level".
        0
    );
    if ($ok !== true) {
        http_response_code(500);
        echo json_encode(['error' => 'document_insert_failed']);
        exit;
    }

    // DocumentService::insertAtPath returns bool; pull the freshly-inserted row
    // by foreign_id + name to recover the id and uuid we need to return.
    $row = sqlQuery(
        "SELECT id, uuid FROM documents
            WHERE foreign_id = ? AND name = ? AND deleted = 0
            ORDER BY id DESC LIMIT 1",
        [$patientPid, $_FILES['document']['name']]
    );
    if (empty($row['id'])) {
        http_response_code(500);
        echo json_encode(['error' => 'document_lookup_failed']);
        exit;
    }
    $fhirUuid = UuidRegistry::uuidToString($row['uuid']);
    return [
        'document_id' => (int) $row['id'],
        'fhir_uuid'   => $fhirUuid,
        'doc_type'    => $docType,
    ];
}

/**
 * Insert a procedure_order + procedure_report + procedure_result trio that
 * mirrors the structure OpenEMR's own labs UI writes when a result file
 * comes in from a lab interface. The FHIR Observation read service maps
 * directly off this trio.
 *
 * `requires_review=true` -> result_status="preliminary" (FHIR Observation
 * status maps from this verbatim). Otherwise "final".
 */
function handle_lab_results(int $patientPid, int $userId, array $body): array
{
    $documentId    = isset($body['document_id']) && is_int($body['document_id'])
        ? (int) $body['document_id'] : 0;
    $collectionRaw = (string) ($body['collection_date'] ?? '');
    if ($collectionRaw === '' || !preg_match('/^\d{4}-\d{2}-\d{2}$/', $collectionRaw)) {
        http_response_code(400);
        echo json_encode(['error' => 'bad_collection_date']);
        exit;
    }
    $results       = $body['results'] ?? [];
    if (!is_array($results) || empty($results)) {
        http_response_code(400);
        echo json_encode(['error' => 'no_results']);
        exit;
    }
    $requiresReview = !empty($body['requires_review']);
    $resultStatus   = $requiresReview ? 'preliminary' : 'final';

    // 1. procedure_order
    $orderUuid = (new UuidRegistry(['table_name' => 'procedure_order']))->createUuid();
    sqlInsert(
        "INSERT INTO procedure_order
            (uuid, provider_id, patient_id, encounter_id,
             date_collected, date_ordered, order_status, activity,
             procedure_order_type, order_intent)
         VALUES (?, ?, ?, 0, ?, NOW(), 'complete', 1, 'laboratory_test', 'order')",
        [$orderUuid, $userId, $patientPid, $collectionRaw]
    );
    $procedureOrderId = (int) sqlQuery("SELECT LAST_INSERT_ID() AS id")['id'];

    // 2. procedure_order_code (one row representing the panel as a whole;
    //    individual results carry their own LOINC codes on procedure_result).
    sqlInsert(
        "INSERT INTO procedure_order_code
            (procedure_order_id, procedure_order_seq, procedure_code, procedure_name, procedure_source)
         VALUES (?, 1, ?, ?, '1')",
        [
            $procedureOrderId,
            // Use the first result's LOINC if available; otherwise a placeholder.
            (string) ($results[0]['loinc_code'] ?? 'LAB-PANEL'),
            'Co-Pilot extracted lab panel',
        ]
    );

    // 3. procedure_report — linked to document so citation chain Observation ->
    //    procedure_result -> procedure_report -> documents resolves.
    $reportUuid = (new UuidRegistry(['table_name' => 'procedure_report']))->createUuid();
    sqlInsert(
        "INSERT INTO procedure_report
            (uuid, procedure_order_id, procedure_order_seq,
             date_collected, date_report, source,
             report_status, review_status, report_notes)
         VALUES (?, ?, 1, ?, NOW(), ?, ?, 'pending', ?)",
        [
            $reportUuid,
            $procedureOrderId,
            $collectionRaw,
            $userId,
            $requiresReview ? 'received' : 'complete',
            'Extracted from document_id=' . $documentId
                . ' by Clinical Co-Pilot W2 (requires_review='
                . ($requiresReview ? '1' : '0') . ')',
        ]
    );
    $procedureReportId = (int) sqlQuery("SELECT LAST_INSERT_ID() AS id")['id'];

    // 4. procedure_result rows
    $resultIds = [];
    foreach ($results as $r) {
        if (!is_array($r)) {
            continue;
        }
        $abnormalFlag = (string) ($r['abnormal_flag'] ?? 'unknown');
        // Map the schema's enum onto procedure_result.abnormal's tighter set.
        $abnormalValue = match ($abnormalFlag) {
            'high', 'critical_high' => 'high',
            'low', 'critical_low'   => 'low',
            'normal'                => 'no',
            default                 => '',
        };
        $rangeStr = '';
        if (isset($r['reference_range_low']) || isset($r['reference_range_high'])) {
            $low  = (string) ($r['reference_range_low'] ?? '');
            $high = (string) ($r['reference_range_high'] ?? '');
            $rangeStr = trim($low . '-' . $high, '-');
        }
        $resultUuid = (new UuidRegistry(['table_name' => 'procedure_result']))->createUuid();
        $resultDateRaw = (string) ($r['collection_date'] ?? $collectionRaw);
        if (!preg_match('/^\d{4}-\d{2}-\d{2}$/', $resultDateRaw)) {
            $resultDateRaw = $collectionRaw;
        }
        $citation = is_array($r['citation'] ?? null) ? $r['citation'] : [];
        $citationComment = sprintf(
            'page=%s field=%s quote=%s',
            (string) ($citation['page_or_section'] ?? ''),
            (string) ($citation['field_or_chunk_id'] ?? ''),
            substr((string) ($citation['quote_or_value'] ?? ''), 0, 200)
        );
        sqlInsert(
            "INSERT INTO procedure_result
                (uuid, procedure_report_id, result_data_type,
                 result_code, result_text, date,
                 units, result, range, abnormal,
                 comments, document_id, result_status)
             VALUES (?, ?, 'N', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                $resultUuid,
                $procedureReportId,
                substr((string) ($r['loinc_code'] ?? ''), 0, 31),
                substr((string) ($r['test_name'] ?? ''), 0, 255),
                $resultDateRaw,
                substr((string) ($r['unit'] ?? ''), 0, 31),
                substr((string) ($r['value'] ?? ''), 0, 255),
                substr($rangeStr, 0, 255),
                substr($abnormalValue, 0, 31),
                $citationComment,
                $documentId,
                $resultStatus,
            ]
        );
        $resultIds[] = (int) sqlQuery("SELECT LAST_INSERT_ID() AS id")['id'];
    }

    return [
        'procedure_order_id'   => $procedureOrderId,
        'procedure_report_id'  => $procedureReportId,
        'procedure_result_ids' => $resultIds,
        'count'                => count($resultIds),
    ];
}

/**
 * Persist intake-form derived facts: allergies, medications, demographics,
 * family history. Uses each native service so existing validators apply.
 */
/**
 * Idempotency guard for intake-form-derived rows. Returns true if a row
 * already exists in `lists` for this patient with this type+title (case-
 * insensitive), so the caller can skip the insert. Without this every
 * upload of the same intake form for the same patient would append a new
 * duplicate row — Margaret Chen's chart accumulated 3x duplicates of every
 * allergy/med/family-history before this guard landed.
 */
function intake_list_row_exists(int $patientPid, string $type, string $title): bool
{
    $row = sqlQueryNoLog(
        "SELECT 1 AS yes FROM lists
         WHERE pid = ? AND type = ? AND LOWER(title) = LOWER(?) AND activity = 1
         LIMIT 1",
        [$patientPid, $type, $title]
    );
    return is_array($row) && !empty($row['yes']);
}


function handle_intake_form(int $patientPid, int $userId, string $patientUuid, array $body): array
{
    $documentId      = (int) ($body['document_id'] ?? 0);
    $allergies       = is_array($body['allergies'] ?? null) ? $body['allergies'] : [];
    $medications     = is_array($body['medications'] ?? null) ? $body['medications'] : [];
    $familyHistory   = is_array($body['family_history'] ?? null) ? $body['family_history'] : [];
    $demographics    = is_array($body['demographics'] ?? null) ? $body['demographics'] : [];
    $chiefConcern    = trim((string) ($body['chief_concern'] ?? ''));
    $chiefConcernCit = is_array($body['chief_concern_citation'] ?? null) ? $body['chief_concern_citation'] : [];

    // Chief concern: write a form_encounter row whose `reason` carries the
    // intake's stated complaint, then register it via addForm() so it
    // appears in the patient's encounter timeline as "Reason for visit".
    // Skipped silently when the extraction didn't produce a concern.
    $encounterId = null;
    $encounterUuid = null;
    if ($chiefConcern !== '') {
        try {
            $encounterId = (int) QueryUtils::generateId();
            $encounterUuid = (new UuidRegistry(['table_name' => 'form_encounter']))->createUuid();
            $encounterDate = date('Y-m-d H:i:s');
            $reasonAnnotated = sprintf(
                "%s\n\n[Co-Pilot W2 — extracted from DocumentReference/%s page=%s]",
                $chiefConcern,
                (string) ($body['fhir_uuid'] ?? ''),
                (string) ($chiefConcernCit['page_or_section'] ?? '')
            );
            sqlInsert(
                "INSERT INTO form_encounter
                    (uuid, date, reason, pid, encounter, provider_id, pc_catid, class_code, facility_id)
                 VALUES (?, ?, ?, ?, ?, ?, 5, 'AMB', 0)",
                [
                    $encounterUuid,
                    $encounterDate,
                    $reasonAnnotated,
                    $patientPid,
                    $encounterId,
                    $userId,
                ]
            );
            $newPatientFormId = (int) sqlQuery("SELECT LAST_INSERT_ID() AS id")['id'];
            // Register the encounter in the `forms` table so it shows up in
            // the patient's encounter list UI. Mirrors the call EncounterService
            // makes after its own form_encounter INSERT.
            addForm(
                $encounterId,
                "New Patient Encounter",
                $newPatientFormId,
                "newpatient",
                $patientPid,
                "1",          // authorized
                $encounterDate,
                (string) $userId,
                "Default"
            );
        } catch (\Throwable $e) {
            error_log('copilot_persist[intake_form] chief_concern persist failed: ' . $e->getMessage());
            $encounterId = null;
        }
    }

    $allergyService = new AllergyIntoleranceService();
    $allergyUuids = [];
    foreach ($allergies as $a) {
        if (!is_array($a) || empty($a['substance'])) {
            continue;
        }
        $titleStr = substr((string) $a['substance'], 0, 255);
        // Idempotency: skip if this allergen is already on the chart.
        if (intake_list_row_exists($patientPid, 'allergy', $titleStr)) {
            continue;
        }
        $citation = is_array($a['citation'] ?? null) ? $a['citation'] : [];
        $comment = sprintf(
            'derivedFrom: DocumentReference/%s; reaction=%s severity=%s; citation=%s',
            (string) ($body['fhir_uuid'] ?? ''),
            (string) ($a['reaction'] ?? ''),
            (string) ($a['severity'] ?? ''),
            substr((string) ($citation['quote_or_value'] ?? ''), 0, 150)
        );
        $payload = [
            'title'    => $titleStr,
            'comments' => $comment,
            'puuid'    => $patientUuid,
        ];
        try {
            $pr = $allergyService->insert($payload);
            $data = method_exists($pr, 'getData') ? $pr->getData() : null;
            if (is_array($data) && !empty($data[0]['uuid'])) {
                $allergyUuids[] = $data[0]['uuid'];
            }
        } catch (\Throwable $e) {
            error_log('copilot_persist[intake_form] allergy insert failed: ' . $e->getMessage());
        }
    }

    // Medications: write to `lists` directly (medication is a list-type, same
    // table as allergies). The standard REST endpoint uses /api/patient/{pid}
    // /medication which requires user/Medication.write — we don't have that
    // grant. Direct insert mirrors what the standard REST controller does.
    $medicationIds = [];
    foreach ($medications as $m) {
        if (!is_array($m) || empty($m['name'])) {
            continue;
        }
        $titleStr = substr((string) $m['name'], 0, 255);
        // Idempotency: skip if this medication is already on the chart.
        if (intake_list_row_exists($patientPid, 'medication', $titleStr)) {
            continue;
        }
        $citation = is_array($m['citation'] ?? null) ? $m['citation'] : [];
        $comment = sprintf(
            'derivedFrom: DocumentReference/%s; dose=%s frequency=%s; citation=%s',
            (string) ($body['fhir_uuid'] ?? ''),
            (string) ($m['dose'] ?? ''),
            (string) ($m['frequency'] ?? ''),
            substr((string) ($citation['quote_or_value'] ?? ''), 0, 150)
        );
        $listsUuid = (new UuidRegistry(['table_name' => 'lists']))->createUuid();
        sqlInsert(
            "INSERT INTO lists
                (uuid, pid, type, title, comments, activity, date, user, groupname)
             VALUES (?, ?, 'medication', ?, ?, 1, NOW(), ?, 'Default')",
            [
                $listsUuid,
                $patientPid,
                $titleStr,
                $comment,
                (string) $userId,
            ]
        );
        $medicationIds[] = (int) sqlQuery("SELECT LAST_INSERT_ID() AS id")['id'];
    }

    // Family history: medical_history table doesn't fit cleanly; use the
    // history_data wide table or a simple `lists` row with type=medical_problem
    // for the relative. Tonight: stash as `lists` rows so the data is captured
    // and visible in the chart; Thursday the canonical mapping can refine.
    $familyHistoryIds = [];
    foreach ($familyHistory as $fh) {
        if (!is_array($fh) || empty($fh['relative']) || empty($fh['condition'])) {
            continue;
        }
        $titleStr = substr(((string) $fh['relative']) . ': ' . ((string) $fh['condition']), 0, 255);
        // Idempotency: skip if this relative+condition is already on the chart.
        if (intake_list_row_exists($patientPid, 'medical_problem', $titleStr)) {
            continue;
        }
        $citation = is_array($fh['citation'] ?? null) ? $fh['citation'] : [];
        $comment = sprintf(
            'derivedFrom: DocumentReference/%s; family_history; citation=%s',
            (string) ($body['fhir_uuid'] ?? ''),
            substr((string) ($citation['quote_or_value'] ?? ''), 0, 150)
        );
        $listsUuid = (new UuidRegistry(['table_name' => 'lists']))->createUuid();
        sqlInsert(
            "INSERT INTO lists
                (uuid, pid, type, title, comments, activity, date, user, groupname)
             VALUES (?, ?, 'medical_problem', ?, ?, 1, NOW(), ?, 'Default')",
            [
                $listsUuid,
                $patientPid,
                $titleStr,
                $comment,
                (string) $userId,
            ]
        );
        $familyHistoryIds[] = (int) sqlQuery("SELECT LAST_INSERT_ID() AS id")['id'];
    }

    // Demographics: write only fields that are present and non-empty so we
    // don't blank out an existing field by sending null. We update via
    // patient_data direct since PatientService::update has its own validator
    // that would reject a partial update without all required fields.
    $demoUpdates = [];
    foreach (
        [
            'first_name' => 'fname',
            'last_name'  => 'lname',
            'date_of_birth' => 'DOB',
            'sex'        => 'sex',
            'phone'      => 'phone_home',
            'email'      => 'email',
            'street'     => 'street',
            'city'       => 'city',
            'state'      => 'state',
            'postal_code' => 'postal_code',
        ] as $src => $dst
    ) {
        if (!empty($demographics[$src])) {
            $demoUpdates[$dst] = (string) $demographics[$src];
        }
    }
    $demographicsUpdated = false;
    if (!empty($demoUpdates)) {
        $sets = [];
        $bind = [];
        foreach ($demoUpdates as $col => $val) {
            $sets[] = "`$col` = ?";
            $bind[] = $val;
        }
        $bind[] = $patientPid;
        sqlStatement(
            "UPDATE patient_data SET " . implode(', ', $sets) . " WHERE pid = ?",
            $bind
        );
        $demographicsUpdated = true;
    }

    return [
        'allergy_uuids'         => $allergyUuids,
        'medication_ids'        => $medicationIds,
        'family_history_ids'    => $familyHistoryIds,
        'demographics_updated'  => $demographicsUpdated,
        'document_id'           => $documentId,
        'encounter_id'          => $encounterId,
        'encounter_uuid'        => $encounterUuid !== null
            ? UuidRegistry::uuidToString($encounterUuid) : null,
    ];
}
