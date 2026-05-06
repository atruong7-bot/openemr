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
<style>
    /*
     * Docked floating panel — bottom-right of the chart viewport.
     * Per Final-submission grader feedback: keeps the chart in primary
     * focus instead of shoving the panel into the demographics flow.
     * The panel collapses to a chip when minimized so it never blocks
     * a click on the chart underneath.
     */
    #copilot_dock {
        position: fixed;
        right: 16px;
        bottom: 16px;
        width: 400px;
        max-width: calc(100vw - 32px);
        height: 580px;
        max-height: calc(100vh - 96px);
        z-index: 1040;
        background: #ffffff;
        border: 1px solid #d1d5da;
        border-radius: 10px;
        box-shadow: 0 6px 24px rgba(20, 26, 38, 0.18);
        display: flex;
        flex-direction: column;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Helvetica Neue", Arial, sans-serif;
        overflow: hidden;
    }
    #copilot_dock.copilot-minimized {
        height: 40px;
        width: 200px;
    }
    #copilot_dock.copilot-minimized #copilot_body { display: none; }
    #copilot_header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: 8px 12px;
        background: #1a4d7a;
        color: #ffffff;
        font-size: 13px;
        font-weight: 600;
        cursor: pointer;
        user-select: none;
        flex-shrink: 0;
    }
    #copilot_header .copilot-controls { display: flex; gap: 4px; }
    #copilot_header button {
        background: transparent;
        border: 0;
        color: #ffffff;
        font-size: 16px;
        line-height: 1;
        padding: 2px 8px;
        cursor: pointer;
        opacity: 0.8;
    }
    #copilot_header button:hover { opacity: 1; }
    #copilot_body {
        flex: 1;
        background: #ffffff;
        overflow: hidden;
        display: flex;
    }
    #copilot_frame {
        width: 100%;
        height: 100%;
        border: 0;
        background: #ffffff;
    }
    #copilot_disabled_msg {
        padding: 12px;
        font-size: 12px;
        color: #57606a;
    }
    @media (max-width: 600px) {
        #copilot_dock {
            width: calc(100vw - 24px);
            right: 12px;
            bottom: 12px;
        }
    }
</style>
<div id="copilot_dock"
     role="complementary"
     aria-label="<?php echo htmlspecialchars(xl('Clinical Co-Pilot'), ENT_QUOTES); ?>">
    <div id="copilot_header" onclick="
        var d = document.getElementById('copilot_dock');
        if (event.target.tagName !== 'BUTTON') { d.classList.toggle('copilot-minimized'); }
    ">
        <span><?php echo htmlspecialchars(xl('Clinical Co-Pilot'), ENT_QUOTES); ?></span>
        <span class="copilot-controls">
            <button type="button"
                    onclick="document.getElementById('copilot_dock').classList.toggle('copilot-minimized'); event.stopPropagation();"
                    aria-label="<?php echo htmlspecialchars(xl('Minimize Co-Pilot'), ENT_QUOTES); ?>"
                    title="<?php echo htmlspecialchars(xl('Minimize'), ENT_QUOTES); ?>">&#x2014;</button>
        </span>
    </div>
    <div id="copilot_body">
        <?php if (!$agentEnabled) { ?>
            <div id="copilot_disabled_msg">
                <?php echo htmlspecialchars(
                    xl('Co-Pilot is not configured for this server. Set AGENT_BASE_URL and AGENT_SHARED_SECRET.'),
                    ENT_QUOTES
                ); ?>
            </div>
        <?php } else { ?>
            <iframe id="copilot_frame"
                    title="<?php echo htmlspecialchars(xl('Clinical Co-Pilot'), ENT_QUOTES); ?>"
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
                        frame.outerHTML = '<div id="copilot_disabled_msg">' +
                            <?php echo json_encode(xl('Co-Pilot is unavailable right now.'), JSON_UNESCAPED_SLASHES); ?> +
                            '</div>';
                        if (window.console) { console.warn('copilot_token_error', err); }
                    });
            })();
            </script>
        <?php } ?>
    </div>
</div>
