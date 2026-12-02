#!/usr/bin/env bash
# honeycomb-query.sh: run liveness / error queries via Honeycomb MCP (factory.tools.honeycomb) -> inputs/honeycomb.json.
# enabled, dataset, environment, liveness and errors come from the normalised target profile (inputs/factory.json .honeycomb).
set -euo pipefail
# shellcheck source=lib.sh source-path=SCRIPTDIR
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

OUT="$INPUTS_DIR/honeycomb.json"
PROFILE="$INPUTS_DIR/factory.json"
DEPLOY="$INPUTS_DIR/deploy.json"
AGENT="${AGENT:-}"
mkdir -p "$INPUTS_DIR"

if [ "$(jq -r '.honeycomb.enabled // false' "$PROFILE")" != "true" ]; then
  jq -n '{enabled: false, liveness: null, errors: []}' >"$OUT"
  exit 0
fi
: "${HONEYCOMB_QUERY_KEY:?HONEYCOMB_QUERY_KEY required}"
dataset="$(jq -r '.honeycomb.dataset // empty' "$PROFILE")"
[ -n "$dataset" ] || die "profile honeycomb.enabled is true but honeycomb.dataset is not set"
environment="$(jq -r '.honeycomb.environment // empty' "$PROFILE")"
[ -n "$environment" ] || die "profile honeycomb.enabled is true but honeycomb.environment is not set"
log "honeycomb: dataset=$dataset environment=$environment"

py=(uv run --frozen python)
if [ -n "${FACTORY_PYTHON:-}" ]; then
  py=("$FACTORY_PYTHON")
fi
args=(-m factory.tools.honeycomb --profile "$PROFILE" --agent "$AGENT" --out "$OUT")
if [ -f "$DEPLOY" ]; then
  args+=(--deploy "$DEPLOY")
fi

if "${py[@]}" "${args[@]}"; then
  exit 0
else
  if [ "$AGENT" = "incident-responder" ]; then
    die "honeycomb query failed"
  fi
  warn "honeycomb query failed; continuing with error marker"
  jq -n '{enabled: true, liveness: null, errors: [], error: "honeycomb query failed"}' >"$OUT"
fi
