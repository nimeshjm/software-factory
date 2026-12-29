#!/usr/bin/env bash
# gather-inputs.sh <mode>: writes inputs/* for the harness. Runs with the App token (GH_TOKEN).
# Modes: json (issue/issues/pr/prs/factory/run json), phases (resolve phases, emit to GITHUB_OUTPUT),
#        context (copy profile.context_files and optional skills from the target default branch),
#        verify (deploy.json + smoke.json),
#        security (security.json: code scanning, Dependabot and secret scanning alerts; security-triage only),
#        webhook (webhook.json: generic webhook payload from control plane; incident-responder only).
set -euo pipefail
# shellcheck source=lib.sh source-path=SCRIPTDIR
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

MODE="${1:-json}"
AGENT="${AGENT:?AGENT required}"
RUN_ID="${RUN_ID:-local}"
PHASE="${PHASE:-}"
ISSUE="${ISSUE:-}"
PR="${PR:-}"
DRY_RUN="${DRY_RUN:-false}"
TRIGGER="${TRIGGER:-${GITHUB_EVENT_NAME:-workflow_dispatch}}"
mkdir -p "$INPUTS_DIR" "$OUT_DIR"

emit_output() { if [ -n "${GITHUB_OUTPUT:-}" ]; then printf '%s=%s\n' "$1" "$2" >>"$GITHUB_OUTPUT"; fi; }

