#!/usr/bin/env bash
# Build both images, start them with compose.yml.example, and check that the app answers through
# the frontend, on an empty database and again after a restart. Uses its own project and data.
set -euo pipefail
cd "$(dirname "$0")/.."

base=http://localhost:3001
work=$(mktemp -d)
cp compose.yml.example "$work/compose.yml"
compose() { docker compose --project-name feedfactory-smoke --file "$work/compose.yml" "$@"; }

cleanup() {
  status=$?
  if [ $status -ne 0 ]; then compose logs --tail 80 || true; fi
  compose down --volumes >/dev/null 2>&1 || true
  # The backend writes its data as root.
  docker run --rm --volume "$work:/work" --entrypoint rm ghcr.io/jmepperson/feedfactory:main -rf /work/data || true
  rm -rf "$work"
  exit $status
}
trap cleanup EXIT

check() {  # path, expected text
  for _ in $(seq 60); do
    if curl --silent --fail --cookie "$work/cookies" --max-time 5 "$base$1" | grep --quiet "$2"; then echo "ok $1"; return; fi
    sleep 2
  done
  echo "FAILED $1: did not find '$2'"
  return 1
}

docker build --tag ghcr.io/jmepperson/feedfactory:main .
docker build --tag ghcr.io/jmepperson/feedfactory-frontend:main frontend

export OPENAI_API_KEY=unused OPENAI_BASE_URL=http://localhost/v1
compose up --detach --pull missing
check /api/auth/status '"setup_required":true'

anonymous=$(curl --silent --output /dev/null --write-out '%{http_code}' "$base/api/categories")
if [ "$anonymous" != 401 ]; then echo "FAILED: /api/categories answered $anonymous without a login"; exit 1; fi
echo "ok login required"

code=$(compose logs feedfactory | sed -n 's/.*setup code: //p' | tail -1)
curl --silent --fail --cookie-jar "$work/cookies" "$base/api/auth/status" >/dev/null
csrf=$(awk '$6 == "csrf_token" { print $7 }' "$work/cookies")
curl --silent --show-error --fail --cookie "$work/cookies" --cookie-jar "$work/cookies" \
  --header "X-CSRF-Token: $csrf" --header "Content-Type: application/json" \
  --data "{\"code\": \"$code\", \"username\": \"smoke\", \"password\": \"smoke-test-only\"}" "$base/api/auth/setup" >/dev/null
echo "ok account created"

check /api/categories "AI Digest"
check / "Feed Factory"
check /settings "Feed Factory"

compose restart feedfactory
check /api/categories "AI Digest"
