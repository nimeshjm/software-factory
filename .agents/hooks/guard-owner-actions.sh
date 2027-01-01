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

# Fail-closed allowlist for any command mentioning canary-rollout.sh, honeycomb-board.sh, or wrangler.
# Returns 0 and sets OWNER_GUARD_REASON when force_ask is required, else returns 1.
check_owner_deploy_guard() {
  local cmd="$1"
  local re_target='canary-rollout\.sh|honeycomb-board\.sh|(^|[^A-Za-z0-9_.-])wrangler([^A-Za-z0-9_.-]|@|$)'
  if ! [[ "$cmd" =~ $re_target ]]; then
    return 1
  fi

  # Reject quotes, escapes, substitutions, redirections, pipes, parens, newlines, $, and non-&& ampersands.
  local re_complex="['\"\\\\\`<>()|\$"$'\r\n'"]"
  local no_and_and="${cmd//&&/;}"
  if [[ "$cmd" =~ $re_complex ]] || [[ "$no_and_and" == *"&"* ]]; then
    OWNER_GUARD_REASON="Owner-only action requires explicit approval: complex shell expression referencing wrangler/canary-rollout.sh/honeycomb-board.sh."
    return 0
  fi

  local -a segs=()
  local -a toks=()
  local -a rem=()
  local seg="" idx=0 count=0 t="" j=0 rlen=0 all_ok=0 has_dr=0 p=0
  local re_env='^(XDG_CONFIG_HOME|NO_COLOR|FORCE_COLOR|CI|TERM|TZ|LANG|LC_[A-Z_]+)=[^[:space:]]*$'
  local re_canary_bin='^(\./)?scripts/canary-rollout\.sh$'
  local re_board_bin='^(\./)?scripts/honeycomb-board\.sh$'
  local re_spec='^[0-9a-fA-F-]+@[0-9]+%?$'
  local re_word='^[a-z][a-z0-9-]*$'
  local re_safe_util='^(shellcheck|chmod|ls|wc|head|tail|cat|pytest)$'
  local re_git_ro='^(status|diff|log|show|add|restore|ls-files)$'

  IFS=';' read -r -a segs <<<"$no_and_and"
  for seg in "${segs[@]}"; do
    [ -n "${seg//[[:space:]]/}" ] || continue
    if ! [[ "$seg" =~ $re_target ]]; then
      continue
    fi
    read -r -a toks <<<"$seg"
    count=${#toks[@]}
    idx=0
    while [ "$idx" -lt "$count" ] && [[ "${toks[$idx]}" =~ $re_env ]]; do
      idx=$((idx + 1))
    done
    if [ "$idx" -ge "$count" ]; then
      OWNER_GUARD_REASON="Owner-only action requires explicit approval: ${seg}."
      return 0
    fi
    t="${toks[$idx]}"

    # 1. Non-executing file/lint/test utilities referencing the script path
    if [[ "$t" =~ $re_safe_util ]]; then
      continue
    fi
    if [ "$t" = "rg" ] || [ "$t" = "grep" ]; then
      all_ok=1
      for ((j = idx + 1; j < count; j++)); do
        if [[ "${toks[$j]}" == --pre || "${toks[$j]}" == --pre=* || "${toks[$j]}" == --hostname-bin || "${toks[$j]}" == --hostname-bin=* ]]; then
          all_ok=0
          break
        fi
      done
      [ "$all_ok" -eq 1 ] && continue
      OWNER_GUARD_REASON="Owner-only action requires explicit approval: ${seg}."
      return 0
    fi

    # 2. Safe git subcommands (no git -c ... overrides)
    if [ "$t" = "git" ] && [ $((idx + 1)) -lt "$count" ] && [[ "${toks[$((idx + 1))]}" =~ $re_git_ro ]]; then
      continue
    fi

    # 3. canary-rollout.sh --dry-run / --help / -h (exact 2 tokens)
    if [[ "$t" =~ $re_canary_bin ]]; then
      if [ $((count - idx)) -eq 2 ]; then
        case "${toks[$((idx + 1))]}" in
          --dry-run|-h|--help) continue ;;
        esac
      fi
      OWNER_GUARD_REASON="Owner-only action requires explicit approval: scripts/canary-rollout.sh without --dry-run."
      return 0
    fi

    # 4. honeycomb-board.sh with --dry-run (only --dry-run / --triggers allowed)
    if [[ "$t" =~ $re_board_bin ]]; then
      has_dr=0
      all_ok=1
      for ((j = idx + 1; j < count; j++)); do
        case "${toks[$j]}" in
          --dry-run) has_dr=1 ;;
          --triggers) ;;
          *) all_ok=0; break ;;
        esac
      done
      if [ "$all_ok" -eq 1 ] && [ "$has_dr" -eq 1 ]; then
        continue
      fi
      OWNER_GUARD_REASON="Owner-only action requires explicit approval: scripts/honeycomb-board.sh without --dry-run."
      return 0
    fi

    # 5. wrangler (optional: npx [--no-install]) read-only info or exact --dry-run shapes
    if [ "$t" = "npx" ]; then
      idx=$((idx + 1))
      if [ "$idx" -lt "$count" ] && [ "${toks[$idx]}" = "--no-install" ]; then
        idx=$((idx + 1))
      fi
      if [ "$idx" -ge "$count" ]; then
        OWNER_GUARD_REASON="Owner-only action requires explicit approval: wrangler deploy/versions without --dry-run."
        return 0
      fi
      t="${toks[$idx]}"
    fi

    if [ "$t" = "wrangler" ]; then
      rem=()
      for ((j = idx + 1; j < count; j++)); do
        rem+=("${toks[$j]}")
      done
      rlen=${#rem[@]}
      if [ "$rlen" -eq 1 ]; then
        case "${rem[0]}" in
          --version|-v|--help|-h) continue ;;
        esac
      fi
      if [ "$rlen" -ge 1 ] && { [ "${rem[$((rlen - 1))]}" = "--help" ] || [ "${rem[$((rlen - 1))]}" = "-h" ]; }; then
        all_ok=1
        for ((j = 0; j < rlen - 1; j++)); do
          if ! [[ "${rem[$j]}" =~ $re_word ]]; then
            all_ok=0
            break
          fi
        done
        [ "$all_ok" -eq 1 ] && continue
      fi

      p=0
      if [ "$rlen" -ge 2 ] && { [ "${rem[0]}" = "-c" ] || [ "${rem[0]}" = "--config" ]; } && [[ "${rem[1]}" != -* ]]; then
        p=2
      fi
      if [ $((rlen - p)) -eq 2 ] && [ "${rem[$p]}" = "deploy" ] && [ "${rem[$((p + 1))]}" = "--dry-run" ]; then
        continue
      fi
      if [ $((rlen - p)) -eq 3 ] && [ "${rem[$p]}" = "versions" ] && [ "${rem[$((p + 1))]}" = "upload" ] && [ "${rem[$((p + 2))]}" = "--dry-run" ]; then
        continue
      fi
      if [ $((rlen - p)) -ge 4 ] && [ "${rem[$p]}" = "versions" ] && [ "${rem[$((p + 1))]}" = "deploy" ] && [ "${rem[$((rlen - 1))]}" = "--dry-run" ]; then
        all_ok=1
        for ((j = p + 2; j < rlen - 1; j++)); do
          if ! [[ "${rem[$j]}" =~ $re_spec ]]; then
            all_ok=0
            break
          fi
        done
        [ "$all_ok" -eq 1 ] && continue
      fi
    fi

    OWNER_GUARD_REASON="Owner-only action requires explicit approval: ${seg}."
    return 0
  done

  return 1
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
    re_admin='/admin/(pause|resume)([[:space:]"'"'"'?&#/;\)]|$)'

    if [[ "$cmd" =~ $re_gh_secret ]]; then
      force_ask "Owner-only action requires explicit approval: gh secret."
    fi
    if [[ "$cmd" =~ $re_apply ]]; then
      force_ask "Owner-only action requires explicit approval: scripts/apply-proposal.sh."
    fi
    OWNER_GUARD_REASON=""
    if check_owner_deploy_guard "$cmd"; then
      force_ask "$OWNER_GUARD_REASON"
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