# write_issue_json <number>: inputs/issue.json for one issue (REST, not `gh issue view --json`: the CLI does
# not expose authorAssociation for issues).
write_issue_json() {
  jq -n --slurpfile issue <(gh api "repos/$TARGET_REPO/issues/$1") \
        --slurpfile comments <(gh api --paginate "repos/$TARGET_REPO/issues/$1/comments" | jq -s 'add // []') \
    '$issue[0] | {number, title, body: (.body // ""), state: (.state | ascii_upcase), createdAt: .created_at,
       author: {login: (.user.login // "ghost")}, authorAssociation: .author_association,
       labels: [.labels[].name],
       comments: [$comments[0][] | {author: (.user.login // "ghost"), authorAssociation: .author_association,
                                     body: (.body // ""), createdAt: .created_at}]}' \
    >"$INPUTS_DIR/issue.json"
}

mode_json() {
  local main_sha commit_sha parsed raw linked
  main_sha="$(gh api "repos/$TARGET_REPO/commits/$DEFAULT_BRANCH" --jq .sha)"
  commit_sha="$main_sha"

  if [ -n "$ISSUE" ]; then write_issue_json "$ISSUE"; fi

  # The issues endpoint also returns PRs; drop those. Cap at 200 like the old --limit.
  gh api --paginate "repos/$TARGET_REPO/issues?state=open&per_page=100" | jq -s 'add // []' \
    | jq '[.[] | select(.pull_request == null)
           | {number, title, labels: [.labels[].name], state: (.state | ascii_upcase), authorAssociation: .author_association,
              body_excerpt: ((.body // "") | .[0:500])}] | .[0:200]' \
    >"$INPUTS_DIR/issues.json"

  gh pr list --repo "$TARGET_REPO" --state open --limit 100 \
    --json number,title,author,labels,headRefName,createdAt \
    | jq "$JQ_NORM"'[.[] | {number, title, author: (.author | normauthor), labels: [.labels[].name], headRefName, createdAt}]' \
    >"$INPUTS_DIR/prs.json"

  if [ -n "$PR" ]; then
    fetch_pr_json "$PR" >"$INPUTS_DIR/pr.json"
    # A PR-only run (reviewer) still gets the linked issue, so the review can check its acceptance criteria.
    if [ -z "$ISSUE" ]; then
      linked="$(jq -r '(.body // "") | capture("(?i)(closes|fixes|resolves) #(?<n>[0-9]+)") | .n' "$INPUTS_DIR/pr.json" 2>/dev/null || true)"
      if [ -n "$linked" ]; then write_issue_json "$linked" || warn "linked issue #$linked could not be gathered"; fi
    fi
    raw="$(gh pr view "$PR" --repo "$TARGET_REPO" --json mergeCommit,headRefOid)"
    commit_sha="$(jq -r '.mergeCommit.oid // .headRefOid' <<<"$raw")"
  fi

  # The profile is read from the default branch only; the harness owns every default.
  parsed="$(gh api -H 'Accept: application/vnd.github.raw' "repos/$TARGET_REPO/contents/factory.yml?ref=$DEFAULT_BRANCH" 2>/dev/null)" \
    || die "factory.yml not found on $DEFAULT_BRANCH of $TARGET_REPO; the target needs a profile (see templates/target/factory.yml)"
  yq -o=json '.' <<<"$parsed" >"$INPUTS_DIR/factory.json" || die "factory.yml is not valid YAML"
  (cd "$FACTORY_ROOT" && uv run --frozen python -m factory.schemas validate-profile --file "$INPUTS_DIR/factory.json" --write) \
    || die "factory.yml failed profile validation"

  jq -n --arg run_id "$RUN_ID" --arg agent "$AGENT" --arg phase "$PHASE" --arg dry "$DRY_RUN" \
    --arg trigger "$TRIGGER" --arg repo "$TARGET_REPO" --arg issue "$ISSUE" --arg pr "$PR" --arg sha "$commit_sha" \
    '{run_id: $run_id, agent: $agent, phase: $phase, dry_run: ($dry == "true"), trigger: $trigger, target_repo: $repo,
      issue_number: (if $issue == "" then null else ($issue | tonumber) end),
      pr_number: (if $pr == "" then null else ($pr | tonumber) end), commit_sha: $sha}' \
    >"$INPUTS_DIR/run.json"
  emit_output commit_sha "$commit_sha"
}

mode_phases() {
  local allowed default phases plan max_plan_files
  default="$(jq -r --arg a "$AGENT" '.agents[$a].phases // empty | join(" ")' "$CONFIG")"
  [ -n "$default" ] || die "unknown agent: $AGENT"
  # An explicit PHASE may also name an extra phase (e.g. revise); the default sequence is .phases only.
  allowed="$(jq -r --arg a "$AGENT" '.agents[$a] | ((.phases // []) + (.extra_phases // [])) | join(" ")' "$CONFIG")"
  if [ -n "$PHASE" ]; then
    case " $allowed " in *" $PHASE "*) phases="$PHASE" ;; *) die "phase '$PHASE' not valid for $AGENT (allowed: $allowed)" ;; esac
  else
    phases="$default"
    case "$AGENT" in
      builder|bug-fixer)
        if [ -n "$ISSUE" ] && jq -e 'any(.labels[]; . == "plan:approved")' "$INPUTS_DIR/issue.json" >/dev/null; then
          plan="$(fetch_plan_comment "$ISSUE" || true)"
          max_plan_files=3
          if [ -f "$INPUTS_DIR/factory.json" ]; then
            max_plan_files="$(jq -r '.limits.max_plan_files // 3' "$INPUTS_DIR/factory.json" 2>/dev/null || echo 3)"
          fi
          if [ -n "$plan" ] && ! jq -e 'any(.labels[]; . == "spike")' "$INPUTS_DIR/issue.json" >/dev/null \
            && { plan_lists_no_files "$plan" || plan_exceeds_max_files "$plan" "$max_plan_files"; }; then
            # An approved plan with no files (#119, #120) or > max_plan_files files (exceeds size:S) must be
            # planned again, dropping plan:approved from this run's copy so the new plan is held if needed.
            jq '.labels |= map(select(. != "plan:approved"))' "$INPUTS_DIR/issue.json" >"$INPUTS_DIR/issue.json.tmp" \
              && mv "$INPUTS_DIR/issue.json.tmp" "$INPUTS_DIR/issue.json"
            if plan_lists_no_files "$plan"; then
              log "plan:approved but the approved plan lists no files: planning again"
            else
              log "plan:approved but the approved plan lists more than $max_plan_files files (exceeds size:S): planning again"
            fi
          elif [ -n "$plan" ]; then
            printf '%s\n' "$plan" | grep -v -e '^<!-- factory:plan' >"$OUT_DIR/plan.md" || true
            phases="implement"
            log "plan:approved with existing plan comment: running implement only"
          fi
        fi ;;
    esac
  fi
  if [ "$phases" = "implement" ] && [ -n "$PHASE" ] && [ ! -s "$OUT_DIR/plan.md" ] && [ -n "$ISSUE" ]; then
    plan="$(fetch_plan_comment "$ISSUE" || true)"
    printf '%s\n' "$plan" | grep -v -e '^<!-- factory:plan' >"$OUT_DIR/plan.md" || true
  fi
  log "phases: $phases"
  emit_output phases "$phases"
}

mode_context() {
  local ref="origin/$DEFAULT_BRANCH" pat f tree
  mkdir -p "$INPUTS_DIR/context"
  rm -f "$INPUTS_DIR/context/"*
  # Always from the default branch, never from a PR head. Patterns are globs from profile.context_files.
  tree="$(git -C "$WORK_DIR" ls-tree -r --name-only "$ref")"
  while IFS= read -r pat; do
    [ -n "$pat" ] || continue
    while IFS= read -r f; do
      # shellcheck disable=SC2254
      case "$f" in $pat) git -C "$WORK_DIR" show "$ref:$f" >"$INPUTS_DIR/context/$(basename "$f")" ;; *) ;; esac
    done <<<"$tree"
  done < <(jq -r '.context_files[]' "$INPUTS_DIR/factory.json")

  # Optional target runtime skills from the default branch: $INPUTS_DIR/skills/<slug>/SKILL.md (no basename flattening).
  rm -rf "$INPUTS_DIR/skills"
  local max_skills_chars total_chars=0 seen_paths="" base dir slug tmp_skill chars
  max_skills_chars="$(jq -r '.skills.max_skills_chars // 24000' "$INPUTS_DIR/factory.json")"
  tmp_skill="$(mktemp)"
  # shellcheck disable=SC2064
  trap "rm -f '$tmp_skill'" EXIT
  while IFS= read -r pat; do
    [ -n "$pat" ] || continue
    while IFS= read -r f; do
      [ -n "$f" ] || continue
      # shellcheck disable=SC2254
      case "$f" in
        $pat)
          base="${f##*/}"
          [ "$base" = "SKILL.md" ] || continue
          case "$f" in
            */*) dir="${f%/*}"; slug="${dir##*/}" ;;
            *) continue ;;
          esac
          if ! [[ "$slug" =~ ^[a-z0-9][a-z0-9-]{0,63}$ ]]; then
            warn "skipping target skill '$f': invalid slug '$slug'"
            continue
          fi
          if [ -n "$seen_paths" ] && grep -Fqx -- "$f" <<<"$seen_paths"; then
            continue
          fi
          seen_paths="${seen_paths:+$seen_paths$'\n'}$f"
          if [ -e "$INPUTS_DIR/skills/$slug/SKILL.md" ]; then
            warn "skipping target skill '$f': duplicate slug '$slug'"
            continue
          fi
          git -C "$WORK_DIR" show "$ref:$f" >"$tmp_skill"
          chars="$(wc -c <"$tmp_skill" | tr -d ' ')"
          if [ $((total_chars + chars)) -gt "$max_skills_chars" ]; then
            log "skipping target skill '$f': cumulative chars ($((total_chars + chars))) exceeds max_skills_chars ($max_skills_chars)"
            continue
          fi
          mkdir -p "$INPUTS_DIR/skills/$slug"
          cp "$tmp_skill" "$INPUTS_DIR/skills/$slug/SKILL.md"
          total_chars=$((total_chars + chars))
          ;;
        *) ;;
      esac
    done <<<"$tree"
  done < <(jq -r '(.skills.paths // [])[]' "$INPUTS_DIR/factory.json")
  rm -f "$tmp_skill"
  trap - EXIT
}

