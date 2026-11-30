#!/usr/bin/env bash
# Build and publish the production frontend to /var/www/gstr2tally/ (base /gstr2tally/, API /gstr2tally/api/).
# Never deletes downloads/ (the Connector installer lives there). No bundle patching: the prefix comes from the Vite base.
# Usage: deploy/deploy-frontend.sh [--dry-run]     (run on the server, or on a build host with DEST mounted)
set -euo pipefail
DEST="${DEST:-/var/www/gstr2tally}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/frontend"
npm ci
npm run build:web                      # vite build --base /gstr2tally/
test -f dist/index.html
grep -rq "/gstr2tally/api/\|gstr2tally" dist/assets/*.js || { echo "Build does not contain the /gstr2tally prefix" >&2; exit 1; }
mkdir -p "$DEST/downloads"
RSYNC_OPTS=(-a --delete --exclude 'downloads/')   # protect downloads/ from --delete
[ "${1:-}" = "--dry-run" ] && RSYNC_OPTS+=(--dry-run -v)
rsync "${RSYNC_OPTS[@]}" dist/ "$DEST/"
echo "Published frontend to $DEST (downloads/ preserved)."
