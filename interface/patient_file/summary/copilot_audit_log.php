<?php

/**
 * Receive a per-turn audit row from the Clinical Co-Pilot agent.
 *
 * Trust model:
 *   The agent POSTs to this endpoint with the same HMAC-signed embed token
 *   it received from copilot_token.php. We re-verify that token here so a
 *   forged audit POST from outside the trust boundary is rejected.
 *
 *   The token's claims (user_id, patient_uuid, exp) are authoritative for
 *   the row's user_id and patient_uuid columns — the request body cannot
 *   override them. The body provides everything else (prompt/reply hashes,
 *   tool stats, verification result, trace URL, token usage).
 *
 * Request:
 *   POST /interface/patient_file/summary/copilot_audit_log.php
 *   Header  X-Copilot-Token: <same token minted by copilot_token.php>
 *   Body    application/json with the fields below.
 *
 * Body shape (best-effort — missing keys default to NULL):
 *   {
 *     "session_id":            "<uuidv4>",                  // required
 *     "prompt_hash":           "<sha256 hex>",              // required
 *     "reply_hash":            "<sha256 hex>",              // required
 *     "prompt_length":         123,                         // required
 *     "reply_length":          456,                         // required
 *     "tool_call_count":       5,
 *     "tool_call_names":       "get_patient_summary,...",
 *     "verification_passed":   true,
 *     "verification_rewritten": false,
 *     "trace_url":             "https://us.cloud.langfuse.com/...",
 *     "model":                 "claude-sonnet-4-5",
 *     "input_tokens":          1234,
 *     "output_tokens":         567,
 *     "cache_read_tokens":     0,
 *     "cache_creation_tokens": 0,
 *     "total_duration_ms":     2400
 *   }
 *
 * Response: 204 No Content on success, JSON error otherwise. We never echo
 * the row back — there is no read endpoint here. Reads live in OpenEMR's
 * admin UI / SQL.
 *
 * @package   OpenEMR
 * @link      https://www.open-emr.org
 * @author    Andrew Truong <andytruong221@gmail.com>
 * @copyright Copyright (c) 2026 Andrew Truong <andytruong221@gmail.com>
 * @license   https://github.com/openemr/openemr/blob/master/LICENSE GNU General Public License 3
 */

declare(strict_types=1);

// Bypass globals.php's session-authentication check. Server-to-server
// endpoint; HMAC token below is the actual security boundary.
$ignoreAuth = true;

require_once(__DIR__ . "/../../globals.php");

header('Content-Type: application/json');
header('Cache-Control: no-store');

if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
    http_response_code(405);
    echo json_encode(['error' => 'method_not_allowed']);
    exit;
}

$secret = getenv('AGENT_SHARED_SECRET') ?: '';
if ($secret === '') {
    // Fail closed: same posture as copilot_token.php.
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

// Authoritative identity: user_id and patient_uuid come from the verified
// claims, NEVER from the request body. The body only carries fields the
// claims don't have (hashes, tool stats, etc.).
$userId      = $claims['user'];
$patientUuid = $claims['pid'];

$rawBody = file_get_contents('php://input') ?: '';
$body    = json_decode($rawBody, true);
if (!is_array($body)) {
    http_response_code(400);
    echo json_encode(['error' => 'invalid_body']);
    exit;
}

$require = static function (array $body, string $key): ?string {
    $v = $body[$key] ?? null;
    return is_string($v) && $v !== '' ? $v : null;
};
$intOrNull = static function (array $body, string $key): ?int {
    return isset($body[$key]) && is_int($body[$key]) ? $body[$key] : null;
};
$boolOrNull = static function (array $body, string $key): ?int {
    if (!array_key_exists($key, $body)) {
        return null;
    }
    return $body[$key] ? 1 : 0;
};

$sessionId = $require($body, 'session_id');
$promptHash = $require($body, 'prompt_hash');
$replyHash = $require($body, 'reply_hash');
if ($sessionId === null || $promptHash === null || $replyHash === null) {
    http_response_code(400);
    echo json_encode(['error' => 'missing_required_fields']);
    exit;
}
$promptLen = $intOrNull($body, 'prompt_length');
$replyLen  = $intOrNull($body, 'reply_length');
if ($promptLen === null || $replyLen === null) {
    http_response_code(400);
    echo json_encode(['error' => 'missing_required_fields']);
    exit;
}

$toolNames = $body['tool_call_names'] ?? null;
if (is_array($toolNames)) {
    $toolNames = implode(',', array_map('strval', $toolNames));
}
if (!is_string($toolNames)) {
    $toolNames = null;
}

try {
    sqlStatement(
        'INSERT INTO `copilot_audit_log` (
            `user_id`, `patient_uuid`, `session_id`,
            `prompt_hash`, `reply_hash`, `prompt_length`, `reply_length`,
            `tool_call_count`, `tool_call_names`,
            `verification_passed`, `verification_rewritten`,
            `trace_url`, `model`,
            `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_creation_tokens`,
            `total_duration_ms`
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        [
            (int) $userId, $patientUuid, $sessionId,
            $promptHash, $replyHash, $promptLen, $replyLen,
            $intOrNull($body, 'tool_call_count') ?? 0,
            $toolNames !== null ? substr($toolNames, 0, 255) : null,
            $boolOrNull($body, 'verification_passed'),
            $boolOrNull($body, 'verification_rewritten'),
            isset($body['trace_url']) && is_string($body['trace_url']) ? substr($body['trace_url'], 0, 512) : null,
            isset($body['model']) && is_string($body['model']) ? substr($body['model'], 0, 64) : null,
            $intOrNull($body, 'input_tokens'),
            $intOrNull($body, 'output_tokens'),
            $intOrNull($body, 'cache_read_tokens'),
            $intOrNull($body, 'cache_creation_tokens'),
            $intOrNull($body, 'total_duration_ms'),
        ]
    );
} catch (\Throwable $e) {
    error_log('copilot_audit_log: insert failed: ' . $e->getMessage());
    http_response_code(500);
    echo json_encode(['error' => 'db_insert_failed']);
    exit;
}

http_response_code(204);
