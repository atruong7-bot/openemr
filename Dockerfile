# OpenEMR with the Clinical Co-Pilot embed overlay.
#
# Base is the upstream OpenEMR image (flex tag is what production has been
# pulling). This file overlays exactly three additive changes on top:
#   * interface/patient_file/summary/copilot_panel.php   (new)
#   * interface/patient_file/summary/copilot_token.php   (new)
#   * interface/patient_file/summary/demographics.php    (modified to include
#     copilot_panel.php inside the patient summary card stack)
#
# Nothing in the base image is removed; every other PHP file is unchanged.
FROM openemr/openemr:flex

# OpenEMR app root inside the official image (alpine-based flex layout).
ARG OPENEMR_HTDOCS=/var/www/localhost/htdocs/openemr

# Copy the three customized files. Trailing slash on the destination tells
# COPY this is a directory; sources keep their basenames.
COPY interface/patient_file/summary/copilot_panel.php \
     interface/patient_file/summary/copilot_token.php \
     interface/patient_file/summary/demographics.php \
     ${OPENEMR_HTDOCS}/interface/patient_file/summary/

EXPOSE ${PORT:-80}
