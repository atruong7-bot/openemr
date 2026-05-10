# OpenEMR with the Clinical Co-Pilot embed overlay.
#
# Base is the upstream OpenEMR image (flex tag is what production has been
# pulling). This file overlays a small set of additive changes on top:
#   * interface/patient_file/summary/copilot_panel.php       (W1 — iframe panel)
#   * interface/patient_file/summary/copilot_token.php       (W1 — HMAC token mint)
#   * interface/patient_file/summary/copilot_audit_log.php   (W1 — per-turn audit)
#   * interface/patient_file/summary/copilot_persist.php     (W2 — multi-action persistence receiver)
#   * interface/patient_file/summary/dashboard_link.php      (Final — cross-link chip to standalone dashboard)
#   * interface/patient_file/summary/demographics.php        (modified — include the panel + dashboard link)
#   * sql/copilot_audit_log.sql                              (one-time migration; not auto-applied)
#
# Nothing in the base image is removed; every other PHP file is unchanged.
# The SQL migration must be applied to the OpenEMR database manually (see
# DEPLOY.md → Audit log table). Copying it into the image makes it
# discoverable but does not run it.
FROM openemr/openemr:flex

# OpenEMR app root inside the official image (alpine-based flex layout).
ARG OPENEMR_HTDOCS=/var/www/localhost/htdocs/openemr

# Copy the customized PHP files. Trailing slash on the destination tells
# COPY this is a directory; sources keep their basenames.
COPY interface/patient_file/summary/copilot_panel.php \
     interface/patient_file/summary/copilot_token.php \
     interface/patient_file/summary/copilot_audit_log.php \
     interface/patient_file/summary/copilot_persist.php \
     interface/patient_file/summary/dashboard_link.php \
     interface/patient_file/summary/demographics.php \
     ${OPENEMR_HTDOCS}/interface/patient_file/summary/

# Ship the audit-log schema migration so an operator can apply it from
# inside the container when convenient (mysql client is already in the
# base image's path):
#   mysql -h "$MYSQL_HOST" -u "$MYSQL_USER" -p"$MYSQL_PASS" "$MYSQL_DATABASE" \
#       < /opt/copilot/copilot_audit_log.sql
COPY sql/copilot_audit_log.sql /opt/copilot/copilot_audit_log.sql
COPY sql/copilot_dedup_lists.sql /opt/copilot/copilot_dedup_lists.sql
COPY sql/copilot_dedup_labs.sql /opt/copilot/copilot_dedup_labs.sql
COPY sql/copilot_recover_kowalski.sql /opt/copilot/copilot_recover_kowalski.sql

EXPOSE ${PORT:-80}
