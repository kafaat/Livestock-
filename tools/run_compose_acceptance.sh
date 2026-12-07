#!/usr/bin/env bash
# Shared acceptance against an explicitly selected local Docker Engine.
# Neither mode installs Docker, changes its context, or supplies GitHub identity.
set -euo pipefail
umask 077

refuse() { echo "$*" >&2; exit 1; }
usage() {
  echo 'Usage: tools/run_compose_acceptance.sh --mode local --evidence-dir ABSENT_ABSOLUTE_DIRECTORY [--socket ABSOLUTE_UNIX_SOCKET] [--port PORT]'
  echo '       tools/run_compose_acceptance.sh --mode github  (normally called by tests/ci_compose_smoke.sh)'
}
mode='' evidence='' socket_path=/var/run/docker.sock web_port=18080
local_options=0
while (($#)); do
  case "$1" in
    --mode) (($# >= 2)) || refuse 'Missing mode'; mode=$2; shift 2 ;;
    --evidence-dir) (($# >= 2)) || refuse 'Missing evidence directory'; evidence=$2; local_options=1; shift 2 ;;
    --socket) (($# >= 2)) || refuse 'Missing socket path'; socket_path=$2; local_options=1; shift 2 ;;
    --port) (($# >= 2)) || refuse 'Missing port'; web_port=$2; local_options=1; shift 2 ;;
    --help|-h) usage; exit 0 ;;
    *) refuse 'Unknown acceptance option; use --help.' ;;
  esac
done
[[ "$mode" == local || "$mode" == github ]] || refuse 'Select --mode local or --mode github explicitly.'
if [[ "$mode" == github && ( "${GITHUB_ACTIONS:-}" != true || "$local_options" != 0 ) ]]; then
  refuse 'Expected a local default Docker Engine on a disposable GitHub runner.'
fi
if [[ "$mode" == local && "${GITHUB_ACTIONS:-}" == true ]]; then
  refuse 'Local acceptance must not inherit GitHub Actions identity; use the explicit GitHub gate there.'
fi
for selector in DOCKER_CONTEXT DOCKER_HOST DOCKER_TLS_VERIFY DOCKER_CERT_PATH BUILDX_BUILDER BUILDKIT_HOST COMPOSE_FILE COMPOSE_PROFILES; do
  [[ -z "${!selector:-}" ]] || refuse "Unset inherited $selector; select the local acceptance endpoint explicitly."
done
source_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
cd -- "$source_root"
source_commit=$(git rev-parse HEAD)
source_tree=$(git rev-parse 'HEAD^{tree}')
test -z "$(git status --porcelain --untracked-files=all)" || refuse 'Acceptance requires a clean committed source tree.'
if [[ "$mode" == github ]]; then
  : "${RUNNER_TEMP:?Use an isolated CI runner temporary directory}"
  test "$source_commit" = "${GITHUB_SHA:?}"
  [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[0-9]+$ ]] || refuse 'Invalid GitHub run identity.'
  project="livestock-ci-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
  evidence="$RUNNER_TEMP/compose-evidence"
  docker=(docker --context default)
  if [[ "$("${docker[@]}" context inspect default --format '{{(index .Endpoints "docker").Host}}')" != unix:///var/run/docker.sock ]]; then
    refuse 'Expected the default local Unix socket on a disposable GitHub runner.'
  fi
else
  [[ "$socket_path" == /* && -S "$socket_path" && ! -L "$socket_path" ]] || refuse 'Local acceptance requires an existing absolute Unix Docker socket.'
  [[ "$web_port" =~ ^[0-9]{1,5}$ ]] || refuse 'Invalid local HTTP port.'
  ((10#$web_port >= 1024 && 10#$web_port <= 65535)) || refuse 'Local HTTP port must be between 1024 and 65535.'
  [[ "$evidence" == /* && ! -e "$evidence" && ! -L "$evidence" ]] || refuse 'Use a new absolute evidence directory outside source.'
  project="livestock-local-$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
  docker=(docker --host "unix://$socket_path")
fi
python3 - "$source_root" "$evidence" <<'PY'
from pathlib import Path
import sys
source, evidence = (Path(value) for value in sys.argv[1:])
if (not evidence.is_absolute() or evidence.resolve().is_relative_to(source.resolve())
        or evidence.is_symlink() or any(parent.is_symlink() for parent in evidence.parents)):
    raise SystemExit('Evidence must be outside source without symlink parents.')
PY
for program in docker git python3 openssl install; do command -v "$program" >/dev/null || refuse "Required local tool is missing: $program"; done
privileged=()
if [[ "$(id -u)" != 0 && "$(id -u)" != 1000 ]]; then
  command -v sudo >/dev/null && sudo -n true || refuse 'Preparing UID 1000 fixtures requires noninteractive local sudo.'
  privileged=(sudo -n)
fi
existing_containers=$("${docker[@]}" ps -aq --filter "label=com.docker.compose.project=$project")
existing_volumes=$("${docker[@]}" volume ls -q --filter "label=com.docker.compose.project=$project")
if [[ -n "$existing_containers" || -n "$existing_volumes" ]]; then
  echo 'Acceptance Compose project already exists; no cleanup was attempted.' >&2
  exit 1
fi
if [[ "$mode" == local ]]; then mkdir -- "$evidence"; else mkdir -p -- "$evidence"; fi
for receipt in source-files.sha256 build-source.json execution-context.json cleanup.json result.json; do
  [[ ! -e "$evidence/$receipt" ]] || refuse 'Acceptance receipts already exist; do not overwrite a prior attempt.'
done
python3 - "$evidence/execution-context.json" "$mode" "$project" "$source_commit" "$source_tree" "${docker[@]}" <<'PY'
import json
from pathlib import Path
import sys
output, mode, project, commit, tree, *docker = sys.argv[1:]
with Path(output).open('x') as stream:
    json.dump({'execution_context': 'local_docker' if mode == 'local' else 'github_actions',
               'mode': mode, 'project': project, 'source_commit': commit, 'source_tree': tree,
               'docker_command_prefix': docker, 'github_identity_synthesized': False,
               'production_accepted': False, 'hosted_ci_accepted': False}, stream, indent=2)
    stream.write('\n')
PY
git ls-files -z | sort -z | xargs -0 sha256sum > "$evidence/source-files.sha256"
fixture=$(mktemp -d "$evidence/../livestock-compose.XXXXXX")
export EVENT_KEYS_DIR="$fixture/keys" OUTBOX_SCOPES_DIR="$fixture/scopes"
export BOOTSTRAP_PASSWORD_FILE="$fixture/container-password"
export BOOTSTRAP_USERNAME=compose-witness BOOTSTRAP_TENANT_NAME=CI BOOTSTRAP_FARM_NAME=Demo
export WEB_PORT="$web_port" PUBLIC_ORIGIN="http://127.0.0.1:$web_port" ALLOW_INSECURE_LOCAL=true
overlay="$fixture/compose-ci.json"
bootstrap_overlay="$fixture/compose-bootstrap-ci.json"
snapshot="$fixture/source"
compose_file="$snapshot/deployment/compose.yaml"
stack=("${docker[@]}" compose --project-name "$project" -f "$compose_file" -f "$overlay" --profile standalone)
engine_executed=0
stack_prepared=0
cleanup() {
  result=$?
  trap - EXIT INT TERM
  cleanup_result=0
  if [[ "$stack_prepared" == 1 ]]; then
    "${stack[@]}" down --volumes --remove-orphans --timeout 5 || cleanup_result=1
  fi
  remaining_containers=$("${docker[@]}" ps -aq --filter "label=com.docker.compose.project=$project") || cleanup_result=1
  remaining_volumes=$("${docker[@]}" volume ls -q --filter "label=com.docker.compose.project=$project") || cleanup_result=1
  if [[ -n "$remaining_containers" || -n "$remaining_volumes" ]]; then
    cleanup_result=1
  fi
  "${privileged[@]}" rm -rf -- "$fixture" || cleanup_result=1
  if [[ "$cleanup_result" != 0 ]]; then result=1; fi
  python3 - "$evidence" "$result" "$engine_executed" "$cleanup_result" "$mode" "$project" <<'PY' || result=1
import hashlib
import json
from pathlib import Path
import sys
root, code, engine, cleanup, mode, project = sys.argv[1:]
root = Path(root)
receipt = {"exit_code": int(code), "engine_executed": engine == "1",
           "fixture_and_project_cleanup_succeeded": cleanup == "0",
           "execution_context": "local_docker" if mode == "local" else "github_actions", "project": project,
           "image_cleanup_performed": False, "owned_image_tags_retained": True}
with (root / 'cleanup.json').open('x') as stream:
    json.dump(receipt, stream); stream.write('\n')
passed = receipt['exit_code'] == 0 and receipt['engine_executed'] and receipt['fixture_and_project_cleanup_succeeded'] and (root / 'comparison.json').is_file()
context = json.loads((root / 'execution-context.json').read_text())
with (root / 'result.json').open('x') as stream:
    json.dump({**receipt, 'status': 'PASSED' if passed else 'FAILED',
               'source_commit': context['source_commit'], 'source_tree': context['source_tree'],
               'docker_accepted': passed, 'hosted_ci_accepted': False, 'production_accepted': False}, stream, indent=2)
    stream.write('\n')
if mode == 'local':
    # Hosted CI binds its outer tee log after this script exits. Local receipts
    # have no asynchronous outer log; bind their complete saved file inventory.
    with (root / 'SHA256SUMS').open('x') as stream:
        for path in sorted(root.iterdir()):
            if path.name != 'SHA256SUMS' and path.is_file() and not path.is_symlink():
                stream.write(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.name + '\n')
PY
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
python3 - "$snapshot" "$evidence" "$overlay" "$bootstrap_overlay" "$source_commit" "$source_tree" "$project" <<'PY'
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys

snapshot, evidence, overlay, bootstrap_overlay, commit, tree, project = sys.argv[1:]
snapshot, evidence = Path(snapshot), Path(evidence)
# Materialize Git objects, not the worktree: ignored inputs must never enter
# COPY merely because .dockerignore includes their containing directory.
entries = subprocess.check_output(['git', 'ls-tree', '-rz', '--full-tree', commit], timeout=30).split(b'\0')
files = []
for entry in filter(None, entries):
    metadata, raw_name = entry.split(b'\t', 1)
    mode, kind, oid = metadata.split()
    name = raw_name.decode('utf-8')
    if (kind != b'blob' or mode not in (b'100644', b'100755') or Path(name).is_absolute()
            or any(part in ('', '.', '..') for part in name.split('/')) or '\n' in name or '\\' in name):
        raise SystemExit('Acceptance requires regular tracked files with safe relative names')
    files.append((name, mode, oid))
files.sort()
objects = subprocess.run(['git', 'cat-file', '--batch'], input=b''.join(oid + b'\n' for _, _, oid in files),
                         capture_output=True, check=True, timeout=30)
blobs = io.BytesIO(objects.stdout)
snapshot.mkdir(mode=0o700)
hashes = []
for name, mode, oid in files:
    returned_oid, kind, size = blobs.readline().split()
    content = blobs.read(int(size))
    if returned_oid != oid or kind != b'blob' or blobs.read(1) != b'\n':
        raise SystemExit('Git object stream did not match the pinned source tree')
    destination = snapshot / name
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.write_bytes(content)
    destination.chmod(0o555 if mode == b'100755' else 0o444)
    hashes.append(hashlib.sha256(content).hexdigest() + '  ' + name + '\n')
manifest = ''.join(hashes).encode()
if manifest != (evidence / 'source-files.sha256').read_bytes():
    raise SystemExit('Committed build bytes differ from the checked source manifest')
services = ("access", "livestock-core", "supply-service", "economics-service", "tracking-service", "web")
image_tags = {name: project + '-' + name + ':acceptance' for name in services}
build = {'context': str(snapshot), 'labels': {'org.opencontainers.image.revision': commit}}
Path(overlay).write_text(json.dumps({'services': {
    name: {'image': image_tags[name], 'build': build} for name in services}}))
Path(bootstrap_overlay).write_text(json.dumps({'services': {
    'bootstrap': {'image': image_tags['access'], 'build': build}}}))
with (evidence / 'build-source.json').open('x') as stream:
    json.dump({'source_commit': commit, 'source_tree': tree, 'tracked_files': len(files),
               'materialized_from': 'git_commit_objects', 'worktree_ignored_inputs_included': False,
               'source_manifest_sha256': hashlib.sha256(manifest).hexdigest(),
               'owned_image_tags': image_tags, 'bootstrap_image': image_tags['access']}, stream, indent=2)
    stream.write('\n')
PY
stack_prepared=1
mkdir "$EVENT_KEYS_DIR" "$OUTBOX_SCOPES_DIR"
for service in herd operations tracking; do
  openssl rand -hex 32 > "$EVENT_KEYS_DIR/$service.key"
done
openssl rand -hex 32 > "$fixture/client-password"
if [[ "$(id -u)" == 1000 ]]; then
  install -m 0600 "$fixture/client-password" "$BOOTSTRAP_PASSWORD_FILE"
else
  "${privileged[@]}" install -m 0600 -o 1000 -g 1000 "$fixture/client-password" "$BOOTSTRAP_PASSWORD_FILE"
  "${privileged[@]}" chown 1000:1000 "$EVENT_KEYS_DIR"/*.key "$OUTBOX_SCOPES_DIR"
fi
"${docker[@]}" version > "$evidence/engine.txt"
engine_executed=1
"${docker[@]}" compose version >> "$evidence/engine.txt"
"${stack[@]}" config --quiet
"${stack[@]}" build --builder default 2>&1 | tee "$evidence/build.log"
"${docker[@]}" compose --project-name "$project" -f "$compose_file" -f "$overlay" \
  -f "$snapshot/deployment/compose.bootstrap.yaml" -f "$bootstrap_overlay" \
  --profile bootstrap run --no-deps --rm bootstrap >/dev/null

record_stack() {
  python3 - "$project" "$compose_file" "$overlay" "$source_commit" "$evidence/$1.json" "${docker[@]}" <<'PY'
import json
from pathlib import Path
import subprocess
import sys

project, compose_file, overlay, revision, output, *docker = sys.argv[1:]
stack = docker + ["compose", "--project-name", project, "-f", compose_file, "-f", overlay,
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
            or container['Config']['Image'] != project + '-' + service + ':acceptance'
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
python3 "$snapshot/tests/ci_http_smoke.py" "$PUBLIC_ORIGIN" "$BOOTSTRAP_USERNAME" "$fixture/client-password" \
  --phase create --witness "$evidence/http-witness.json" > "$evidence/http-initial.json"
# Remove containers, retain the named state volumes, and recreate from the same images.
"${stack[@]}" down --remove-orphans --timeout 5
"${stack[@]}" up --no-build --detach --wait --wait-timeout 180
record_stack recreated
python3 "$snapshot/tests/ci_http_smoke.py" "$PUBLIC_ORIGIN" "$BOOTSTRAP_USERNAME" "$fixture/client-password" \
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
        or any(first[name] != second[name] for name in ("animal_id", "farm_id", "operation_id",
                   "attachment_id", "attachment_sha256", "attachment_size_bytes", "attachment_operation_id"))):
    raise SystemExit("HTTP witnesses do not identify the same committed operation")
(root / "comparison.json").write_text(json.dumps({"source_commit": before["source_commit"],
    "recreated_containers": len(after["containers"]), "preserved_named_volumes": len(after["volumes"]),
    "same_images": True, "original_http_receipt_verified": True,
    "original_attachment_metadata_and_content_verified": True}) + "\n")
PY
test -z "$(git status --porcelain --untracked-files=all)"
sha256sum --check --quiet "$evidence/source-files.sha256"
(cd -- "$snapshot" && sha256sum --check --quiet "$evidence/source-files.sha256")
