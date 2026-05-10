<?php

/**
 * Cross-link from OpenEMR's patient summary to the standalone Modern
 * Dashboard (Next.js + React + TS port — see PATIENT_DASHBOARD_MIGRATION.md).
 *
 * Renders a small floating "Open in Modern Dashboard" button next to the
 * Co-Pilot dock, deep-linked to the same patient via FHIR UUID. Closes the
 * "feel connected to the authenticated OpenEMR patient context" concern
 * Derek raised in the W2 Final-week Slack thread (2026-05-09):
 *
 *   "No, it is not wrong to have a separate URL, but for Final it needs
 *    to feel connected to the authenticated OpenEMR patient context, not
 *    like a disconnected standalone dashboard."
 *
 * The button only appears when DASHBOARD_BASE_URL is set on the OpenEMR
 * service, so a deploy without the dashboard env var simply omits the link
 * (graceful degradation — same pattern as copilot_panel.php uses for
 * AGENT_BASE_URL).
 *
 * Expects $pid to be defined; called from demographics.php.
 *
 * @package   OpenEMR
 * @link      https://www.open-emr.org
 * @author    Andrew Truong <andytruong221@gmail.com>
 * @copyright Copyright (c) 2026 Andrew Truong <andytruong221@gmail.com>
 * @license   https://github.com/openemr/openemr/blob/master/LICENSE GNU General Public License 3
 */

declare(strict_types=1);

use OpenEMR\Common\Acl\AclMain;
use OpenEMR\Common\Uuid\UuidRegistry;

if (empty($pid) || !ctype_digit((string) $pid)) {
    return;
}
if (!AclMain::aclCheckCore('patients', 'demo')) {
    return;
}

$dashboardBaseUrl = rtrim((string) (getenv('DASHBOARD_BASE_URL') ?: ''), '/');
if ($dashboardBaseUrl === '') {
    return;
}

// Resolve the integer pid → FHIR UUID using the same helper copilot_token.php
// uses, so the URL we build matches what the dashboard's FHIR client expects
// (the dashboard hits /apis/default/fhir/Patient/{uuid}).
$resolveUuid = static function (int $pid): ?string {
    $row = sqlQueryNoLog("SELECT uuid FROM patient_data WHERE pid = ? LIMIT 1", [$pid]);
    if (empty($row['uuid'])) {
        return null;
    }
    try {
        $str = UuidRegistry::uuidToString($row['uuid']);
        return ($str === '00000000-0000-0000-0000-000000000000') ? null : $str;
    } catch (\Throwable $e) {
        error_log('dashboard_link: uuidToString failed: ' . $e->getMessage());
        return null;
    }
};

$patientUuid = $resolveUuid((int) $pid);
if ($patientUuid === null) {
    // Patient predates UUID rollout — generate one. Same recovery path
    // copilot_token.php uses.
    try {
        (new UuidRegistry(['table_name' => 'patient_data']))->createMissingUuids();
        $patientUuid = $resolveUuid((int) $pid);
    } catch (\Throwable $e) {
        error_log('dashboard_link: createMissingUuids failed: ' . $e->getMessage());
    }
}

if ($patientUuid === null) {
    // Still no UUID — can't deep-link, so omit the button rather than
    // shipping a broken link.
    return;
}

$dashboardUrl = $dashboardBaseUrl . '/patients/' . urlencode($patientUuid);
?>
<style>
    /*
     * Small floating chip that lives just above the Co-Pilot dock so the
     * two surfaces feel like a single integrated workflow even though the
     * Modern Dashboard is a separate Next.js app on its own host.
     * Per Derek (2026-05-09): "needs to feel connected to the authenticated
     * OpenEMR patient context, not like a disconnected standalone dashboard."
     */
    #dashboard_link {
        position: fixed;
        right: 16px;
        bottom: 608px;        /* sits above the 580px Co-Pilot dock + 12px gap */
        z-index: 1041;        /* one above the Co-Pilot dock */
        background: #1a4d7a;
        color: #ffffff;
        text-decoration: none;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Helvetica Neue", Arial, sans-serif;
        font-size: 12px;
        font-weight: 600;
        padding: 8px 14px;
        border-radius: 999px;
        box-shadow: 0 4px 12px rgba(20, 26, 38, 0.18);
        display: inline-flex;
        align-items: center;
        gap: 6px;
        max-width: calc(100vw - 32px);
        transition: background 0.15s ease;
    }
    #dashboard_link:hover {
        background: #2a6ba8;
        color: #ffffff;
        text-decoration: none;
    }
    #dashboard_link::before {
        content: "↗";
        font-size: 14px;
        line-height: 1;
        font-weight: 400;
    }
    @media (max-width: 480px) {
        /* On phone portrait the Co-Pilot dock spans full width above the
         * keyboard area; pin the link to the top of that region instead. */
        #dashboard_link {
            bottom: auto;
            top: 8px;
            right: 8px;
        }
    }
</style>
<a id="dashboard_link"
   href="<?php echo htmlspecialchars($dashboardUrl, ENT_QUOTES); ?>"
   target="_blank"
   rel="noopener"
   title="<?php echo htmlspecialchars(xl('Open this patient in the Modern Dashboard (Next.js port)'), ENT_QUOTES); ?>"
   aria-label="<?php echo htmlspecialchars(xl('Open in Modern Dashboard'), ENT_QUOTES); ?>">
    <?php echo htmlspecialchars(xl('Open in Modern Dashboard'), ENT_QUOTES); ?>
</a>