mode_verify() {
  local expected
  expected="$(jq -r '.commit_sha' "$INPUTS_DIR/run.json")"
  if [ "$(jq -r '.smoke.version == null' "$INPUTS_DIR/factory.json")" = "true" ]; then
    log "profile has no smoke.version; skipping deploy wait"
    jq -n '{skipped: true}' >"$INPUTS_DIR/deploy.json"
  else
    EXPECTED_SHA="$expected" "$SCRIPT_DIR/wait-for-deploy.sh"
  fi

  rm -f "$FACTORY_ROOT/smoke/playwright-report.json"
  if [ -z "${TARGET_BASE_URL:-}" ]; then
    warn "TARGET_BASE_URL unset; skipping smoke"
    jq -n '{passed: false, tests: [{name: "smoke", status: "skipped", error: "TARGET_BASE_URL not set"}]}' >"$INPUTS_DIR/smoke.json"
    return 0
  fi
  (cd "$FACTORY_ROOT/smoke" && FACTORY_PROFILE="$(cd "$FACTORY_ROOT" && realpath "$INPUTS_DIR/factory.json")" \
    SMOKE_AUTH_TOKEN="${SMOKE_AUTH_TOKEN:-}" npx playwright test) || warn "smoke tests reported failures"
  if [ -s "$FACTORY_ROOT/smoke/playwright-report.json" ]; then
    node "$FACTORY_ROOT/smoke/to-smoke-json.mjs" "$FACTORY_ROOT/smoke/playwright-report.json" >"$INPUTS_DIR/smoke.json"
  else
    jq -n '{passed: false, tests: [{name: "smoke", status: "failed", error: "no playwright report produced"}]}' >"$INPUTS_DIR/smoke.json"
  fi
}

