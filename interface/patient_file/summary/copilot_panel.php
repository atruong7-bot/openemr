<?php

/**
 * Clinical Co-Pilot embedded panel.
 *
 * Included from the patient summary screen. Renders a collapsible Bootstrap
 * card containing an iframe to the agent service. The iframe receives a
 * short-lived HMAC token (minted by copilot_token.php) in its URL hash, so
 * the agent can verify the OpenEMR user/patient context server-side.
 *
 * This file expects $pid to be defined and globals.php to have been required
 * by the parent page. It must not error out if the agent is not yet
 * configured — the rest of the patient summary must still render.
 *
 * @package   OpenEMR
 * @link      https://www.open-emr.org
 * @author    Andrew Truong <andytruong221@gmail.com>
 * @copyright Copyright (c) 2026 Andrew Truong <andytruong221@gmail.com>
 * @license   https://github.com/openemr/openemr/blob/master/LICENSE GNU General Public License 3
 */

declare(strict_types=1);

use OpenEMR\Common\Acl\AclMain;

if (empty($pid) || !ctype_digit((string) $pid)) {
    return;
}
if (!AclMain::aclCheckCore('patients', 'demo')) {
    return;
}

$agentBaseUrl = rtrim((string) (getenv('AGENT_BASE_URL') ?: ''), '/');
$agentEnabled = $agentBaseUrl !== '' && (getenv('AGENT_SHARED_SECRET') !== false) && getenv('AGENT_SHARED_SECRET') !== '';

$tokenUrl = (string) ($GLOBALS['webroot'] ?? '') . '/interface/patient_file/summary/copilot_token.php';
?>
<div class="row">
    <div class="col-12 p-1">
        <div class="card flex-fill mx-1" id="copilot_card">
            <div class="card-header py-2 d-flex align-items-center justify-content-between">
                <span class="font-weight-bold">
                    <?php echo htmlspecialchars(xl('Clinical Co-Pilot'), ENT_QUOTES); ?>
                </span>
                <button type="button"
                        class="btn btn-sm btn-link p-0"
                        onclick="document.getElementById('copilot_body').classList.toggle('d-none');"
                        aria-label="<?php echo htmlspecialchars(xl('Toggle Co-Pilot panel'), ENT_QUOTES); ?>">
                    <?php echo htmlspecialchars(xl('Toggle'), ENT_QUOTES); ?>
                </button>
            </div>
            <div class="card-body p-2" id="copilot_body">
                <?php if (!$agentEnabled) { ?>
                    <div class="text-muted small">
                        <?php echo htmlspecialchars(
                            xl('Co-Pilot is not configured for this server. Set AGENT_BASE_URL and AGENT_SHARED_SECRET.'),
                            ENT_QUOTES
                        ); ?>
                    </div>
                <?php } else { ?>
                    <iframe id="copilot_frame"
                            title="<?php echo htmlspecialchars(xl('Clinical Co-Pilot'), ENT_QUOTES); ?>"
                            style="width:100%; height:520px; border:0; background:#fff;"
                            sandbox="allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox"
                            src="about:blank"></iframe>
                    <script nonce="<?php echo htmlspecialchars((string) ($GLOBALS['webserver_csp_nonce'] ?? ''), ENT_QUOTES); ?>">
                    (function () {
                        var tokenUrl = <?php echo json_encode($tokenUrl, JSON_UNESCAPED_SLASHES); ?>;
                        var frame = document.getElementById('copilot_frame');
                        if (!frame) { return; }
                        fetch(tokenUrl, { credentials: 'same-origin' })
                            .then(function (r) {
                                if (!r.ok) { throw new Error('token_http_' + r.status); }
                                return r.json();
                            })
                            .then(function (data) {
                                if (!data || !data.token || !data.agent_url) {
                                    throw new Error('token_payload_invalid');
                                }
                                // Token rides in the URL fragment so it never reaches
                                // server logs and is not sent in cross-origin Referer.
                                frame.src = data.agent_url + '/?embed=1#token=' + encodeURIComponent(data.token);
                            })
                            .catch(function (err) {
                                frame.outerHTML = '<div class="text-muted small">' +
                                    <?php echo json_encode(xl('Co-Pilot is unavailable right now.'), JSON_UNESCAPED_SLASHES); ?> +
                                    '</div>';
                                if (window.console) { console.warn('copilot_token_error', err); }
                            });
                    })();
                    </script>
                <?php } ?>
            </div>
        </div>
    </div>
</div>
