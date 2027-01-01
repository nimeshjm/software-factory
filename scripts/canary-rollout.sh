#!/usr/bin/env bash
# canary-rollout.sh: progressive Cloudflare Worker rollout via Gradual Deployments,
# gated at each stage by Playwright synthetic smoke (smoke/http.spec.ts) and a Honeycomb
# SLO error-budget query (scripts/honeycomb-query.sh), with automatic rollback to the
# previous Worker version on failure.
#
# Exit codes (see CONTRACTS.md ## Deploy & verify):
#   0  promoted (or --dry-run succeeded / identical version already active)
#   2  invalid config or missing required env
#   3  pre-rollout deployments list / versions upload / initial deploy failure (traffic untouched)
#   4  stage deploy or health-gate failure; automatically rolled back to previous version
#   5  rollback failed or no previous version available for rollback
set -euo pipefail
# shellcheck source=lib.sh source-path=SCRIPTDIR
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

# --- Options & defaults ------------------------------------------------------
DRY_RUN="${CANARY_DRY_RUN:-false}"
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=true ;;
    -h|--help)
      printf 'Usage: %s [--dry-run]\n' "$(basename "$0")"
      exit 0
      ;;
    *)
      printf '::error::unknown argument: %s\n' "$arg" >&2
      exit 2
      ;;
  esac
done

CONTROL_PLANE_DIR="${CONTROL_PLANE_DIR:-$FACTORY_ROOT/control-plane}"
SMOKE_DIR="${SMOKE_DIR:-$FACTORY_ROOT/smoke}"
HONEYCOMB_QUERY_SCRIPT="${HONEYCOMB_QUERY_SCRIPT:-$SCRIPT_DIR/honeycomb-query.sh}"
WRANGLER_BIN="${WRANGLER_BIN:-}"
PLAYWRIGHT_BIN="${PLAYWRIGHT_BIN:-}"

CANARY_STAGES="${CANARY_STAGES-10 50 100}"
CANARY_SOAK_S="${CANARY_SOAK_S:-30}"
CANARY_SMOKE_PATHS="${CANARY_SMOKE_PATHS-/status /dashboard}"
CANARY_SMOKE_ATTEMPTS="${CANARY_SMOKE_ATTEMPTS:-3}"
CANARY_SMOKE_RETRY_S="${CANARY_SMOKE_RETRY_S:-10}"
CANARY_HONEYCOMB_ENABLED="${CANARY_HONEYCOMB_ENABLED:-true}"
CANARY_SLO_WINDOW_MINUTES="${CANARY_SLO_WINDOW_MINUTES:-15}"
CANARY_SLO_MIN_EVENTS="${CANARY_SLO_MIN_EVENTS:-0}"
CANARY_SLO_ATTEMPTS="${CANARY_SLO_ATTEMPTS:-2}"
CANARY_SLO_RETRY_S="${CANARY_SLO_RETRY_S:-10}"
CANARY_MAX_ERROR_RATE="${CANARY_MAX_ERROR_RATE:-0.01}"
CANARY_MAX_ERROR_COUNT="${CANARY_MAX_ERROR_COUNT:-}"
HONEYCOMB_ENVIRONMENT="${HONEYCOMB_ENVIRONMENT:-software-factory}"
FACTORY_URL="${FACTORY_URL:-}"
FACTORY_URL="${FACTORY_URL%/}"
CANARY_REPORT_FILE="${CANARY_REPORT_FILE:-}"

RAW_SHA="${CANARY_COMMIT_SHA:-${GITHUB_SHA:-}}"
if [ -z "$RAW_SHA" ]; then
  RAW_SHA="$(git -C "$FACTORY_ROOT" rev-parse --short=12 HEAD 2>/dev/null || printf 'manual')"
fi
SHORT_SHA="$(printf '%s' "$RAW_SHA" | cut -c1-12 | tr -cs 'A-Za-z0-9._-' '-' | sed 's/^-*//; s/-*$//')"
[ -n "$SHORT_SHA" ] || SHORT_SHA="manual"

STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
PREV_VERSION_ID=""
NEW_VERSION_ID=""
FAILED_STAGE=""
FAILURE_REASON=""
ROLLED_BACK=false
TRAFFIC_SHIFTED=false
WORK_TMP="$(mktemp -d)"
STAGES_FILE="$WORK_TMP/stages.json"
printf '[]\n' >"$STAGES_FILE"

