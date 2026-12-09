#!/bin/bash
# Switch the job tracker between v1 (~/job_alerts) and v2 (~/job_v2). Nothing is deleted; schedules are
# commented out / restored, and v2's email alerts + Google Jobs searches follow the active version.
#
#   ~/switch_pipeline.sh v2       # v2 active (default), v1 paused
#   ~/switch_pipeline.sh v1       # roll back: v1 active, v2 paused
#   ~/switch_pipeline.sh status
set -euo pipefail
MODE="${1:-status}"
ENV2="$HOME/job_v2/.env"

setflag() {  # setflag KEY VALUE  (in v2's .env)
  if grep -q "^$1=" "$ENV2"; then sed -i "s/^$1=.*/$1=$2/" "$ENV2"; else echo "$1=$2" >> "$ENV2"; fi
}

case "$MODE" in
  v2)
    crontab -l | sed -E 's|^([^#].*job_alerts.*)$|#V1-OFF# \1|; s|^#V2-OFF# ||' | crontab -
    setflag V2_EMAIL_ALERTS 1; setflag V2_USE_SERPAPI 1
    echo "v2 ACTIVE (v1 paused)";;
  v1)
    # '~' as the sed delimiter so '|' can be regex alternation
    crontab -l | sed -E 's~^([^#].*tools/jobs_v2/(run|email_reader)[.]py.*)$~#V2-OFF# \1~; s~^#V1-OFF# ~~' | crontab -
    setflag V2_EMAIL_ALERTS 0; setflag V2_USE_SERPAPI 0
    echo "v1 ACTIVE (v2 job runs + email reader paused; v2 health check keeps running)";;
  status) ;;
  *) echo "usage: $0 v1|v2|status"; exit 1;;
esac
echo "--- schedule"; crontab -l | grep -E "job_alerts|job_v2" || true
echo "--- v2 flags"; grep -E "^V2_(EMAIL_ALERTS|USE_SERPAPI)=" "$ENV2" || true