# sha12 <text>: first 12 hex chars of sha256 (the marker hash, same as apply-proposal.sh).
sha12() {
  if command -v sha256sum >/dev/null 2>&1; then printf '%s' "$1" | sha256sum | cut -c1-12
  else printf '%s' "$1" | shasum -a 256 | cut -c1-12; fi
}

# fetch_feed <name> <api-path> <dir>: writes <dir>/<name>.data (JSON array, [] on failure) and <dir>/<name>.feed
# ({available, status, message}). Never fails: a non-200 is recorded. The success body is never printed; the
# error message comes from the API error body or gh's stderr line, never from alert data.
fetch_feed() {
  local name=$1 path=$2 dir=$3 rc=0 status msg
  gh api --paginate "$path" >"$dir/$name.raw" 2>"$dir/$name.err" || rc=$?
  if [ "$rc" -eq 0 ] && jq -s 'add // []' "$dir/$name.raw" >"$dir/$name.data" 2>/dev/null \
      && jq -e 'type == "array"' "$dir/$name.data" >/dev/null 2>&1; then
    jq -n '{available: true, status: 200, message: null}' >"$dir/$name.feed"
  else
    status="$(grep -Eo '\(HTTP [0-9]+\)' "$dir/$name.err" | tail -n1 | grep -Eo '[0-9]+' || true)"
    msg="$(jq -r 'objects | .message // empty' "$dir/$name.raw" 2>/dev/null | head -n1 || true)"
    [ -n "$msg" ] || msg="$(sed -E 's/^gh: //; s/ \(HTTP [0-9]+\)$//' "$dir/$name.err" | head -n1)"
    echo '[]' >"$dir/$name.data"
    jq -n --arg s "$status" --arg m "$msg" \
      '{available: false, status: (if $s == "" then null else ($s | tonumber) end), message: (if $m == "" then null else $m[0:300] end)}' \
      >"$dir/$name.feed"
    warn "security feed $name unavailable: ${status:-no status} ${msg:0:200}"
  fi
  rm -f "$dir/$name.raw" "$dir/$name.err"
}

