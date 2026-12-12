#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Atlas - update a running copy on this server. Run it in the folder that holds
# docker-compose.yml (the deploy workflow does that for you):
#
#   ATLAS_IMAGE_TAG=1.2.3 bash deploy_remote.sh      # a version
#   bash deploy_remote.sh                            # latest
#
# It pulls the image, restarts Atlas, waits until the health check passes and,
# if it does not, puts the previous image back. Your .env and your data are
# never replaced. A copy of the database is saved before each update.
set -euo pipefail

IMAGE="${ATLAS_IMAGE:-ghcr.io/ethanashi/atlas-oss}"
TAG="${ATLAS_IMAGE_TAG:-latest}"
CONTAINER="atlas-oss"
WAIT_SEC="${ATLAS_DEPLOY_WAIT_SEC:-150}"
export ATLAS_IMAGE="$IMAGE"

say() { echo "[atlas-deploy] $*"; }

command -v docker >/dev/null 2>&1 || { say "Docker is not installed on this server. See docs/DEPLOY.md."; exit 1; }
docker compose version >/dev/null 2>&1 || { say "The Docker Compose plugin is missing (need 2.24 or newer)."; exit 1; }
[ -f docker-compose.yml ] || { say "docker-compose.yml is not in $(pwd)."; exit 1; }

port="8780"
if [ -f .env ]; then
  from_env="$(grep -E '^VINTED_PORT=[0-9]+' .env | tail -1 | cut -d= -f2 || true)"
  [ -n "$from_env" ] && port="$from_env"
fi

healthy() {
  # Prefer the image's own health check; fall back to asking the app directly.
  local state
  state="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CONTAINER" 2>/dev/null || echo missing)"
  case "$state" in
    healthy) return 0 ;;
    none) curl -fsS --max-time 4 "http://127.0.0.1:${port}/api/health" 2>/dev/null | grep -q '"ok": *true' ;;
    *) return 1 ;;
  esac
}

wait_healthy() {
  local waited=0
  while [ "$waited" -lt "$WAIT_SEC" ]; do
    if healthy; then return 0; fi
    if [ "$(docker inspect -f '{{.State.Status}}' "$CONTAINER" 2>/dev/null || echo missing)" = "exited" ]; then
      return 1
    fi
    sleep 3
    waited=$((waited + 3))
  done
  return 1
}

previous="$(docker inspect -f '{{.Image}}' "$CONTAINER" 2>/dev/null || true)"
if [ -n "$previous" ]; then
  docker tag "$previous" "${IMAGE}:rollback"
  say "Current version kept as ${IMAGE}:rollback"
  # Copy the database with SQLite's own backup, which is safe while Atlas runs.
  if docker exec "$CONTAINER" python -c "
import glob, os, sqlite3, time
src = os.environ.get('VINTED_DB_PATH', '/data/atlas_oss.db')
os.makedirs('/data/backups', exist_ok=True)
dst = '/data/backups/before-update-' + time.strftime('%Y%m%d-%H%M%S') + '.db'
a = sqlite3.connect(src); b = sqlite3.connect(dst); a.backup(b); b.close(); a.close()
for old in sorted(glob.glob('/data/backups/before-update-*.db'))[:-5]:
    os.remove(old)
print(dst)
" 2>/dev/null; then
    say "Database copied (kept in the data volume under backups/, newest five)"
  else
    say "Could not copy the database first; continuing"
  fi
else
  say "No running copy found: this is a first install"
fi

say "Pulling ${IMAGE}:${TAG}"
ATLAS_IMAGE_TAG="$TAG" docker compose pull "$CONTAINER"
ATLAS_IMAGE_TAG="$TAG" docker compose up -d --no-build --remove-orphans "$CONTAINER"

if wait_healthy; then
  printf '%s\n' "$TAG" > .atlas-release
  say "Atlas ${TAG} is running and healthy on 127.0.0.1:${port}"
  docker image prune -f >/dev/null 2>&1 || true
  exit 0
fi

say "The new version did not become healthy within ${WAIT_SEC}s. Last log lines:"
docker logs --tail 40 "$CONTAINER" 2>&1 || true
if [ -n "$previous" ]; then
  say "Putting the previous version back"
  ATLAS_IMAGE_TAG="rollback" docker compose up -d --no-build "$CONTAINER"
  if wait_healthy; then
    say "The previous version is running again. The database copy made before the update is in the data volume under backups/."
  else
    say "The previous version did not become healthy either. Check: docker logs $CONTAINER"
  fi
fi
exit 1
