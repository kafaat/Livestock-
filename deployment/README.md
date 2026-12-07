# Livestock v10 container profiles

Run the following commands at the source root. The verified Python base image digest is in the Dockerfile. The image installs the v5 pinned runtime closure and the v6 PostgreSQL/OIDC additions. The host needs a local Docker Engine and Compose to build and run the services. Actual Compose configuration validation and native application execution are recorded separately.

v10 retains the existing Compose project name (`livestock-v6-local`) and volume names
to preserve upgrade identity; service build images use v10 tags. Do not remove volumes
to upgrade. The native runtime also retains browser storage identities. The current
qualification report is explicit about whether these images actually ran.

| Selection | Processes |
|---|---|
| standalone | Access, Core, Supply, Economics, Tracking, Web |
| lab | The same six local processes for integration checks |
| tracking | Access, Core, Tracking, Economics |
| integrated | The six standalone processes plus the optional SAHOOL adapter |

Run one profile at a time through the wrapper. It rejects inherited COMPOSE_PROFILES and COMPOSE_FILE. All profiles refer to a single definition for each service, database volume and port binding. Stop the previous selection before switching profiles. Only Web publishes a host port, bound to loopback. Owners use separate volumes, read-only root filesystems and non-root UID/GID 1000. A new named volume is initialized from /data in the image. Back up existing state before changing its deployment.

## SQLite profile

Prepare the event keys and the explicit authorized farm registry in a private host directory outside the build context. Files mounted from the host must be readable by the container's numeric UID. The scope registry uses a dedicated directory mount so atomic replacements become visible to the running relays.

```bash
python -m cli event-keys --state-dir "$PRIVATE_CONFIG"
export EVENT_KEYS_DIR="$PRIVATE_CONFIG/event-keys"
export OUTBOX_SCOPES_DIR="$PRIVATE_CONFIG/relay-scopes"
export PUBLIC_ORIGIN='http://127.0.0.1:8000'
export ALLOW_INSECURE_LOCAL=true
python -m deployment.compose standalone config
python -m deployment.compose standalone build
```

Set BOOTSTRAP_USERNAME, BOOTSTRAP_TENANT_NAME, BOOTSTRAP_FARM_NAME and BOOTSTRAP_PASSWORD_FILE to operator-provided values. The last variable contains a private file path. Bootstrap writes the new Access account and records the explicit farm in the relay registry. Regular producers mount the registry read-only.

```bash
python -m deployment.compose bootstrap run
python -m deployment.compose standalone up
python -m deployment.compose standalone ps
python -m deployment.compose standalone down
```

For integrated mode also configure SAHOOL_URL, SAHOOL_MAP_FILE and SAHOOL_TOKEN_FILE. Pass secrets as private files outside the source tree. The adapter's health endpoint reports its local readiness and configuration. It does not imply remote provider acceptance. Standalone has no adapter dependency.

## PostgreSQL profile

Provision a separate database, owner and restricted app login for each stateful service. Run the owner migrations explicitly and provision the identity with the CLI documented in the Arabic runtime guide. Export LIVESTOCK_PG_DSN_DIR containing one private [service].dsn file per enabled stateful service. Filenames use the runtime names access, herd, operations, economics, tracking and adapter. Set EVENT_KEYS_DIR and OUTBOX_SCOPES_DIR as above. Select a configuration with an explicitly reachable PostgreSQL endpoint from inside the container network.

```bash
python -m deployment.compose standalone config --backend postgres
python -m deployment.compose standalone up --backend postgres
python -m deployment.compose standalone down --backend postgres
```

The PostgreSQL overlay uses already-provisioned databases. Core keeps private attachments on its own writable volume. Service processes receive restricted DSN files. Migrations use owner credentials outside application containers. The image contains the migration SQL. Refer to [the Arabic runtime guide](../docs/RUNTIME_v6_AR.md) for role boundaries and restore verification.

For a configured confidential OIDC client, set OIDC_ISSUER, OIDC_CLIENT_ID, OIDC_REDIRECT_URI and OIDC_CLIENT_SECRET_FILE and add `--oidc` to the profile command. Only Access mounts the client secret. The callback must match the registration and Web public origin. Bind an existing Access user with `cli oidc-link` before the first login.

The wrapper checks the already-running project before `up` and rejects a different running service selection. Operational commands use a local Unix Docker endpoint. A standalone Compose executable may be selected with `LIVESTOCK_COMPOSE_BIN`, which also permits native `config` validation on a workstation without a daemon.