mode_security() {
  local tmp; tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN
  local sev='def rank: {"critical": 4, "high": 3, "medium": 2, "low": 1}[. // ""] // 0;'

  fetch_feed code_scanning "repos/$TARGET_REPO/code-scanning/alerts?state=open&ref=refs/heads/$DEFAULT_BRANCH&per_page=100" "$tmp"
  fetch_feed dependabot "repos/$TARGET_REPO/dependabot/alerts?state=open&per_page=100" "$tmp"
  fetch_feed secret_scanning "repos/$TARGET_REPO/secret-scanning/alerts?state=open&hide_secret=true&per_page=100" "$tmp"

  # Open PRs by Dependabot (best effort: open_pr stays null when the list cannot be read).
  { gh pr list --repo "$TARGET_REPO" --state open --limit 100 --author app/dependabot --json number,headRefName,title 2>/dev/null \
      | jq '[.[] | {number, headRefName, title}]'; } >"$tmp/prs.json" || echo '[]' >"$tmp/prs.json"
  [ -s "$tmp/prs.json" ] || echo '[]' >"$tmp/prs.json"

  # Full (uncapped) lists; the caps apply only to what the agent sees.
  jq --arg ref "refs/heads/$DEFAULT_BRANCH" '
    [.[] | select(.most_recent_instance.ref == $ref)
     | (.most_recent_instance.location.path // "") as $path
     | {number, signature: "code_scanning:\(.rule.id):\($path)", rule_id: .rule.id, severity: .rule.severity,
        security_severity: .rule.security_severity_level, description: ((.rule.description // "") | .[0:500]),
        path: $path, start_line: .most_recent_instance.location.start_line,
        message: ((.most_recent_instance.message.text // "") | .[0:500]), html_url, created_at}]
    | sort_by(.created_at) | reverse' "$tmp/code_scanning.data" >"$tmp/cs.all"

  jq --slurpfile prs "$tmp/prs.json" "$sev"'
    [.[] | {number, package: .dependency.package.name, ecosystem: .dependency.package.ecosystem,
            manifest_path: .dependency.manifest_path, relationship: (.dependency.relationship // "unknown"),
            scope: .dependency.scope, ghsa_id: .security_advisory.ghsa_id, cve_id: .security_advisory.cve_id,
            severity: .security_advisory.severity, summary: ((.security_advisory.summary // "") | .[0:300]),
            vulnerable_range: .security_vulnerability.vulnerable_version_range,
            first_patched: .security_vulnerability.first_patched_version.identifier, html_url, created_at}]
    | group_by(.ecosystem + ":" + .package)
    | map(sort_by(.number) as $a | ($a[0].package) as $pkg | (($pkg | ltrimstr("@")) as $needle
        | ([$a[].relationship] | unique) as $rels
        | {signature: "dependabot:\($a[0].ecosystem):\($pkg)", package: $pkg, ecosystem: $a[0].ecosystem,
           manifest_path: $a[0].manifest_path,
           relationship: (if $rels == ["direct"] then "direct" else (($rels - ["direct"])[0]) end),
           scope: $a[0].scope, max_severity: ($a | max_by(.severity | rank) | .severity),
           open_pr: ([$prs[0][] | (.headRefName | split("/" + $needle + "-")) as $parts
                      | select(($parts | length) > 1 and ($parts[1] | test("^[0-9]"))) | .number] | first // null),
           alerts: [$a[] | {number, ghsa_id, cve_id, severity, summary, vulnerable_range, first_patched, html_url, created_at}]}))
    | sort_by([(.max_severity | rank) * -1, .signature])' "$tmp/dependabot.data" >"$tmp/dep.all"

  jq '[.[] | {secret_type, display_name: .secret_type_display_name}]
      | group_by(.secret_type)
      | map({signature: "secret_scanning:\(.[0].secret_type)", secret_type: .[0].secret_type,
             display_name: .[0].display_name, count: length})
      | {count: (map(.count) | add // 0), types: .}' "$tmp/secret_scanning.data" >"$tmp/ss.all"

  # tracked_issues: signature = the current alert signature whose hash matches, else null. When a feed is
  # unavailable its alerts are missing, so an unmatched hash proves nothing: those issues are left out.
  local any_unavailable=false
  if jq -s -e 'any(.[]; .available | not)' "$tmp/code_scanning.feed" "$tmp/dependabot.feed" "$tmp/secret_scanning.feed" >/dev/null; then
    any_unavailable=true
  fi
  { jq -r '.[].signature' "$tmp/cs.all"; jq -r '.[].signature' "$tmp/dep.all"; jq -r '.types[].signature' "$tmp/ss.all"; } \
    | sort -u | while IFS= read -r s; do
        [ -n "$s" ] && printf '%s\t%s\n' "$(sha12 "$s")" "$s"
      done \
    | jq -Rn '[inputs | split("\t") | {(.[0]): .[1]}] | add // {}' >"$tmp/hashmap.json"
  gh api --paginate "repos/$TARGET_REPO/issues?state=open&per_page=100" | jq -s 'add // []' \
    | jq --slurpfile map "$tmp/hashmap.json" --argjson gap "$any_unavailable" '
        [.[] | select(.pull_request == null) | select((.body // "") | contains("<!-- factory:security:"))
         | ((.body | capture("<!-- factory:security:(?<h>[0-9a-f]{12}) -->") | .h) // null) as $h
         | select($h != null)
         | {number, title, labels: [.labels[].name], marker_hash: $h, signature: ($map[0][$h] // null)}
         | select(($gap | not) or (.signature != null))]' >"$tmp/tracked.json"
  if [ "$any_unavailable" = true ]; then warn "security: a feed is unavailable; tracked issues with no matching alert are not reported as resolved"; fi

  jq -n --slurpfile cs_feed "$tmp/code_scanning.feed" --slurpfile dep_feed "$tmp/dependabot.feed" \
        --slurpfile ss_feed "$tmp/secret_scanning.feed" --slurpfile cs "$tmp/cs.all" --slurpfile dep "$tmp/dep.all" \
        --slurpfile ss "$tmp/ss.all" --slurpfile prs "$tmp/prs.json" --slurpfile tracked "$tmp/tracked.json" \
    '{feeds: {code_scanning: $cs_feed[0], dependabot: $dep_feed[0], secret_scanning: $ss_feed[0]},
      code_scanning: $cs[0][0:50], dependabot: $dep[0][0:50], secret_scanning: $ss[0],
      dependabot_prs: $prs[0], tracked_issues: $tracked[0]}' >"$INPUTS_DIR/security.json"
  log "security.json: $(jq -c '{cs: (.code_scanning | length), dep: (.dependabot | length), secrets: .secret_scanning.count, tracked: (.tracked_issues | length)}' "$INPUTS_DIR/security.json")"
}

mode_webhook() {
  if [ -z "${RUN_ID:-}" ]; then
    die "RUN_ID required"
  fi
  local is_webhook_run=0
  case "${TRIGGER:-}" in
    webhook:*) is_webhook_run=1 ;;
  esac
  case "$RUN_ID" in
    incident-responder-*-webhook-*) is_webhook_run=1 ;;
  esac
  if [ -z "${FACTORY_URL:-}" ] || [ -z "${FACTORY_TOKEN:-}" ]; then
    if [ "$is_webhook_run" -eq 1 ]; then
      die "FACTORY_URL and FACTORY_TOKEN required for webhook-triggered run $RUN_ID"
    fi
    log "FACTORY_URL/FACTORY_TOKEN not set; skipping webhook payload"
    return 0
  fi
  local resp status body rc=0
  resp="$(mktemp)"
  if ! printf 'header = "Authorization: Bearer %s"\n' "$FACTORY_TOKEN" \
    | curl -sS --max-time 15 -w '\n%{http_code}' -K - \
        "${FACTORY_URL%/}/runs/${RUN_ID}/webhook-payload" >"$resp"; then
    rc=$?
  fi
  if [ "$rc" -ne 0 ]; then
    rm -f "$resp"
    if [ "$is_webhook_run" -eq 1 ]; then
      die "failed to fetch webhook payload (curl exit $rc)"
    fi
    warn "failed to fetch webhook payload (curl exit $rc); continuing without webhook.json"
    return 0
  fi
  status="$(tail -n 1 "$resp")"
  body="$(sed '$d' "$resp")"
  rm -f "$resp"
  case "$status" in
    200)
      if [ -n "$body" ] && jq -e . >/dev/null 2>&1 <<<"$body"; then
        printf '%s\n' "$body" >"$INPUTS_DIR/webhook.json"
        log "wrote $INPUTS_DIR/webhook.json"
      else
        if [ "$is_webhook_run" -eq 1 ]; then
          die "webhook payload response is not valid JSON"
        fi
        warn "webhook payload response is not valid JSON; ignoring"
        return 0
      fi
      ;;
    404)
      if [ "$is_webhook_run" -eq 1 ]; then
        die "webhook payload missing (HTTP 404) for webhook-triggered run $RUN_ID"
      fi
      log "no webhook payload for run $RUN_ID (HTTP 404)"
      return 0
      ;;
    *)
      if [ "$is_webhook_run" -eq 1 ]; then
        die "unexpected HTTP status $status fetching webhook payload"
      fi
      warn "unexpected HTTP status $status fetching webhook payload; continuing without webhook.json"
      return 0
      ;;
  esac
}

case "$MODE" in
  json) mode_json ;;
  phases) mode_phases ;;
  context) mode_context ;;
  verify) mode_verify ;;
  security) mode_security ;;
  webhook) mode_webhook ;;
  pr) fetch_pr_json "${PR:?PR required}" ;;
  *) die "unknown mode: $MODE" ;;
esac