# shellcheck disable=SC2329 # invoked indirectly via EXIT trap
cleanup() {
  rm -rf "$WORK_TMP"
  rm -f "$SMOKE_DIR/playwright-report.json"
}
trap cleanup EXIT

# --- Helpers -----------------------------------------------------------------
write_report() {
  local status="$1"
  [ -n "$CANARY_REPORT_FILE" ] || return 0
  mkdir -p "$(dirname "$CANARY_REPORT_FILE")"
  jq -n \
    --arg status "$status" \
    --arg sha "$RAW_SHA" \
    --arg prev "$PREV_VERSION_ID" \
    --arg next "$NEW_VERSION_ID" \
    --arg started "$STARTED_AT" \
    --arg failed_stage "$FAILED_STAGE" \
    --arg reason "$FAILURE_REASON" \
    --argjson rolled_back "$ROLLED_BACK" \
    --slurpfile stages "$STAGES_FILE" \
    '{
      status: $status,
      commit_sha: $sha,
      previous_version_id: (if $prev == "" then null else $prev end),
      new_version_id: (if $next == "" then null else $next end),
      started_at: $started,
      stages: $stages[0],
      failed_stage: (if $failed_stage == "" then null else ($failed_stage | tonumber) end),
      failure_reason: (if $reason == "" then null else $reason end),
      rolled_back: $rolled_back
    }' >"$CANARY_REPORT_FILE"
}

fail_config() {
  FAILURE_REASON="$1"
  printf '::error::canary config error: %s\n' "$FAILURE_REASON" >&2
  write_report "invalid_config"
  exit 2
}

