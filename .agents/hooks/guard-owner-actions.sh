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

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
FACTORY_REPO="$(jq -r '"\(.factory.owner)/\(.factory.repo)"' "$REPO_ROOT/factory.config.json" 2>/dev/null || true)"
tool="$(jq -r '.toolCall.name // ""' <<<"$payload" 2>/dev/null || true)"
cwd="$(jq -r '.cwd // ""' <<<"$payload" 2>/dev/null || true)"
cwd="${cwd%/}"

in_repo_cwd() {
  [[ -n "$cwd" && ( "$cwd" == "$REPO_ROOT" || "$cwd" == "$REPO_ROOT/"* ) ]]
}

gh_repo_arg_ok() {
  local s="$1" target="$2"
  local -a toks=()
  local cur="" q="" ch i n=${#s}
  for ((i = 0; i < n; i++)); do
    ch="${s:i:1}"
    if [[ -n "$q" ]]; then
      if [[ "$ch" == "$q" ]]; then
        q=""
      else
        cur+="$ch"
      fi
    elif [[ "$ch" == "'" || "$ch" == '"' ]]; then
      q="$ch"
    elif [[ "$ch" =~ [[:space:]] ]]; then
      if [[ -n "$cur" ]]; then
        toks+=("$cur")
        cur=""
      fi
    else
      cur+="$ch"
    fi
  done
  [[ -n "$q" ]] && return 1
  if [[ -n "$cur" ]]; then
    toks+=("$cur")
  fi
  local found=0 val="" expect_val=0 t
  for t in "${toks[@]}"; do
    if [[ "$expect_val" -eq 1 ]]; then
      val="$t"
      expect_val=0
      continue
    fi
    case "$t" in
      -R|--repo)
        found=$((found + 1))
        expect_val=1
        ;;
      -R=*|--repo=*)
        found=$((found + 1))
        val="${t#*=}"
        ;;
      -R*)
        found=$((found + 1))
        val="${t#-R}"
        ;;
    esac
  done
  [[ "$expect_val" -eq 1 ]] && return 1
  if [[ "$found" -eq 0 ]]; then
    in_repo_cwd
    return $?
  fi
  [[ "$found" -eq 1 && -n "$target" && "$val" == "$target" ]]
}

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

    # Always force_ask before any allowlist: secrets, target apply, live deploys, live boards, admin pause/resume
    cmd_pos='(^|[;|&('"$NL"'])[[:space:]]*([A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*[[:space:]]+)*'
    end_tok='([[:space:];&|)]|$)'

    re_gh_secret="${cmd_pos}gh[[:space:]]+secret${end_tok}"
    re_apply="${cmd_pos}((bash|sh)[[:space:]]+)?(\./)?scripts/apply-proposal\.sh${end_tok}"
    re_wrangler="${cmd_pos}(npx[[:space:]]+)?wrangler[[:space:]]+deploy${end_tok}"
    re_honeycomb="${cmd_pos}((bash|sh)[[:space:]]+)?(\./)?scripts/honeycomb-board\.sh${end_tok}"
    re_dry_run='(^|[[:space:]])--dry-run([[:space:];&|)]|$)'
    re_admin='/admin/(pause|resume)([[:space:]"'"'"'?&#/;\)]|$)'

    if [[ "$cmd" =~ $re_gh_secret ]]; then
      force_ask "Owner-only action requires explicit approval: gh secret."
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

    # Allowlist single, non-chained git and gh commands scoped to this software-factory repo,
    # plus strictly read-only gh issue/pr list|view on any repo (e.g. target repo for plan-issue).
    re_shell_meta='[;&|<>()$`'"$NL"']'
    if [[ ! "$cmd" =~ $re_shell_meta ]]; then
      re_git_repo='^[[:space:]]*git[[:space:]]+(status|diff|log|show|branch|add|commit|push|fetch|pull|checkout|switch|restore|stash|rev-parse|ls-files)([[:space:]]|$)'
      re_git_push='^[[:space:]]*git[[:space:]]+push([[:space:]]|$)'
      re_git_push_bad='(^|[[:space:]])(-f|--force|--force-with-lease|--mirror|--delete)([[:space:]]|$)|https?://|ssh://|git@'
      if in_repo_cwd && [[ "$cmd" =~ $re_git_repo ]]; then
        if [[ ! "$cmd" =~ $re_git_push ]] || [[ ! "$cmd" =~ $re_git_push_bad ]]; then
          allow
        fi
      fi

      re_gh_repo='^[[:space:]]*gh[[:space:]]+(issue[[:space:]]+(list|view|comment|create|edit|close|reopen)|pr[[:space:]]+(list|view|comment|create|merge|checks|diff|status)|run[[:space:]]+(list|view|watch|download)|workflow[[:space:]]+(list|view|run))([[:space:]]|$)'
      if [[ "$cmd" =~ $re_gh_repo ]] && gh_repo_arg_ok "$cmd" "$FACTORY_REPO"; then
        allow
      fi

      re_gh_readonly='^[[:space:]]*gh[[:space:]]+(issue[[:space:]]+(list|view)|pr[[:space:]]+(list|view))([[:space:]]|$)'
      if [[ "$cmd" =~ $re_gh_readonly ]]; then
        allow
      fi
    fi

    # Remaining owner-only actions (other repos, git -C, force pushes, chained commands)
    re_git="${cmd_pos}git[[:space:]]+([^;&|${NL}]*[[:space:]])?(commit|push)${end_tok}"
    re_gh="${cmd_pos}gh[[:space:]]+(workflow[[:space:]]+run|secret[[:space:]]+set|pr[[:space:]]+(create|merge))${end_tok}"
    if [[ "$cmd" =~ $re_git ]]; then
      force_ask "Owner-only action requires explicit approval: git commit / git push."
    fi
    if [[ "$cmd" =~ $re_gh ]]; then
      force_ask "Owner-only action requires explicit approval: gh workflow run / secret set / pr create / pr merge."
    fi

    if [[ "$bypass" == "true" ]]; then
      ask "Command requests BypassSandbox=true."
    fi

    allow
    ;;
  *)
    allow
    ;;
esac
