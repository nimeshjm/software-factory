#!/usr/bin/env bash
# check-config-sync.sh: asserts that values duplicated outside factory.config.json stay in sync with it.
#  1. control-plane/wrangler.jsonc vars: TARGET_REPO, FACTORY_REPO, TARGET_DEFAULT_BRANCH, FACTORY_REF,
#     DAILY_MODEL_CALLS, MAX_OPEN_FACTORY_PRS, DAILY_PAID_CAP_USD and RUN_PAID_CAP_USD (billing; "0" when billing is off).
#  2. control-plane/src/config.ts AGENT_SPECS maxModelCalls / timeoutMinutes per agent equal the config
#     (agents with phase_overrides: sum over their `phases`, not `extra_phases`; an extra phase must fit the sum).
#  3. The inline timeout-minutes map in .github/workflows/agent-run.yml: for every agent,
#     map[agent] >= timeout_minutes + 5 (headroom for checkout, install and apply steps), and the map has
#     exactly the agents in the config. The map is a ceiling, not an equality, because the verifier also waits
#     for a deploy (up to 10 minutes) outside the model budget.
#  4. control-plane/src/webhook-registry.generated.ts matches webhooks/*.yaml via scripts/sync-webhooks.py --check.
# Exit 1 with a readable list of mismatches.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG="${CONFIG:-$ROOT/factory.config.json}"
WRANGLER="$ROOT/control-plane/wrangler.jsonc"
CONFIG_TS="$ROOT/control-plane/src/config.ts"
WORKFLOW="$ROOT/.github/workflows/agent-run.yml"
HEADROOM=5
fail=0
bad() { printf 'MISMATCH: %s\n' "$*" >&2; fail=1; }

# --- 1. wrangler vars (strip // comments, then pull "KEY": "value")
wvar() { sed 's://.*$::' "$WRANGLER" | sed -nE 's/.*"'"$1"'"[[:space:]]*:[[:space:]]*"([^"]*)".*/\1/p' | head -n1; }
check_var() { # <var> <expected>
  local got; got="$(wvar "$1")"
  if [ "$got" != "$2" ]; then bad "wrangler.jsonc var $1: got '${got:-<missing>}', config says '$2'"; fi
}
check_var TARGET_REPO "$(jq -r '"\(.target.owner)/\(.target.repo)"' "$CONFIG")"
check_var FACTORY_REPO "$(jq -r '"\(.factory.owner)/\(.factory.repo)"' "$CONFIG")"
check_var TARGET_DEFAULT_BRANCH "$(jq -r '.target.default_branch' "$CONFIG")"
check_var FACTORY_REF "$(jq -r '.factory.ref' "$CONFIG")"
check_var DAILY_MODEL_CALLS "$(jq -r '.quota.daily_model_calls' "$CONFIG")"
check_var MAX_OPEN_FACTORY_PRS "$(jq -r '.quota.max_open_factory_prs' "$CONFIG")"
check_var DAILY_PAID_CAP_USD "$(jq -r 'if .billing.enabled then .billing.daily_paid_cap_usd else 0 end | tostring' "$CONFIG")"
check_var RUN_PAID_CAP_USD "$(jq -r 'if .billing.enabled then .billing.run_paid_cap_usd else 0 end | tostring' "$CONFIG")"