is_nonneg_int() { [[ "$1" =~ ^[0-9]+$ ]]; }
is_pos_int() { [[ "$1" =~ ^[1-9][0-9]*$ ]]; }
is_uuid() { [[ "$1" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; }

append_stage() {
  local stage_json="$1"
  jq --argjson s "$stage_json" '. + [$s]' "$STAGES_FILE" >"$STAGES_FILE.tmp"
  mv "$STAGES_FILE.tmp" "$STAGES_FILE"
}

run_wrangler() {
  if [ -n "$WRANGLER_BIN" ]; then
    "$WRANGLER_BIN" "$@"
  else
    (cd "$CONTROL_PLANE_DIR" && npx --no-install wrangler "$@")
  fi
}

run_playwright() {
  if [ -n "$PLAYWRIGHT_BIN" ]; then
    (cd "$SMOKE_DIR" && "$PLAYWRIGHT_BIN" test)
  else
    (cd "$SMOKE_DIR" && npx --no-install playwright test)
  fi
}

strip_ansi() {
  local esc
  esc=$'\033'
  sed -E "s/${esc}\\[[0-9;]*[A-Za-z]//g"
}

default_dataset() {
  local wrangler_cfg="$CONTROL_PLANE_DIR/wrangler.jsonc"
  local ds=""
  if [ -f "$wrangler_cfg" ]; then
    ds="$(sed 's://.*$::' "$wrangler_cfg" | sed -nE 's/.*"HONEYCOMB_DATASET"[[:space:]]*:[[:space:]]*"([^"]*)".*/\1/p' | head -n1 || true)"
  fi
  printf '%s' "${ds:-factory}"
}

rollback() {
  local pct="$1" reason="$2"
  FAILED_STAGE="$pct"
  FAILURE_REASON="$reason"
  warn "canary stage ${pct}% failed: ${reason}"

  if [ -z "$PREV_VERSION_ID" ]; then
    printf '::error::no previous Worker version available to roll back after stage %s%% failure (%s)\n' "$pct" "$reason" >&2
    ROLLED_BACK=false
    write_report "rollback_failed"
    exit 5
  fi

  log "canary: rolling back to ${PREV_VERSION_ID}@100%"
  local rb_out="$WORK_TMP/rollback.out"
  if run_wrangler versions deploy "${PREV_VERSION_ID}@100%" --yes \
      --message "rollback from ${NEW_VERSION_ID} after stage ${pct}% failure" >"$rb_out" 2>&1; then
    cat "$rb_out" >&2
    ROLLED_BACK=true
    log "canary: rollback succeeded (${PREV_VERSION_ID}@100%)"
    write_report "rolled_back"
    exit 4
  fi

  cat "$rb_out" >&2
  printf '::error::canary rollback to %s failed\n' "$PREV_VERSION_ID" >&2
  ROLLED_BACK=false
  write_report "rollback_failed"
  exit 5
}

# --- Validate configuration --------------------------------------------------
if [ "$DRY_RUN" != "true" ] && [ "$DRY_RUN" != "false" ]; then
  fail_config "CANARY_DRY_RUN must be true or false (got '$DRY_RUN')"
fi
if [ "$CANARY_HONEYCOMB_ENABLED" != "true" ] && [ "$CANARY_HONEYCOMB_ENABLED" != "false" ]; then
  fail_config "CANARY_HONEYCOMB_ENABLED must be true or false (got '$CANARY_HONEYCOMB_ENABLED')"
fi

if [ -z "${CANARY_STAGES//[[:space:]]/}" ]; then
  fail_config "CANARY_STAGES must not be empty"
fi
read -r -a STAGES <<<"$CANARY_STAGES"
prev_pct=0
for pct in "${STAGES[@]}"; do
  if ! is_pos_int "$pct" || [ "$pct" -gt 100 ]; then
    fail_config "CANARY_STAGES entry '$pct' must be an integer in 1..100"
  fi
  if [ "$pct" -le "$prev_pct" ]; then
    fail_config "CANARY_STAGES must be strictly increasing (got '$CANARY_STAGES')"
  fi
  prev_pct="$pct"
done
if [ "$prev_pct" -ne 100 ]; then
  fail_config "CANARY_STAGES must end at 100 (got '$CANARY_STAGES')"
fi

if ! is_nonneg_int "$CANARY_SOAK_S"; then fail_config "CANARY_SOAK_S must be >= 0 integer"; fi
if ! is_pos_int "$CANARY_SMOKE_ATTEMPTS"; then fail_config "CANARY_SMOKE_ATTEMPTS must be >= 1 integer"; fi
if ! is_nonneg_int "$CANARY_SMOKE_RETRY_S"; then fail_config "CANARY_SMOKE_RETRY_S must be >= 0 integer"; fi
if ! is_pos_int "$CANARY_SLO_ATTEMPTS"; then fail_config "CANARY_SLO_ATTEMPTS must be >= 1 integer"; fi
if ! is_nonneg_int "$CANARY_SLO_RETRY_S"; then fail_config "CANARY_SLO_RETRY_S must be >= 0 integer"; fi
if ! is_pos_int "$CANARY_SLO_WINDOW_MINUTES"; then fail_config "CANARY_SLO_WINDOW_MINUTES must be >= 1 integer"; fi
if ! is_nonneg_int "$CANARY_SLO_MIN_EVENTS"; then fail_config "CANARY_SLO_MIN_EVENTS must be >= 0 integer"; fi
if ! [[ "$CANARY_MAX_ERROR_RATE" =~ ^(0(\.[0-9]+)?|1(\.0+)?)$ ]]; then
  fail_config "CANARY_MAX_ERROR_RATE must be a decimal in [0, 1] (got '$CANARY_MAX_ERROR_RATE')"
fi
if [ -n "$CANARY_MAX_ERROR_COUNT" ] && ! is_nonneg_int "$CANARY_MAX_ERROR_COUNT"; then
  fail_config "CANARY_MAX_ERROR_COUNT must be a non-negative integer (got '$CANARY_MAX_ERROR_COUNT')"
fi

if [ -z "${CANARY_SMOKE_PATHS//[[:space:]]/}" ]; then
  fail_config "CANARY_SMOKE_PATHS must not be empty"
fi
read -r -a SMOKE_PATHS_ARR <<<"$CANARY_SMOKE_PATHS"
for sp in "${SMOKE_PATHS_ARR[@]}"; do
  if [[ "$sp" != /* ]]; then
    fail_config "CANARY_SMOKE_PATHS entry '$sp' must start with '/'"
  fi
done

if [ "$DRY_RUN" != "true" ]; then
  if [ -z "$FACTORY_URL" ]; then
    fail_config "FACTORY_URL is required"
  fi
  if [[ ! "$FACTORY_URL" =~ ^https?://[^[:space:]]+$ ]]; then
    fail_config "FACTORY_URL must start with http:// or https:// (got '$FACTORY_URL')"
  fi
  if [ "$CANARY_HONEYCOMB_ENABLED" = "true" ] && [ -z "${HONEYCOMB_QUERY_KEY:-}" ]; then
    fail_config "HONEYCOMB_QUERY_KEY is required when CANARY_HONEYCOMB_ENABLED=true"
  fi
fi

HONEYCOMB_DATASET="${HONEYCOMB_DATASET:-$(default_dataset)}"

# --- Build TargetProfile JSON for smoke + honeycomb-query.sh -----------------
SMOKE_PATHS_JSON="$(printf '%s\n' "${SMOKE_PATHS_ARR[@]}" | jq -R . | jq -s .)"
PROFILE_PATH="$WORK_TMP/factory.json"
jq -n \
  --argjson paths "$SMOKE_PATHS_JSON" \
  --argjson hc_enabled "$CANARY_HONEYCOMB_ENABLED" \
  --arg dataset "$HONEYCOMB_DATASET" \
  --arg environment "$HONEYCOMB_ENVIRONMENT" \
  --argjson win "$CANARY_SLO_WINDOW_MINUTES" \
  --argjson min_events "$CANARY_SLO_MIN_EVENTS" \
  '{
    smoke: {
      version: null,
      paths: $paths,
      expect: {status: 200, content_type: null}
    },
    honeycomb: {
      enabled: $hc_enabled,
      dataset: $dataset,
      environment: $environment,
      liveness: {
        filters: [{column: "service", op: "=", value: "factory-control-plane"}],
        window_minutes: $win,
        min_events: $min_events
      },
      errors: {
        filters: [
          {column: "service", op: "=", value: "factory-control-plane"},
          {column: "name", op: "=", value: "tick.error"}
        ],
        window_minutes: $win,
        group_by: ["name", "error"],
        fallback_group_by: ["name"]
      }
    }
  }' >"$PROFILE_PATH"

# --- Dry run -----------------------------------------------------------------
if [ "$DRY_RUN" = "true" ]; then
  log "canary: dry-run upload (no live traffic changes)"
  if run_wrangler versions upload --dry-run; then
    write_report "dry_run"
    exit 0
  fi
  FAILURE_REASON="dry-run wrangler versions upload failed"
  printf '::error::%s\n' "$FAILURE_REASON" >&2
  write_report "upload_failed"
  exit 3
fi

# --- Snapshot current active Worker version ----------------------------------
DEPLOYMENTS_JSON="$WORK_TMP/deployments.json"
DEPLOYMENTS_ERR="$WORK_TMP/deployments.err"
log "canary: listing active Worker deployments"
if ! run_wrangler deployments list --json >"$DEPLOYMENTS_JSON" 2>"$DEPLOYMENTS_ERR"; then
  cat "$DEPLOYMENTS_ERR" >&2 || true
  FAILURE_REASON="wrangler deployments list --json failed"
  printf '::error::%s\n' "$FAILURE_REASON" >&2
  write_report "upload_failed"
  exit 3
fi
if [ -s "$DEPLOYMENTS_ERR" ]; then
  cat "$DEPLOYMENTS_ERR" >&2
fi
if ! jq -e 'type == "array"' "$DEPLOYMENTS_JSON" >/dev/null 2>&1; then
  FAILURE_REASON="wrangler deployments list --json returned invalid JSON array"
  printf '::error::%s\n' "$FAILURE_REASON" >&2
  write_report "upload_failed"
  exit 3
fi

DEP_COUNT="$(jq -r 'length' "$DEPLOYMENTS_JSON")"
if ! PREV_VERSION_ID="$(jq -r 'if length == 0 then "" else (sort_by(.created_on // "") | last | (if (.versions == null) then [] else .versions end) | sort_by(if .percentage == null then 0 else .percentage end) | last | .version_id // "") end' "$DEPLOYMENTS_JSON" 2>/dev/null)"; then
  FAILURE_REASON="wrangler deployments list --json contained unexpected schema"
  printf '::error::%s\n' "$FAILURE_REASON" >&2
  write_report "upload_failed"
  exit 3
fi
if [ "$DEP_COUNT" -gt 0 ] && [ -z "$PREV_VERSION_ID" ]; then
  FAILURE_REASON="wrangler deployments list --json returned $DEP_COUNT deployment(s) with no active version_id"
  printf '::error::%s\n' "$FAILURE_REASON" >&2
  write_report "upload_failed"
  exit 3
fi
if [ -n "$PREV_VERSION_ID" ] && ! is_uuid "$PREV_VERSION_ID"; then
  FAILURE_REASON="active version ID from deployments list is not a valid UUID: $PREV_VERSION_ID"
  printf '::error::%s\n' "$FAILURE_REASON" >&2
  write_report "upload_failed"
  exit 3
fi
if [ -n "$PREV_VERSION_ID" ]; then
  log "canary: previous active version: $PREV_VERSION_ID"
else
  log "canary: no previous active deployment found (bootstrap mode)"
fi

# --- Upload candidate Worker version -----------------------------------------
UPLOAD_OUT="$WORK_TMP/upload.out"
log "canary: uploading new Worker version (tag=$SHORT_SHA)"
if ! run_wrangler versions upload --tag "$SHORT_SHA" --message "canary rollout $SHORT_SHA" >"$UPLOAD_OUT" 2>&1; then
  cat "$UPLOAD_OUT" >&2
  FAILURE_REASON="wrangler versions upload failed"
  printf '::error::%s\n' "$FAILURE_REASON" >&2
  write_report "upload_failed"
  exit 3
fi
cat "$UPLOAD_OUT" >&2

NEW_VERSION_ID="$(strip_ansi <"$UPLOAD_OUT" \
  | grep -Eo 'Worker Version ID:[[:space:]]*[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}' \
  | tail -n1 \
  | grep -Eo '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}' || true)"
if [ -z "$NEW_VERSION_ID" ] || ! is_uuid "$NEW_VERSION_ID"; then
  FAILURE_REASON="could not parse Worker Version ID from wrangler versions upload output"
  printf '::error::%s\n' "$FAILURE_REASON" >&2
  write_report "upload_failed"
  exit 3
fi
log "canary: uploaded version: $NEW_VERSION_ID"

if [ -n "$PREV_VERSION_ID" ] && [ "$NEW_VERSION_ID" = "$PREV_VERSION_ID" ]; then
  log "canary: uploaded version matches active version; nothing to roll out"
  write_report "promoted"
  exit 0
fi

# --- Health gate helpers -----------------------------------------------------
check_smoke() {
  local attempt=1
  local smoke_out="$WORK_TMP/smoke.json"
  local report_json="$SMOKE_DIR/playwright-report.json"

  while [ "$attempt" -le "$CANARY_SMOKE_ATTEMPTS" ]; do
    rm -f "$report_json" "$smoke_out"
    log "canary: smoke attempt ${attempt}/${CANARY_SMOKE_ATTEMPTS} against ${FACTORY_URL}"
    local pw_rc=0
    TARGET_BASE_URL="$FACTORY_URL" FACTORY_PROFILE="$PROFILE_PATH" run_playwright || pw_rc=$?
    if [ "$pw_rc" -eq 0 ] && [ -s "$report_json" ]; then
      if node "$SMOKE_DIR/to-smoke-json.mjs" "$report_json" >"$smoke_out" 2>/dev/null \
          && jq -e '(.passed == true) and ((.tests // []) | length > 0)' "$smoke_out" >/dev/null 2>&1; then
        SMOKE_STATUS="pass"
        return 0
      fi
    fi
    if [ "$attempt" -lt "$CANARY_SMOKE_ATTEMPTS" ] && [ "$CANARY_SMOKE_RETRY_S" -gt 0 ]; then
      sleep "$CANARY_SMOKE_RETRY_S"
    fi
    attempt=$((attempt + 1))
  done

  SMOKE_STATUS="fail"
  return 1
}

check_slo() {
  SLO_ERROR_COUNT=0
  SLO_TOTAL_EVENTS=0
  SLO_ERROR_RATE="0"
  SLO_REASON=""

  if [ "$CANARY_HONEYCOMB_ENABLED" != "true" ]; then
    SLO_STATUS="skipped"
    return 0
  fi

  local attempt=1
  local hc_out="$WORK_TMP/honeycomb.json"
  while [ "$attempt" -le "$CANARY_SLO_ATTEMPTS" ]; do
    rm -f "$hc_out"
    log "canary: Honeycomb SLO check attempt ${attempt}/${CANARY_SLO_ATTEMPTS}"
    local hc_rc=0
    INPUTS_DIR="$WORK_TMP" AGENT="canary" "$HONEYCOMB_QUERY_SCRIPT" || hc_rc=$?

    if [ "$hc_rc" -eq 0 ] && [ -s "$hc_out" ] \
        && jq -e 'type == "object" and (.enabled == true) and (.error == null)' "$hc_out" >/dev/null 2>&1; then
      local eval_json=""
      if eval_json="$(jq -ce \
        --arg since "$STARTED_AT" \
        --argjson max_rate "$CANARY_MAX_ERROR_RATE" \
        --arg max_count "$CANARY_MAX_ERROR_COUNT" '
        (if .errors == null then [] elif (.errors | type) == "array" then .errors else error("errors must be array") end) as $errs_arr
        | [$errs_arr[] | select(if .last_seen == null or .last_seen == "" then true elif (.last_seen | type) == "string" then .last_seen >= $since else error("last_seen must be string") end)] as $fresh
        | ($fresh | map((if .count == null then 0 else .count end) | if type == "number" then . else error("count must be number") end) | add // 0) as $errs
        | ((if .liveness.events == null then 0 else .liveness.events end) | if type == "number" then . else error("liveness.events must be number") end) as $total
        | ((.liveness.passed // false) == true) as $live_ok
        | (if $total > $errs then $total else $errs end) as $denom
        | (if $errs == 0 then 0 else ($errs / $denom) end) as $rate
        | ($rate <= $max_rate) as $rate_ok
        | (if $max_count == "" then true else ($errs <= ($max_count | tonumber)) end) as $count_ok
        | {
            error_count: $errs,
            total_events: $total,
            error_rate: $rate,
            liveness_ok: $live_ok,
            rate_ok: $rate_ok,
            count_ok: $count_ok,
            passed: ($live_ok and $rate_ok and $count_ok)
          }
      ' "$hc_out" 2>/dev/null)" && [ -n "$eval_json" ]; then
        SLO_ERROR_COUNT="$(jq -r '.error_count' <<<"$eval_json")"
        SLO_TOTAL_EVENTS="$(jq -r '.total_events' <<<"$eval_json")"
        SLO_ERROR_RATE="$(jq -r '.error_rate' <<<"$eval_json")"

        if [ "$(jq -r '.passed' <<<"$eval_json")" = "true" ]; then
          SLO_STATUS="pass"
          return 0
        fi

        local live_ok rate_ok count_ok
        live_ok="$(jq -r '.liveness_ok' <<<"$eval_json")"
        rate_ok="$(jq -r '.rate_ok' <<<"$eval_json")"
        count_ok="$(jq -r '.count_ok' <<<"$eval_json")"
        if [ "$live_ok" != "true" ]; then
          SLO_REASON="honeycomb liveness check failed (events=${SLO_TOTAL_EVENTS})"
        elif [ "$rate_ok" != "true" ]; then
          SLO_REASON="error rate ${SLO_ERROR_RATE} exceeded budget ${CANARY_MAX_ERROR_RATE} (${SLO_ERROR_COUNT}/${SLO_TOTAL_EVENTS})"
        elif [ "$count_ok" != "true" ]; then
          SLO_REASON="error count ${SLO_ERROR_COUNT} exceeded max ${CANARY_MAX_ERROR_COUNT}"
        else
          SLO_REASON="honeycomb SLO breach"
        fi
        SLO_STATUS="fail"
        # Deterministic SLO breach: do not retry, roll back immediately.
        return 1
      fi
    fi

    SLO_REASON="honeycomb query failed"
    if [ "$attempt" -lt "$CANARY_SLO_ATTEMPTS" ] && [ "$CANARY_SLO_RETRY_S" -gt 0 ]; then
      sleep "$CANARY_SLO_RETRY_S"
    fi
    attempt=$((attempt + 1))
  done

  SLO_STATUS="query_error"
  return 1
}

record_stage() {
  local pct="$1" deploy_st="$2" smoke_st="$3" slo_st="$4" stage_st="$5" reason="${6:-}"
  local sj
  sj="$(jq -n \
    --argjson percentage "$pct" \
    --arg deploy "$deploy_st" \
    --arg smoke "$smoke_st" \
    --arg slo "$slo_st" \
    --arg status "$stage_st" \
    --argjson error_count "${SLO_ERROR_COUNT:-0}" \
    --argjson total_events "${SLO_TOTAL_EVENTS:-0}" \
    --argjson error_rate "${SLO_ERROR_RATE:-0}" \
    --arg reason "$reason" \
    '{
      percentage: $percentage,
      deploy: $deploy,
      smoke: $smoke,
      slo: $slo,
      status: $status,
      error_count: $error_count,
      total_events: $total_events,
      error_rate: $error_rate,
      reason: (if $reason == "" then null else $reason end)
    }')"
  append_stage "$sj"
}

# --- Progressive stage loop --------------------------------------------------
ACTIVE_STAGES=("${STAGES[@]}")
if [ -z "$PREV_VERSION_ID" ]; then
  ACTIVE_STAGES=(100)
fi

for pct in "${ACTIVE_STAGES[@]}"; do
  SMOKE_STATUS="skipped"
  SLO_STATUS="skipped"
  SLO_ERROR_COUNT=0
  SLO_TOTAL_EVENTS=0
  SLO_ERROR_RATE="0"
  SLO_REASON=""

  local_args=()
  if [ "$pct" -eq 100 ]; then
    local_args=("${NEW_VERSION_ID}@100%")
  else
    prev_pct_share=$((100 - pct))
    local_args=("${PREV_VERSION_ID}@${prev_pct_share}%" "${NEW_VERSION_ID}@${pct}%")
  fi

  log "canary: deploying stage ${pct}% (${local_args[*]})"
  STAGE_OUT="$WORK_TMP/deploy-${pct}.out"
  if ! run_wrangler versions deploy "${local_args[@]}" --yes \
      --message "canary ${SHORT_SHA} stage ${pct}%" >"$STAGE_OUT" 2>&1; then
    cat "$STAGE_OUT" >&2
    record_stage "$pct" "fail" "skipped" "skipped" "fail" "wrangler versions deploy failed"
    if [ "$TRAFFIC_SHIFTED" = "true" ]; then
      rollback "$pct" "wrangler versions deploy failed at stage ${pct}%"
    fi
    FAILED_STAGE="$pct"
    FAILURE_REASON="initial wrangler versions deploy failed at stage ${pct}%"
    printf '::error::%s\n' "$FAILURE_REASON" >&2
    write_report "deploy_failed"
    exit 3
  fi
  cat "$STAGE_OUT" >&2
  TRAFFIC_SHIFTED=true

  if [ "$CANARY_SOAK_S" -gt 0 ]; then
    log "canary: soaking ${CANARY_SOAK_S}s at stage ${pct}%"
    sleep "$CANARY_SOAK_S"
  fi

  if ! check_smoke; then
    record_stage "$pct" "ok" "$SMOKE_STATUS" "skipped" "fail" "playwright smoke check failed"
    rollback "$pct" "playwright smoke check failed at stage ${pct}%"
  fi

  if ! check_slo; then
    record_stage "$pct" "ok" "$SMOKE_STATUS" "$SLO_STATUS" "fail" "${SLO_REASON:-honeycomb SLO failed}"
    rollback "$pct" "${SLO_REASON:-honeycomb SLO check failed} at stage ${pct}%"
  fi

  record_stage "$pct" "ok" "$SMOKE_STATUS" "$SLO_STATUS" "pass" ""
  log "canary: stage ${pct}% passed (smoke=${SMOKE_STATUS}, slo=${SLO_STATUS}, errors=${SLO_ERROR_COUNT}/${SLO_TOTAL_EVENTS})"
done

log "canary: promoted ${NEW_VERSION_ID} to 100%"
write_report "promoted"
exit 0
