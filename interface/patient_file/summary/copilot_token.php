<?php

/**
 * Mint a short-lived HMAC token that authorizes the Clinical Co-Pilot agent
 * to access a single patient's record on behalf of the logged-in OpenEMR user.
 *
 * The token is bound to {user_id, patient_pid, exp} and signed with a shared
 * secret held by the agent service. The agent verifies the signature on every
 * /chat request and derives the patient_pid from token claims — never from a
 * client-supplied parameter. This is the trust boundary between the EHR and
 * the agent service.
 *
 * Returns JSON: {"token": "...", "exp": <unix_ts>, "agent_url": "..."}
 *
 * @package   OpenEMR
 * @link      https://www.open-emr.org
 * @author    Andrew Truong <andytruong221@gmail.com>
 * @copyright Copyright (c) 2026 Andrew Truong <andytruong221@gmail.com>
 * @license   https://github.com/openemr/openemr/blob/master/LICENSE GNU General Public License 3
 */

declare(strict_types=1);

require_once(__DIR__ . "/../../globals.php");

use OpenEMR\Common\Acl\AclMain;
use OpenEMR\Common\Session\SessionWrapperFactory;
use OpenEMR\Common\Uuid\UuidRegistry;

header('Content-Type: application/json');
header('Cache-Control: no-store');

$session = SessionWrapperFactory::getInstance()->getActiveSession();

// Patient context: prefer session pid (the chart the user has open), fall back
// to explicit ?pid= for direct linking. Never trust user input for ACL scope.
$pid = $session->get('pid') ?? ($_GET['pid'] ?? null);
if (empty($pid) || !ctype_digit((string) $pid)) {
    http_response_code(400);
    echo json_encode(['error' => 'no_patient_context']);
    exit;
}

// Same gate as the patient summary screen itself.
if (!AclMain::aclCheckCore('patients', 'demo')) {
    http_response_code(403);
    echo json_encode(['error' => 'forbidden']);
    exit;
}

$userId = $session->get('authUserID');
if (empty($userId)) {
    http_response_code(401);
    echo json_encode(['error' => 'unauthenticated']);
    exit;
}

// FHIR endpoints address patients by UUID, not the integer pid. Use
// UuidRegistry::uuidToString — the same helper FHIR controllers use — so the
// produced string matches what /apis/default/fhir/Patient/{id} expects.
// Raw MySQL BIN_TO_UUID() with the swap-flag scrambles ramsey/uuid v4 bytes
// and produces a UUID that does not resolve in the FHIR layer.
$resolveUuid = static function (int $pid): ?string {
    $row = sqlQueryNoLog("SELECT uuid FROM patient_data WHERE pid = ? LIMIT 1", [$pid]);
    if (empty($row['uuid'])) {
        return null;
    }
    try {
        $str = UuidRegistry::uuidToString($row['uuid']);
        return ($str === '00000000-0000-0000-0000-000000000000') ? null : $str;
    } catch (\Throwable $e) {
        error_log('copilot_token: uuidToString failed: ' . $e->getMessage());
        return null;
    }
};

$patientUuid = $resolveUuid((int) $pid);

// If the patient predates the UUID rollout (or was created via a path that
// skipped the Service layer), the uuid column is NULL. Have UuidRegistry
// generate one — same code path the FHIR controllers use.
if ($patientUuid === null) {
    try {
        (new UuidRegistry(['table_name' => 'patient_data']))->createMissingUuids();
        $patientUuid = $resolveUuid((int) $pid);
    } catch (\Throwable $e) {
        error_log('copilot_token: UuidRegistry::createMissingUuids failed: ' . $e->getMessage());
    }
}

if ($patientUuid === null) {
    http_response_code(404);
    echo json_encode(['error' => 'patient_uuid_not_found']);
    exit;
}

$secret = getenv('AGENT_SHARED_SECRET') ?: '';
$agentUrl = rtrim((string) (getenv('AGENT_BASE_URL') ?: ''), '/');
if ($secret === '' || $agentUrl === '') {
    // Fail closed if the operator hasn't wired up the agent integration.
    http_response_code(503);
    echo json_encode(['error' => 'agent_not_configured']);
    exit;
}

$ttl = (int) (getenv('AGENT_TOKEN_TTL_SECONDS') ?: 900);
if ($ttl < 60 || $ttl > 3600) {
    $ttl = 900;
}

$claims = [
    'user' => (string) $userId,
    // 'pid' carries the FHIR UUID — the agent's tools pass this directly to
    // /apis/default/fhir/Patient/{id} and friends, which require UUID format.
    'pid'  => (string) $patientUuid,
    'exp'  => time() + $ttl,
];
$payload = json_encode($claims, JSON_UNESCAPED_SLASHES);
$payloadB64 = rtrim(strtr(base64_encode($payload), '+/', '-_'), '=');
$sig = hash_hmac('sha256', $payload, $secret, true);
$sigB64 = rtrim(strtr(base64_encode($sig), '+/', '-_'), '=');
$token = $payloadB64 . '.' . $sigB64;

echo json_encode([
    'token'     => $token,
    'exp'       => $claims['exp'],
    'agent_url' => $agentUrl,
    'pid'       => (string) $patientUuid,
]);
