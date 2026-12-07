#!/usr/bin/env bash
# Intended for a fresh GitHub-hosted Linux runner with an isolated, local Docker engine.
set -euo pipefail
umask 077
: "${RUNNER_TEMP:?Use an isolated CI runner temporary directory}"
if [[ "${GITHUB_ACTIONS:-}" != true ]] || [[ "$(docker context show)" != default ]] ||
   [[ -n "${DOCKER_CONTEXT:-}" || -n "${DOCKER_HOST:-}" ]]; then
  echo 'Expected a local default Docker Engine on a disposable GitHub runner.' >&2
  exit 1
fi
project="livestock-ci-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}"
if [[ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" ||
      -n "$(docker volume ls -q --filter "label=com.docker.compose.project=$project")" ]]; then
  echo 'CI Compose project already exists.' >&2
  exit 1
fi
fixture=$(mktemp -d "$RUNNER_TEMP/livestock-compose.XXXXXX")
export EVENT_KEYS_DIR="$fixture/keys" OUTBOX_SCOPES_DIR="$fixture/scopes"
export BOOTSTRAP_PASSWORD_FILE="$fixture/container-password"
export BOOTSTRAP_USERNAME=compose-witness BOOTSTRAP_TENANT_NAME=CI BOOTSTRAP_FARM_NAME=Demo
export WEB_PORT=18080 PUBLIC_ORIGIN=http://127.0.0.1:18080 ALLOW_INSECURE_LOCAL=true
stack=(docker compose --project-name "$project" -f deployment/compose.yaml --profile standalone)
cleanup() {
  result=$?
  "${stack[@]}" down --volumes --remove-orphans --timeout 5 || result=1
  sudo rm -rf -- "$fixture" || result=1
  exit "$result"
}
trap cleanup EXIT
mkdir "$EVENT_KEYS_DIR" "$OUTBOX_SCOPES_DIR"
for service in herd operations tracking; do
  openssl rand -hex 32 > "$EVENT_KEYS_DIR/$service.key"
done
openssl rand -hex 32 > "$fixture/client-password"
sudo install -m 0600 -o 1000 -g 1000 "$fixture/client-password" "$BOOTSTRAP_PASSWORD_FILE"
sudo chown 1000:1000 "$EVENT_KEYS_DIR"/*.key "$OUTBOX_SCOPES_DIR"
docker version --format '{{.Server.Version}}'
docker compose version
"${stack[@]}" config --quiet
"${stack[@]}" build
docker compose --project-name "$project" -f deployment/compose.yaml -f deployment/compose.bootstrap.yaml \
  --profile bootstrap run --no-deps --rm bootstrap >/dev/null
"${stack[@]}" up --no-build --detach --wait --wait-timeout 180
"${stack[@]}" ps
python3 tests/ci_http_smoke.py "$PUBLIC_ORIGIN" "$BOOTSTRAP_USERNAME" "$fixture/client-password"
