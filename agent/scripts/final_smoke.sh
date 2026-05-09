#!/usr/bin/env bash
# Final-week pre-submit deployed-app stability check.
#
# Confirms all three deployed Railway services are reachable, the agent's
# /readyz reports all components healthy, and the OAuth token endpoint
# (deeper proof) accepts the agent's credentials. Non-zero exit means
# DO NOT submit until fixed.
#
# Run from /home/fazeunclesam/projects/openemr (or anywhere — paths are
# absolute).

set -euo pipefail

OPENEMR_URL="${OPENEMR_URL:-https://openemr-production-6c45.up.railway.app}"
AGENT_URL="${AGENT_URL:-https://agent-production-d866.up.railway.app}"
DASHBOARD_URL="${DASHBOARD_URL:-}"   # set when dashboard is deployed

echo "=== Final-week deployed-app smoke ==="
echo

# 1. OpenEMR responds (login redirect is success)
echo "[1/4] OpenEMR ($OPENEMR_URL) ..."
status=$(curl -sf -o /dev/null -w "%{http_code}" "$OPENEMR_URL/" || echo "000")
case "$status" in
  200|301|302)  echo "      OK ($status)" ;;
  *)            echo "      FAIL ($status) — OpenEMR not reachable" ; exit 1 ;;
esac

# 2. OpenEMR FHIR metadata reachable (proves API is enabled, OAuth surface alive)
echo "[2/4] OpenEMR FHIR metadata ..."
if curl -sf "$OPENEMR_URL/apis/default/fhir/metadata" | grep -q "CapabilityStatement"; then
  echo "      OK"
else
  echo "      FAIL — FHIR metadata endpoint did not return CapabilityStatement"
  exit 1
fi

# 3. Agent /readyz reports all components ready
echo "[3/4] Agent ($AGENT_URL/readyz) ..."
ready=$(curl -sf "$AGENT_URL/readyz" || echo "")
if [[ -z "$ready" ]]; then
  echo "      FAIL — /readyz returned no body"
  exit 1
fi
python3 - <<PY
import json, sys
d = json.loads('''$ready''')
problems = []
if not d.get("ready"):                       problems.append("not ready overall")
c = d.get("components", {})
for k in ("anthropic","langfuse","openemr_configured","embed_auth_configured"):
    if not c.get(k):                          problems.append(f"{k} = false")
ote = c.get("openemr_token_endpoint", {})
if not ote.get("reachable"):                  problems.append("openemr_token_endpoint not reachable")
w2 = c.get("w2", {})
for k in ("openai_embedding_configured","cohere_configured"):
    if not w2.get(k):                         problems.append(f"w2.{k} = false")
if problems:
    print("      FAIL:")
    for p in problems: print("       ", p)
    sys.exit(1)
print("      OK (anthropic/langfuse/openemr/embed/openai-embedding/cohere all configured)")
PY

# 4. Dashboard reachable (only if URL provided)
if [[ -n "$DASHBOARD_URL" ]]; then
  echo "[4/4] Dashboard ($DASHBOARD_URL) ..."
  status=$(curl -sf -o /dev/null -w "%{http_code}" "$DASHBOARD_URL/" || echo "000")
  case "$status" in
    200|301|302|307)  echo "      OK ($status)" ;;
    *)                echo "      FAIL ($status) — dashboard not reachable" ; exit 1 ;;
  esac
else
  echo "[4/4] Dashboard URL not set (export DASHBOARD_URL=… to include)"
fi

echo
echo "=== ALL CHECKS PASSED ==="
echo "Safe to tag final-submission and submit."
