#!/usr/bin/env bash
# Intended for a fresh GitHub-hosted Linux runner with an isolated, local Docker engine.
set -euo pipefail
umask 077
: "${RUNNER_TEMP:?Use an isolated CI runner temporary directory}"
if [[ "${GITHUB_ACTIONS:-}" != true || -n "${DOCKER_CONTEXT:-}" || -n "${DOCKER_HOST:-}" ||
      -n "${DOCKER_TLS_VERIFY:-}" || -n "${DOCKER_CERT_PATH:-}" ]]; then
  echo 'Expected a local default Docker Engine on a disposable GitHub runner.' >&2
  exit 1
fi
docker=(docker --context default)
if [[ "$("${docker[@]}" context inspect default --format '{{(index .Endpoints "docker").Host}}')" != unix:///var/run/docker.sock ]]; then
  echo 'Expected the default local Unix socket on a disposable GitHub runner.' >&2
  exit 1
fi
test "$(git rev-parse HEAD)" = "${GITHUB_SHA:?}"
test -z "$(git status --porcelain --untracked-files=all)"
project="livestock-ci-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}"
existing_containers=$("${docker[@]}" ps -aq --filter "label=com.docker.compose.project=$project")
existing_volumes=$("${docker[@]}" volume ls -q --filter "label=com.docker.compose.project=$project")
if [[ -n "$existing_containers" || -n "$existing_volumes" ]]; then
  echo 'CI Compose project already exists.' >&2
  exit 1
fi
evidence="$RUNNER_TEMP/compose-evidence"
mkdir -p "$evidence"
git ls-files -z | sort -z | xargs -0 sha256sum > "$evidence/source-files.sha256"
fixture=$(mktemp -d "$RUNNER_TEMP/livestock-compose.XXXXXX")
export EVENT_KEYS_DIR="$fixture/keys" OUTBOX_SCOPES_DIR="$fixture/scopes"
export BOOTSTRAP_PASSWORD_FILE="$fixture/container-password"
export BOOTSTRAP_USERNAME=compose-witness BOOTSTRAP_TENANT_NAME=CI BOOTSTRAP_FARM_NAME=Demo
export WEB_PORT=18080 PUBLIC_ORIGIN=http://127.0.0.1:18080 ALLOW_INSECURE_LOCAL=true
overlay="$fixture/compose-ci.json"
stack=("${docker[@]}" compose --project-name "$project" -f deployment/compose.yaml -f "$overlay" --profile standalone)
engine_executed=0
cleanup() {
  result=$?
  trap - EXIT
  cleanup_result=0
  "${stack[@]}" down --volumes --remove-orphans --timeout 5 || cleanup_result=1
  remaining_containers=$("${docker[@]}" ps -aq --filter "label=com.docker.compose.project=$project") || cleanup_result=1
  remaining_volumes=$("${docker[@]}" volume ls -q --filter "label=com.docker.compose.project=$project") || cleanup_result=1
  if [[ -n "$remaining_containers" || -n "$remaining_volumes" ]]; then
    cleanup_result=1
  fi
  sudo rm -rf -- "$fixture" || cleanup_result=1
  if [[ "$cleanup_result" != 0 ]]; then result=1; fi
  python3 - "$evidence/cleanup.json" "$result" "$engine_executed" "$cleanup_result" <<'PY' || result=1
import json
from pathlib import Path
import sys
Path(sys.argv[1]).write_text(json.dumps({"exit_code": int(sys.argv[2]), "engine_executed": sys.argv[3] == "1",
                                       "fixture_and_project_cleanup_succeeded": sys.argv[4] == "0"}) + "\n")
PY
  exit "$result"
}
trap cleanup EXIT
python3 - "$overlay" "$GITHUB_SHA" <<'PY'
import json
from pathlib import Path
import sys
services = ("access", "livestock-core", "supply-service", "economics-service", "tracking-service", "web")
Path(sys.argv[1]).write_text(json.dumps({"services": {name: {"build": {"labels": {
    "org.opencontainers.image.revision": sys.argv[2]}}} for name in services}}))
PY
mkdir "$EVENT_KEYS_DIR" "$OUTBOX_SCOPES_DIR"
for service in herd operations tracking; do
  openssl rand -hex 32 > "$EVENT_KEYS_DIR/$service.key"
done
openssl rand -hex 32 > "$fixture/client-password"
sudo install -m 0600 -o 1000 -g 1000 "$fixture/client-password" "$BOOTSTRAP_PASSWORD_FILE"
sudo chown 1000:1000 "$EVENT_KEYS_DIR"/*.key "$OUTBOX_SCOPES_DIR"
"${docker[@]}" version > "$evidence/engine.txt"
engine_executed=1
"${docker[@]}" compose version >> "$evidence/engine.txt"
"${stack[@]}" config --quiet
"${stack[@]}" build
"${docker[@]}" compose --project-name "$project" -f deployment/compose.yaml -f "$overlay" -f deployment/compose.bootstrap.yaml \
  --profile bootstrap run --no-deps --rm bootstrap >/dev/null

record_stack() {
  python3 - "$project" "$overlay" "$GITHUB_SHA" "$evidence/$1.json" <<'PY'
import json
from pathlib import Path
import subprocess
import sys

project, overlay, revision, output = sys.argv[1:]
docker = ["docker", "--context", "default"]
stack = docker + ["compose", "--project-name", project, "-f", "deployment/compose.yaml", "-f", overlay,
                  "--profile", "standalone"]
expected = {"access", "livestock-core", "supply-service", "economics-service", "tracking-service", "web"}

def command(args):
    return subprocess.check_output(args, text=True, timeout=30)

ids = command(stack + ["ps", "--all", "--quiet"]).split()
if len(ids) != len(expected):
    raise SystemExit("The complete standalone container set is required")
containers = json.loads(command(docker + ["container", "inspect", *ids]))
records = {}
for container in containers:
    labels = container["Config"]["Labels"]
    service = labels.get("com.docker.compose.service")
    if (service not in expected or service in records or labels.get("com.docker.compose.project") != project
            or container["State"]["Status"] != "running" or container["State"].get("Health", {}).get("Status") != "healthy"):
        raise SystemExit("A standalone container is missing, foreign, or unhealthy")
    # Persist only selected identifiers; never Config.Env, secrets or bind sources.
    records[service] = {"container_id": container["Id"], "image_id": container["Image"],
        "configured_image": container["Config"]["Image"], "status": container["State"]["Status"],
        "health": container["State"]["Health"]["Status"], "volumes": sorted([
            {"name": mount["Name"], "destination": mount["Destination"], "writable": mount["RW"]}
            for mount in container["Mounts"] if mount["Type"] == "volume"], key=lambda row: row["name"])}
    if records[service]["volumes"] and service == "web" or service != "web" and (
            len(records[service]["volumes"]) != 1 or records[service]["volumes"][0]["destination"] != "/data"
            or not records[service]["volumes"][0]["writable"]):
        raise SystemExit("Owned state volumes do not match the standalone profile")
images = json.loads(command(docker + ["image", "inspect", *sorted({row["image_id"] for row in records.values()})]))
image_records = {}
for item in images:
    if (item["Config"].get("Labels") or {}).get("org.opencontainers.image.revision") != revision:
        raise SystemExit("A running image is not labeled with the checked-out revision")
    image_records[item["Id"]] = {"id": item["Id"], "repo_digests": item.get("RepoDigests") or [],
        "revision": revision, "os": item["Os"], "architecture": item["Architecture"]}
names = sorted({volume["name"] for row in records.values() for volume in row["volumes"]})
if len(names) != 5:
    raise SystemExit("Each data owner requires a separate named volume")
volumes = json.loads(command(docker + ["volume", "inspect", *names]))
volume_records = {}
for item in volumes:
    if (item.get("Labels") or {}).get("com.docker.compose.project") != project:
        raise SystemExit("A named volume belongs to another project")
    volume_records[item["Name"]] = {"driver": item["Driver"], "created_at": item["CreatedAt"]}
with Path(output).open("x") as stream:
    json.dump({"source_commit": revision, "project": project, "containers": records,
               "images": image_records, "volumes": volume_records}, stream, sort_keys=True, indent=2)
    stream.write("\n")
PY
}

"${stack[@]}" up --no-build --detach --wait --wait-timeout 180
record_stack initial
python3 tests/ci_http_smoke.py "$PUBLIC_ORIGIN" "$BOOTSTRAP_USERNAME" "$fixture/client-password" \
  --phase create --witness "$evidence/http-witness.json" > "$evidence/http-initial.json"
# Remove containers, retain the named state volumes, and recreate from the same images.
"${stack[@]}" down --remove-orphans --timeout 5
"${stack[@]}" up --no-build --detach --wait --wait-timeout 180
record_stack recreated
python3 tests/ci_http_smoke.py "$PUBLIC_ORIGIN" "$BOOTSTRAP_USERNAME" "$fixture/client-password" \
  --phase verify --witness "$evidence/http-witness.json" > "$evidence/http-recreated.json"
python3 - "$evidence" <<'PY'
import json
from pathlib import Path
import sys
root = Path(sys.argv[1])
read = lambda name: json.loads((root / (name + ".json")).read_text())
before, after = read("initial"), read("recreated")
if (before["source_commit"] != after["source_commit"] or before["images"] != after["images"]
        or before["volumes"] != after["volumes"] or set(before["containers"]) != set(after["containers"])):
    raise SystemExit("Source, images, or volume identities changed during recreation")
for service, original in before["containers"].items():
    current = after["containers"][service]
    if (original["container_id"] == current["container_id"] or original["image_id"] != current["image_id"]
            or original["volumes"] != current["volumes"]):
        raise SystemExit("Container recreation did not preserve the original image and state volume")
first, second = read("http-initial"), read("http-recreated")
if (first["phase"] != "create" or second["phase"] != "verify"
        or any(first[name] != second[name] for name in ("animal_id", "farm_id", "operation_id"))):
    raise SystemExit("HTTP witnesses do not identify the same committed operation")
(root / "comparison.json").write_text(json.dumps({"source_commit": before["source_commit"],
    "recreated_containers": len(after["containers"]), "preserved_named_volumes": len(after["volumes"]),
    "same_images": True, "original_http_receipt_verified": True}) + "\n")
PY
test -z "$(git status --porcelain --untracked-files=all)"
sha256sum --check --quiet "$evidence/source-files.sha256"
