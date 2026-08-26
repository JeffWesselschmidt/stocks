#!/usr/bin/env bash
# Daily stock scan — run after market close.
# Cron: 0 20 * * 1-5 /path/to/repo/scripts/daily-scan.sh
#
# Resolves the repo root from this script's own location, so it works from any
# checkout and from cron (which has no useful working directory).

set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source .venv/bin/activate
mkdir -p logs
python -m backend.app.cli daily-scan >> logs/daily-scan.log 2>&1
