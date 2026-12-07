#!/usr/bin/env bash
# Hosted CI entry point; local runs must use the explicit local acceptance tool.
set -euo pipefail
: "${RUNNER_TEMP:?Use an isolated CI runner temporary directory}"
if [[ "${GITHUB_ACTIONS:-}" != true || -n "${DOCKER_CONTEXT:-}" || -n "${DOCKER_HOST:-}" ||
      -n "${DOCKER_TLS_VERIFY:-}" || -n "${DOCKER_CERT_PATH:-}" ]]; then
  echo 'Expected a local default Docker Engine on a disposable GitHub runner.' >&2
  exit 1
fi
exec bash "$(dirname -- "${BASH_SOURCE[0]}")/../tools/run_compose_acceptance.sh" --mode github
