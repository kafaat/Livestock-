# Container build assets for local v5

These are container build and Compose inputs for four independent processes:
access, herd, operations and web. The recommended entrypoint for every image is
`python -m runtime`; all images use `deployment/Dockerfile` with an explicit
`SERVICE` build argument. No legacy service-specific entrypoint is used here.

## Verification state

**Structural checks only. Image build: NOT_RUN. Container startup: NOT_RUN.**
This host has no Docker executable or available Docker daemon. No image was
built, pulled, pushed or deployed. YAML parsing and source inspection cannot
establish that a registry is reachable, dependency downloads succeed, container
permissions work, or readiness succeeds under Docker.

The default base is the mutable minor-line tag
`python:3.12-slim-bookworm`. Its current registry contents and digest have not
been verified. A controlled release must resolve and approve an immutable
digest, provide it as `PYTHON_BASE_IMAGE`, then perform the build and runtime
acceptance checks. This file does not claim that base-image review is complete.

`requirements.lock` records the installed dependency closure supplied by the
runtime task. The image build installs that lock; preparing these assets did
not install anything on the host. A dependency lock alone does not establish a
successful image build.

## Build and one-time owner initialization

Run all commands from the v5 project root. Supply non-secret configuration and
the path of an owner-only password file outside the source/build context:

```bash
export BOOTSTRAP_USERNAME='your-chosen-owner-name'
export BOOTSTRAP_TENANT_NAME='your-chosen-tenant-name'
export BOOTSTRAP_FARM_NAME='your-chosen-farm-name'
export BOOTSTRAP_PASSWORD_FILE='/absolute/path/outside/project/owner-password'
```

These examples are placeholders, not predefined accounts. The password itself
must be read only from the file; do not put it into arguments, Compose values,
an environment variable, a Docker build argument, source or evidence. The
local Compose secret is backed by the host file, so prepare that file with
ownership readable by UID 1000 and mode 0600. Compose file-backed secrets do
not reliably remap the host file's UID/GID.

On a host with Docker available, first build and then explicitly run the
bootstrap profile:

```bash
docker compose -f deployment/compose.yaml build
docker compose -f deployment/compose.yaml -f deployment/compose.bootstrap.yaml --profile bootstrap run --rm bootstrap
```

The one-shot bootstrap container has no network and writes only the access
database volume. The CLI must reject silent rebootstrap of an existing owner.
Bootstrap variables live in a separate overlay so normal startup does not
require them. Successful account initialization is distinct from readiness;
the database schema may be ready before an owner exists.

## Local loopback startup

The default published address is `127.0.0.1:8000`. Only web is published; access,
herd and operations are reached through the Compose network. For an explicit
local HTTP session, set:

```bash
export PUBLIC_ORIGIN='http://127.0.0.1:8000'
export ALLOW_INSECURE_LOCAL=true
docker compose -f deployment/compose.yaml up -d
docker compose -f deployment/compose.yaml ps
```

The default value of `ALLOW_INSECURE_LOCAL` is false. Starting the default HTTP
origin without that explicit local opt-in must fail closed. For an HTTPS
deployment behind a separately configured reverse proxy, supply the exact
HTTPS `PUBLIC_ORIGIN` and keep insecure-local mode false. TLS termination and
remote deployment are outside these assets' acceptance scope.

If `WEB_PORT` is changed, update the port in `PUBLIC_ORIGIN` as well. The web
health probe connects to its internal loopback port and sets `Host` from
`PUBLIC_ORIGIN`; it therefore does not depend on external DNS or TLS routing.
All health probes call the real `/health/ready` endpoint, with environment
proxies disabled. Web readiness includes its downstream service checks.

## Persistence and privileges

- Access, herd and operations each have their own named volume and SQLite file.
- The web process has no database volume.
- Containers run as numeric UID/GID 1000 with a read-only root filesystem,
  temporary `/tmp`, all capabilities dropped and no-new-privileges enabled.
- The image prepares `/data` with owner 1000:1000 and mode 0700 so Docker can
  initialize a new named volume from that directory. Existing volumes with
  incompatible ownership require an explicit operator migration; no startup
  command recursively changes arbitrary existing data ownership.
- The bootstrap password is mounted only into the explicit one-shot container.
  It is not mounted into long-running services or copied into the image.

Stop and remove this Compose project's containers without deleting its data:

```bash
docker compose -f deployment/compose.yaml down
```

Do not add `--volumes` unless deletion of the recorded data is intended and
authorized. Database backups and restore acceptance remain separate work.

## Legacy operations assets

The earlier `services/operations/Dockerfile` and
`services/operations/__main__.py` used conflicting environment names and have
been removed. All four services use `python -m runtime` and the shared
`deployment/Dockerfile`. The operations README and Arabic run guide describe
this same supported contract.
