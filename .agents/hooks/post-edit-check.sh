#!/usr/bin/env bash
set -euo pipefail

if ! command -v jq >/dev/null 2>&1; then
  printf '{}\n'
  exit 0
fi

payload="$(cat)"
if [[ -z "$payload" ]] || ! jq -e . >/dev/null 2>&1 <<<"$payload"; then
  printf '{}\n'
  exit 0
fi

err="$(jq -r '.error // ""' <<<"$payload" 2>/dev/null || true)"
if [[ -n "$err" ]]; then
  printf '{}\n'
  exit 0
fi

ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel 2>/dev/null || (cd "$(dirname "$0")/../.." && pwd))"
path="$(jq -r '.toolCall.args.Path // ""' <<<"$payload" 2>/dev/null || true)"
rel="${path#"$ROOT/"}"

if [[ -z "$path" ]] || [[ ! -f "$ROOT/$rel" ]]; then
  printf '{}\n'
  exit 0
fi

check_out=""
rc=0

case "$rel" in
  factory.config.json|control-plane/wrangler.jsonc|control-plane/src/config.ts|.github/workflows/agent-run.yml)
    if [[ -x "$ROOT/scripts/check-config-sync.sh" ]]; then
      check_out="$("$ROOT/scripts/check-config-sync.sh" 2>&1)" || rc=$?
    fi
    ;;
  scripts/*.sh|.agents/hooks/*.sh|.agents/skills/factory-audit/scripts/collect.sh)
    if command -v shellcheck >/dev/null 2>&1; then
      check_out="$(shellcheck -x "$ROOT/$rel" 2>&1)" || rc=$?
    fi
    ;;
  .agents/hooks.json|.agents/plugins/*/*.json)
    check_out="$(jq empty "$ROOT/$rel" 2>&1)" || rc=$?
    ;;
  *)
    printf '{}\n'
    exit 0
    ;;
esac

if [[ "$rc" -ne 0 ]]; then
  out="${check_out:0:2000}"
  jq -nc --arg rel "$rel" --arg out "$out" \
    '{overwriteResult: ("File saved, but post-edit hook check failed for " + $rel + ":\n\n" + $out)}'
  exit 0
fi

printf '{}\n'
exit 0