# --- expected per-agent budgets from the config: "<agent> <calls> <minutes>"
# Sums run over `.phases` only (the default sequence); a phase without an override uses the agent-level value.
expected="$(jq -r '.agents | to_entries[] | .key as $k | .value as $v
  | (if $v.phase_overrides then ([$v.phases[] | ($v.phase_overrides[.].max_model_calls // $v.max_model_calls // 0)] | add) else $v.max_model_calls end) as $c
  | (if $v.phase_overrides then ([$v.phases[] | ($v.phase_overrides[.].timeout_minutes // $v.timeout_minutes // 0)] | add) else $v.timeout_minutes end) as $t
  | "\($k) \($c) \($t)"' "$CONFIG")"

# An extra phase (dispatched explicitly, never in the default sequence) must fit inside the agent's budget.
while read -r agent calls mins; do
  while read -r xp xc xt; do
    [ -n "$xp" ] || continue
    if [ "$xc" -gt "$calls" ] || [ "$xt" -gt "$mins" ]; then
      bad "$agent extra phase $xp exceeds the agent budget ($xc calls / $xt minutes > $calls / $mins)"
    fi
  done < <(jq -r --arg a "$agent" '.agents[$a] as $v | ($v.extra_phases // [])[]
    | "\(.) \($v.phase_overrides[.].max_model_calls // $v.max_model_calls // 0) \($v.phase_overrides[.].timeout_minutes // $v.timeout_minutes // 0)"' "$CONFIG")
done <<<"$expected"

# --- 2. control-plane AGENT_SPECS. Lines look like: builder: { maxModelCalls: 25 + 15 + 60, timeoutMinutes: 10 + 10 + 40 },
ts_sum() { tr -d ' ' <<<"$1" | awk -F+ '{s=0; for (i=1;i<=NF;i++) s+=$i; print s}'; }
while read -r agent calls mins; do
  line="$(sed -n '/AGENT_SPECS/,/^};/p' "$CONFIG_TS" | grep -E "^[[:space:]]*\"?$agent\"?:" | head -n1 || true)"
  if [ -z "$line" ]; then bad "config.ts AGENT_SPECS has no entry for $agent"; continue; fi
  c="$(sed -nE 's/.*maxModelCalls:[[:space:]]*([0-9 +]+),.*/\1/p' <<<"$line")"
  t="$(sed -nE 's/.*timeoutMinutes:[[:space:]]*([0-9 +]+)[[:space:]]*\}.*/\1/p' <<<"$line")"
  [ -n "$c" ] && [ -n "$t" ] || { bad "config.ts AGENT_SPECS entry for $agent could not be parsed: $line"; continue; }
  gc="$(ts_sum "$c")"; gt="$(ts_sum "$t")"
  if [ "$gc" != "$calls" ]; then bad "config.ts $agent maxModelCalls: got $gc, config says $calls"; fi
  if [ "$gt" != "$mins" ]; then bad "config.ts $agent timeoutMinutes: got $gt, config says $mins"; fi
done <<<"$expected"
# no extra agents in config.ts
ts_agents="$(sed -n '/AGENT_SPECS/,/^};/p' "$CONFIG_TS" | sed -nE 's/^[[:space:]]*"?([a-z-]+)"?:[[:space:]]*\{.*maxModelCalls.*/\1/p' | sort)"
cfg_agents="$(jq -r '.agents | keys[]' "$CONFIG" | sort)"
if [ "$ts_agents" != "$cfg_agents" ]; then bad "agent set differs between config.ts and factory.config.json:"$'\n'"$(diff <(echo "$ts_agents") <(echo "$cfg_agents") || true)"; fi

# --- 3. workflow timeout map
map="$(sed -nE "s/.*timeout-minutes:.*fromJSON\('(\{[^']*\})'\).*/\1/p" "$WORKFLOW" | head -n1)"
if [ -z "$map" ] || ! jq -e . >/dev/null 2>&1 <<<"$map"; then
  bad "agent-run.yml: could not find the inline timeout-minutes fromJSON map"
else
  while read -r agent _ mins; do
    got="$(jq -r --arg a "$agent" '.[$a] // empty' <<<"$map")"
    need=$((mins + HEADROOM))
    if [ -z "$got" ]; then bad "agent-run.yml timeout map has no entry for $agent (need >= $need)"
    elif [ "$got" -lt "$need" ]; then bad "agent-run.yml timeout for $agent: $got < timeout_minutes ($mins) + $HEADROOM"; fi
  done <<<"$expected"
  extra="$(jq -r --argjson cfg "$(jq -c '.agents | keys' "$CONFIG")" 'keys - $cfg | .[]' <<<"$map")"
  if [ -n "$extra" ]; then bad "agent-run.yml timeout map has agents not in config: $extra"; fi
fi

# --- 4. webhook registry sync
if ! python3 "$ROOT/scripts/sync-webhooks.py" --check; then
  bad "webhook-registry.generated.ts out of sync with webhooks/*.yaml"
fi

if [ "$fail" -ne 0 ]; then echo "config sync check FAILED" >&2; exit 1; fi
echo "config sync OK"
