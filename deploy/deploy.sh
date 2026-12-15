#!/bin/bash
# Usage: deploy/deploy.sh <env-file> <project> <git-ref>   e.g. .env.live yada-live v1.0
# Pull, build, up, health check. Rolls back to the previous ref if the backend is not healthy.
set -euo pipefail
cd "$(dirname "$0")/.."
ENVF=$1; PROJ=$2; REF=$3
DC="docker compose -f deploy/docker-compose.prod.yml --env-file $ENVF -p $PROJ"
PREV=$(git rev-parse HEAD)
git fetch --tags origin && git checkout -q "$REF"
if $DC up -d --build --wait --wait-timeout 240; then echo "deployed $REF"; else
  echo "FAILED, rolling back to $PREV"; git checkout -q "$PREV"; $DC up -d --build --wait --wait-timeout 240; exit 1
fi
