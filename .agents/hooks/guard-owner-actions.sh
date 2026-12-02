#!/usr/bin/env bash
set -euo pipefail

if ! command -v jq >/dev/null 2>&1; then
  printf '{"decision":"ask","reason":"guard-owner-actions.sh could not parse hook input"}\n'
  exit 0
fi

payload="$(cat)"
if [[ -z "$payload" ]] || ! jq -e . >/dev/null 2>&1 <<<"$payload"; then
  printf '{"decision":"ask","reason":"guard-owner-actions.sh could not parse hook input"}\n'
  exit 0
fi

allow() {
  printf '{"decision":"allow"}\n'
  exit 0
}

deny() {
  jq -nc --arg r "$1" '{decision:"deny",reason:$r}'
  exit 0
}

ask() {
  jq -nc --arg r "$1" '{decision:"ask",reason:$r}'
  exit 0
}

force_ask() {
  jq -nc --arg r "$1" '{decision:"force_ask",reason:$r}'
  exit 0
}

tool="$(jq -r '.toolCall.name // ""' <<<"$payload" 2>/dev/null || true)"

case "$tool" in
  read_file)
    path="$(jq -r '.toolCall.args.Path // ""' <<<"$payload")"
    base="${path##*/}"
    re_env_file='^\.env($|\.)'
    re_pem_file='\.pem$'
    if [[ "$base" =~ $re_env_file ]] || [[ "$base" =~ $re_pem_file ]]; then
      deny "Blocked by .agents/hooks.json: reading .env or .pem secret files is forbidden."
    fi
    allow
    ;;
  run_command)
    cmd="$(jq -r '.toolCall.args.CommandLine // ""' <<<"$payload")"
    bypass="$(jq -r '.toolCall.args.BypassSandbox // false' <<<"$payload")"
    NL=$'\n'

    # Hard deny: reading or sourcing .env / .pem secret files
    re_env_cmd='(^|[[:space:];&|(])(cat|head|tail|less|more|sed|awk|grep|rg|bat|source|\.)[[:space:]<]+([^;&|'"$NL"']*[[:space:]/'"'"'"<])?\.env(\.[A-Za-z0-9_.-]+)?([[:space:]"'"'"';&|)]|$)'
    re_pem_cmd='(^|[[:space:];&|(])(cat|head|tail|less|more|sed|awk|grep|rg|bat)[[:space:]<]+[^;&|'"$NL"']*\.pem([[:space:]"'"'"';&|)]|$)'
    if [[ "$cmd" =~ $re_env_cmd ]] || [[ "$cmd" =~ $re_pem_cmd ]]; then
      deny "Blocked by .agents/hooks.json: reading or sourcing .env or .pem secret files is forbidden."
    fi

    # Force ask: owner-only actions at command position (or control-plane admin endpoints)
    cmd_pos='(^|[;|&('"$NL"'])[[:space:]]*([A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*[[:space:]]+)*'
    end_tok='([[:space:];&|)]|$)'

    re_git="${cmd_pos}git[[:space:]]+(commit|push)${end_tok}"
    re_gh="${cmd_pos}gh[[:space:]]+(workflow[[:space:]]+run|secret[[:space:]]+set|pr[[:space:]]+(create|merge))${end_tok}"
    re_apply="${cmd_pos}((bash|sh)[[:space:]]+)?(\./)?scripts/apply-proposal\.sh${end_tok}"
    re_wrangler="${cmd_pos}(npx[[:space:]]+)?wrangler[[:space:]]+deploy${end_tok}"
    re_honeycomb="${cmd_pos}((bash|sh)[[:space:]]+)?(\./)?scripts/honeycomb-board\.sh${end_tok}"
    re_dry_run='(^|[[:space:]])--dry-run([[:space:];&|)]|$)'
    re_admin='/admin/(pause|resume)([[:space:]"'"'"'?&#/;\)]|$)'

    if [[ "$cmd" =~ $re_git ]]; then
      force_ask "Owner-only action requires explicit approval: git commit / git push."
    fi
    if [[ "$cmd" =~ $re_gh ]]; then
      force_ask "Owner-only action requires explicit approval: gh workflow run / secret set / pr create / pr merge."
    fi
    if [[ "$cmd" =~ $re_apply ]]; then
      force_ask "Owner-only action requires explicit approval: scripts/apply-proposal.sh."
    fi
    if [[ "$cmd" =~ $re_wrangler ]] && [[ ! "$cmd" =~ $re_dry_run ]]; then
      force_ask "Owner-only action requires explicit approval: wrangler deploy without --dry-run."
    fi
    if [[ "$cmd" =~ $re_honeycomb ]] && [[ ! "$cmd" =~ $re_dry_run ]]; then
      force_ask "Owner-only action requires explicit approval: scripts/honeycomb-board.sh without --dry-run."
    fi
    if [[ "$cmd" =~ $re_admin ]]; then
      force_ask "Owner-only action requires explicit approval: control-plane /admin/pause or /admin/resume."
    fi

    # Allowlist strictly read-only single gh commands (used by plan-issue) even with BypassSandbox=true.
    # Reject any shell metacharacters so chained, redirected, or substituted commands cannot match.
    re_shell_meta='[;&|<>()$`'"$NL"']'
    re_gh_readonly='^[[:space:]]*gh[[:space:]]+(issue[[:space:]]+(list|view)|pr[[:space:]]+(list|view))([[:space:]]|$)'
    if [[ "$bypass" == "true" ]]; then
      if [[ ! "$cmd" =~ $re_shell_meta ]] && [[ "$cmd" =~ $re_gh_readonly ]]; then
        allow
      fi
      ask "Command requests BypassSandbox=true."
    fi

    allow
    ;;
  *)
    allow
    ;;
esac
