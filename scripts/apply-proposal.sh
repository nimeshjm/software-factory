#!/usr/bin/env bash
# apply-proposal.sh <agent> [phase|--auto]: the only code that mutates GitHub. Runs with the App token (GH_TOKEN).
# --auto applies every phase listed in out/phases_ok.txt (research is skipped: it has no side effects).
set -euo pipefail
# shellcheck source=lib.sh source-path=SCRIPTDIR
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

AGENT="${1:?usage: apply-proposal.sh <agent> [phase|--auto]}"
MODE="${2:---auto}"
: "${GH_TOKEN:?GH_TOKEN (App token) required}"
ISSUE="${ISSUE:-}"
PR="${PR:-}"
RUN_ID="${RUN_ID:-local}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

FINDINGS_MARKER='<!-- factory:findings -->'
MERGE_BLOCKED_MARKER='<!-- factory:merge-blocked -->'

uvpy() { uv run --frozen python "$@"; }

proposal_path() {
  if [ -f "$OUT_DIR/phases/$1/proposal.json" ]; then printf '%s' "$OUT_DIR/phases/$1/proposal.json"; else printf '%s' "$OUT_DIR/proposal.json"; fi
}

result_path() {
  if [ -f "$OUT_DIR/phases/$1/result.json" ]; then printf '%s' "$OUT_DIR/phases/$1/result.json"; else printf '%s' "$OUT_DIR/result.json"; fi
}

# validate_and_guard <phase> <file>
validate_and_guard() {
  local phase=$1 f=$2 rc=0
  [ -s "$f" ] || die "missing proposal for $AGENT/$phase"
  uvpy -m factory.schemas validate --agent "$AGENT" --phase "$phase" --file "$f" || die "proposal failed schema validation"
  uvpy -m factory.guards.output_guard --file "$f" --profile "$INPUTS_DIR/factory.json" >"$TMP/guard.json" || rc=$?
  if [ "$rc" -ne 0 ]; then
    jq -r '.findings[]?' "$TMP/guard.json" >&2 || true
    die "output_guard blocked the proposal (exit $rc)"
  fi
}

# guard_diff <git diff args...>: diff in work/ must be clean and must not touch .github/ or factory.yml
guard_diff() {
  local rc=0
  git -C "$WORK_DIR" diff "$@" >"$TMP/work.diff" || die "git diff failed"
  git -C "$WORK_DIR" diff --name-only "$@" >"$TMP/work.files" || die "git diff --name-only failed"
  if grep -qE '^(\.github/|factory\.yml$)' "$TMP/work.files"; then die "diff touches .github/** or factory.yml; aborting"; fi
  uvpy -m factory.guards.output_guard --file "$TMP/work.diff" --profile "$INPUTS_DIR/factory.json" >"$TMP/guard-diff.json" || rc=$?
  if [ "$rc" -ne 0 ]; then
    jq -r '.findings[]?' "$TMP/guard-diff.json" >&2 || true
    die "output_guard blocked the diff (exit $rc)"
  fi
}

# upsert_comment <issue|pr number> <marker> <bodyfile>   (body must start with marker)
upsert_comment() {
  local num=$1 marker=$2 bodyfile=$3 id
  id="$(gh api --paginate "repos/$TARGET_REPO/issues/$num/comments" \
    | jq -s -r --arg m "$marker" '[.[][] | select((.body | startswith($m)) and (.user.login | endswith("[bot]")))] | last | (.id // empty)')"
  if [ -n "$id" ]; then
    gh api -X PATCH "repos/$TARGET_REPO/issues/comments/$id" -F "body=@$bodyfile" >/dev/null
  else
    gh api -X POST "repos/$TARGET_REPO/issues/$num/comments" -F "body=@$bodyfile" >/dev/null
  fi
}

# upsert_comment_if_changed <issue|pr number> <marker> <bodyfile>: like upsert_comment, but an existing
# comment is PATCHed only when its body differs (compared without trailing whitespace), so reruns add no noise.
upsert_comment_if_changed() {
  local num=$1 marker=$2 bodyfile=$3 found id old new
  found="$(gh api --paginate "repos/$TARGET_REPO/issues/$num/comments" \
    | jq -s -c --arg m "$marker" '[.[][] | select((.body | startswith($m)) and (.user.login | endswith("[bot]")))] | last // {}')"
  id="$(jq -r '.id // empty' <<<"$found")"
  if [ -z "$id" ]; then
    gh api -X POST "repos/$TARGET_REPO/issues/$num/comments" -F "body=@$bodyfile" >/dev/null
    return 0
  fi
  old="$(jq -r '.body | gsub("\\s+$"; "")' <<<"$found")"
  new="$(jq -Rs 'gsub("\\s+$"; "")' "$bodyfile" | jq -r '.')"
  if [ "$old" != "$new" ]; then
    gh api -X PATCH "repos/$TARGET_REPO/issues/comments/$id" -F "body=@$bodyfile" >/dev/null
  fi
}

# create_issue <title> <body-file> <labels-csv> [marker]: dedupes against open issues; prints number or empty
create_issue() {
  local title=$1 bodyfile=$2 labels=$3 marker=${4:-} existing url
  existing="$(gh issue list --repo "$TARGET_REPO" --state open --limit 200 --json number,title,body \
    | jq -r --arg t "$title" --arg m "$marker" \
      '[.[] | select((.title | ascii_downcase) == ($t | ascii_downcase) or ($m != "" and ((.body // "") | contains($m)))) | .number] | first // empty')"
  if [ -n "$existing" ]; then
    log "dedupe: issue #$existing already covers '$title'"
    printf '%s' "$existing"
    return 0
  fi
  url="$(gh issue create --repo "$TARGET_REPO" --title "$title" --body-file "$bodyfile" ${labels:+--label "$labels"})"
  printf '%s' "${url##*/}"
}

author_is_trusted() { # <association> <labels-json>
  case "$1" in OWNER|COLLABORATOR|MEMBER) return 0 ;; esac
  jq -e 'index("factory:accepted")' <<<"$2" >/dev/null
}

# ---------------------------------------------------------------- triage
apply_triage() {
  local f; f="$(proposal_path triage)"; validate_and_guard triage "$f"
  local norm_args=(--proposal "$f" --issues "$INPUTS_DIR/issues.json" --config "$CONFIG")
  if [ -f "$INPUTS_DIR/issue.json" ]; then norm_args+=(--issue "$INPUTS_DIR/issue.json"); fi
  if [ -n "$ISSUE" ]; then norm_args+=(--target-issue "$ISSUE"); fi
  uvpy -m factory.policy triage-normalize "${norm_args[@]}" >"$TMP/triage.json" || die "triage-normalize failed"

  local w
  while IFS= read -r w; do
    [ -n "$w" ] && warn "$w"
  done < <(jq -r '.warnings[]?' "$TMP/triage.json")

  local nnew created=() created_pairs=() seen_pairs=" " i title body parent split_depth lbls k out pair
  nnew="$(jq '.new_issues | length' "$TMP/triage.json")"
  for ((i = 0; i < nnew; i++)); do
    title="$(jq -r ".new_issues[$i].title" "$TMP/triage.json")"
    body="$(jq -r ".new_issues[$i].body" "$TMP/triage.json")"
    parent="$(jq -r ".new_issues[$i].parent // empty" "$TMP/triage.json")"
    split_depth="$(jq -r ".new_issues[$i].split_depth // empty" "$TMP/triage.json")"
    for ((k = 0; k < ${#created[@]}; k++)); do body="${body//\{child:$((k + 1))\}/#${created[$k]}}"; done
    body="$(sed -E 's/\{child:[0-9]+\}/(unresolved)/g' <<<"$body")"
    if [ -n "$parent" ]; then
      body="$body"$'\n\n'"Part of #$parent"
      if [ -n "$split_depth" ]; then body="$body"$'\n'"<!-- factory:split-depth $split_depth -->"; fi
    fi
    printf '%s\n\n<!-- factory:run %s -->\n' "$body" "$RUN_ID" | sanitize >"$TMP/b.md"
    lbls="$(jq -r ".new_issues[$i].labels[]?" "$TMP/triage.json" | csv)"
    out="$(create_issue "$title" "$TMP/b.md" "$lbls")"
    created+=("${out:-0}")
    if [ -n "$parent" ] && [[ "$out" =~ ^[0-9]+$ ]] && [ "$out" -gt 0 ] && [ "$out" != "$parent" ]; then
      pair="${parent}:${out}"
      case "$seen_pairs" in
        *" $pair "*) ;;
        *) seen_pairs="${seen_pairs}${pair} "; created_pairs+=("$pair") ;;
      esac
    fi
  done

  local count num add rm comment child_count p
  count="$(jq '.issues | length' "$TMP/triage.json")"
  for ((i = 0; i < count; i++)); do
    num="$(jq -r ".issues[$i].number" "$TMP/triage.json")"
    add="$(jq -r ".issues[$i].labels_add[]?" "$TMP/triage.json" | csv)"
    if [[ ",$add," == *",epic,"* ]]; then
      child_count=0
      for p in ${created_pairs[@]+"${created_pairs[@]}"}; do
        case "$p" in
          "${num}:"*) child_count=$((child_count + 1)) ;;
        esac
      done
      if [ "$child_count" -lt 2 ]; then
        die "refusing to apply epic to #$num: only $child_count new child issue(s) created (need >= 2)"
      fi
    fi
  done

  for ((i = 0; i < count; i++)); do
    num="$(jq -r ".issues[$i].number" "$TMP/triage.json")"
    add="$(jq -r ".issues[$i].labels_add[]?" "$TMP/triage.json" | csv)"
    rm="$(jq -r ".issues[$i].labels_remove[]?" "$TMP/triage.json" | csv)"
    edit_labels issue "$num" "$add" "$rm"
    comment="$(jq -r ".issues[$i].comment // empty" "$TMP/triage.json")"
    if [ -n "$comment" ]; then
      printf '<!-- factory:triage -->\n%s\n' "$comment" | sanitize >"$TMP/c.md"
      if ! gh api --paginate "repos/$TARGET_REPO/issues/$num/comments" | jq -s -e --rawfile b "$TMP/c.md" 'any(.[][]; .body == ($b | rtrimstr("\n")))' >/dev/null; then
        gh issue comment "$num" --repo "$TARGET_REPO" --body-file "$TMP/c.md" >/dev/null
      fi
    fi
  done
  log "triage applied: $(jq -r '.summary' "$TMP/triage.json" | head -c 300)"
}

# ---------------------------------------------------------------- plan (builder, bug-fixer)
# amigos_footer: one line naming the human amigos from the profile (real @mentions, pipeline text); prints nothing when none are named.
amigos_footer() {
  local a
  a="$(uvpy -m factory.policy amigos --factory "$INPUTS_DIR/factory.json")" || die "amigos failed"
  jq -r '
    if .any != true then empty else
      ([("product", "development", "testing") as $r | select((.[$r] | length) > 0)
        | $r + " " + ([.[$r][] | "@" + .] | join(", "))] | join(" · "))
      + (if (.two_hats | length) > 0
         then " · two hats: " + ([.two_hats | to_entries[] | "@\(.key) (\(.value | join(", ")))"] | join("; "))
         else "" end)
    end' <<<"$a"
}

# plan_gate <plan proposal>: prints {"hold": bool, "reasons": [..]} from the same CLI run-phases.sh uses
plan_gate() {
  local issue=()
  if [ -f "$INPUTS_DIR/issue.json" ]; then issue=(--issue "$INPUTS_DIR/issue.json"); fi
  uvpy -m factory.policy plan-gate ${issue[@]+"${issue[@]}"} --factory "$INPUTS_DIR/factory.json" --plan "$1"
}

apply_plan() {
  local f; f="$(proposal_path plan)"; validate_and_guard plan "$f"
  [ -n "$ISSUE" ] || die "plan requires ISSUE"
  local gate hold needs_human split_auto footer
  gate="$(plan_gate "$f")" || die "plan-gate failed"
  hold="$(jq -er '.hold | tostring' <<<"$gate")" || die "plan-gate returned '$gate'"
  split_auto="$(jq -r '(any(.reasons[]; . == "split_to_small")) and (any(.reasons[]; . == "needs_human" or . == "invalid_split" or . == "split_depth_exceeded") | not)' <<<"$gate")"
  footer="$(amigos_footer)"
  if [ "$split_auto" = "true" ]; then
    local parent_depth=0 parent_trusted=false parent_type="" parent_priority="" parent_risk="" parent_security=false
    local parent_body assoc plabels next_depth nsplit created=() valid_ids=" " valid_created=0 i k title body lbls out created_refs
    if [ -f "$INPUTS_DIR/issue.json" ]; then
      parent_body="$(jq -r '.body // ""' "$INPUTS_DIR/issue.json")"
      parent_depth="$(printf '%s' "$parent_body" | sed -n 's/.*<!-- *factory:split-depth \([0-9][0-9]*\) *-->.*/\1/p' | head -n1)"
      parent_depth="${parent_depth:-0}"
      assoc="$(jq -r '.authorAssociation // ""' "$INPUTS_DIR/issue.json")"
      plabels="$(jq -c '.labels // []' "$INPUTS_DIR/issue.json")"
      if author_is_trusted "$assoc" "$plabels"; then parent_trusted=true; fi
      parent_type="$(jq -r '[.labels[] | select(. == "feature" or . == "enhancement" or . == "chore" or . == "bug" or . == "performance")] | first // empty' "$INPUTS_DIR/issue.json")"
      parent_priority="$(jq -r '[.labels[] | select(startswith("priority:"))] | first // empty' "$INPUTS_DIR/issue.json")"
      parent_risk="$(jq -r '[.labels[] | select(startswith("risk:"))] | first // empty' "$INPUTS_DIR/issue.json")"
      if jq -e 'any(.labels[]?; . == "security")' "$INPUTS_DIR/issue.json" >/dev/null; then parent_security=true; fi
    fi
    next_depth=$((parent_depth + 1))
    nsplit="$(jq '.split_issues | length' "$f")"
    if [ "$nsplit" -gt 10 ]; then warn "plan: capping split child issues at 10"; nsplit=10; fi
    for ((i = 0; i < nsplit; i++)); do
      title="$(jq -r ".split_issues[$i].title" "$f")"
      body="$(jq -r ".split_issues[$i].body" "$f")"
      for ((k = 0; k < ${#created[@]}; k++)); do body="${body//\{child:$((k + 1))\}/#${created[$k]}}"; done
      body="$(sed -E 's/\{child:[0-9]+\}/(unresolved)/g' <<<"$body")"
      body="$body"$'\n\n'"Part of #$ISSUE"$'\n'"<!-- factory:split-depth $next_depth -->"
      printf '%s\n\n<!-- factory:run %s -->\n' "$body" "$RUN_ID" | sanitize >"$TMP/child.md"
      lbls="$(jq -c ".split_issues[$i].labels" "$f" | filter_labels | jq -R . | jq -s -r \
        --arg ptype "$parent_type" --arg pprio "$parent_priority" --arg prisk "$parent_risk" \
        --argjson trusted "$parent_trusted" --argjson psec "$parent_security" '
        map(select((startswith("size:") | not) and (startswith("status:") | not) and . != "epic" and . != "needs-human"))
        | . + ["status:backlog", "size:S"]
        + (if ($ptype != "" and (any(.[]; . == "feature" or . == "enhancement" or . == "chore" or . == "bug" or . == "performance") | not)) then [$ptype] else [] end)
        + (if ($pprio != "" and (any(.[]; startswith("priority:")) | not)) then [$pprio] else [] end)
        + (if ($prisk != "" and (any(.[]; startswith("risk:")) | not)) then [$prisk] else [] end)
        + (if $psec then ["security"] else [] end)
        + (if $trusted then ["factory:accepted"] else [] end)
        | unique | .[]' | csv)"
      out="$(create_issue "$title" "$TMP/child.md" "$lbls")"
      created+=("${out:-0}")
      if [[ "$out" =~ ^[0-9]+$ ]] && [ "$out" -gt 0 ] && [ "$out" != "$ISSUE" ]; then
        case "$valid_ids" in
          *" $out "*) ;;
          *) valid_ids="${valid_ids}${out} "; valid_created=$((valid_created + 1)) ;;
        esac
      fi
    done
    if [ "$valid_created" -lt 2 ]; then
      die "refusing to apply epic to #$ISSUE: only $valid_created new child issue(s) created (need >= 2)"
    fi
    created_refs="$(printf '#%s\n' "${created[@]}" | paste -sd, - | sed 's/,/, /g')"
    { printf '%s\n' "$PLAN_MARKER"
      printf '<!-- factory:plan-files {"files":[]} -->\n'
      jq -r --arg refs "$created_refs" --argjson n "${#created[@]}" --arg amigos "$footer" '
        def cell: gsub("\n"; " ") | gsub("\\|"; "/");
        "\n### Plan at a glance\n\n| | |\n|---|---|\n"
        + "| Steps | 0 |\n"
        + "| Files | 0 |\n"
        + "| Needs a human | no |\n"
        + "| Gate | split into \($n) size:S child issues: \($refs | cell) |"
        + (if $amigos != "" then "\n| Amigos | " + $amigos + " |" else "" end) + "\n"' "$f"
      jq -r '.plan_md' "$f" | sanitize
      printf '\n_Factory run %s_\n' "$RUN_ID"
    } >"$TMP/plan.md"
    upsert_comment "$ISSUE" "$PLAN_MARKER" "$TMP/plan.md"
    edit_labels issue "$ISSUE" "epic" "status:backlog,status:plan-review,status:in-progress,plan:approved"
    log "plan split #$ISSUE into ${#created[@]} size:S child issue(s)"
    return 0
  fi

  needs_human="$(jq -r 'any(.reasons[]; . == "needs_human" or . == "empty_plan" or . == "oversize_plan" or . == "invalid_split" or . == "split_depth_exceeded" or startswith("protected:"))' <<<"$gate")"
  { printf '%s\n' "$PLAN_MARKER"
    jq -r '"<!-- factory:plan-files " + ({files: .files} | tojson) + " -->"' "$f"
    # The at-a-glance block is pipeline text: real mentions, never model text.
    jq -r --argjson gate "$gate" --arg amigos "$footer" '
      def cell: gsub("\n"; " ") | gsub("\\|"; "/");
      "\n### Plan at a glance\n\n| | |\n|---|---|\n"
      + "| Steps | \(.steps | length) |\n"
      + "| Files | \(.files | length)" + (if (.files | length) > 0 then ": " + ([.files[] | "`" + . + "`"] | join(", ") | cell) else "" end) + " |\n"
      + "| Needs a human | " + (if .needs_human then "yes" + (if (.risk_notes | length) > 0 then ": " + (.risk_notes | join("; ") | cell) else "" end) else "no" end) + " |\n"
      + "| Gate | " + (if ($gate.hold | not) then "implement follows in this run"
                       elif any($gate.reasons[]; startswith("protected:")) then
                         "held: plan edits protected paths " + ([$gate.reasons[] | select(startswith("protected:")) | "`" + .[10:] + "`"] | join(", "))
                         + "; agents cannot edit them (factory.yml protected.paths). Make the change by hand or change the profile, then remove needs-human and set status:backlog"
                       elif any($gate.reasons[]; . == "empty_plan") then "held: the plan lists no files to change; read it, fix the issue or the profile, then remove needs-human and set status:backlog to plan again"
                       elif any($gate.reasons[]; . == "oversize_plan") then "held: plan lists \(.files | length) files (exceeds size:S limit); split into size:S child issues, then remove needs-human and set status:backlog"
                       elif any($gate.reasons[]; . == "split_depth_exceeded") then "held: split depth limit reached; break this issue down manually, then remove needs-human and set status:backlog"
                       elif any($gate.reasons[]; . == "invalid_split") then "held: split must propose at least 2 size:S child issues; fix or re-plan, then remove needs-human and set status:backlog"
                       elif any($gate.reasons[]; . == "needs_human") then "held: needs_human; fix the issue, remove needs-human and set status:backlog"
                       else "held: " + ($gate.reasons | join(", ")) + "; add plan:approved to continue" end) + " |"
      + (if $amigos != "" then "\n| Amigos | " + $amigos + " |" else "" end) + "\n"' "$f"
    jq -r '.plan_md' "$f" | sanitize
    printf '\n_Factory run %s_\n' "$RUN_ID"
  } >"$TMP/plan.md"
  upsert_comment "$ISSUE" "$PLAN_MARKER" "$TMP/plan.md"

  # A held plan is a new plan: an earlier plan:approved was for the plan it replaces, so it is removed.
  if [ "$needs_human" = "true" ]; then
    edit_labels issue "$ISSUE" "status:plan-review,needs-human" "status:backlog,status:in-progress,plan:approved"
  elif [ "$hold" = "true" ]; then
    edit_labels issue "$ISSUE" "status:plan-review" "status:backlog,status:in-progress,plan:approved"
  else
    edit_labels issue "$ISSUE" "status:in-progress" "status:backlog,status:plan-review"
  fi
}

# ---------------------------------------------------------------- implement
apply_implement() {
  local f; f="$(proposal_path implement)"; validate_and_guard implement "$f"
  [ -n "$ISSUE" ] || die "implement requires ISSUE"
  # Spike: no files but findings -> deliver an issue comment and close; no branch, push or PR.
  if jq -e '(.files | length) == 0 and ((.findings_md // "") | type == "string" and length > 0)' "$f" >/dev/null; then
    [ "$AGENT" = builder ] || die "spike findings are builder-only (agent: $AGENT)"
    jq -e '(.web.allowed_hosts // []) | length > 0' "$INPUTS_DIR/factory.json" >/dev/null \
      || die "spike delivery disabled: profile web.allowed_hosts is empty"
    # Evidence: findings written from memory are never posted; the run must have fetched a source.
    # Missing result files count as no calls (fail closed).
    local res_research="$OUT_DIR/phases/research/result.json" res_implement="$OUT_DIR/phases/implement/result.json"
    local rfiles=() r
    for r in "$res_research" "$res_implement"; do if [ -f "$r" ]; then rfiles+=("$r"); fi; done
    if [ "${#rfiles[@]}" -eq 0 ] \
      || ! jq -e -s '[.[] | (.tool_calls // [])[] | select(.name == "fetch_url" and .http_status != null)] | length > 0' \
        "${rfiles[@]}" >/dev/null 2>&1; then
      die "spike findings without any fetched source"
    fi
    # Claims: every "HTTP status" in the findings must match a fetch the run actually made.
    local claim_rc=0 claim_out violations
    # stdout only: python warnings on stderr must not corrupt the JSON verdict
    claim_out="$(uvpy -m factory.policy check-findings --proposal "$f" --results "$res_research" "$res_implement" 2>"$TMP/claims.err")" \
      || claim_rc=$?
    if [ "$claim_rc" -ne 0 ]; then
      violations="$(printf '%s' "$claim_out" | jq -r '.violations | join("; ")' 2>/dev/null)" \
        || violations="$(printf "%s %s" "$claim_out" "$(cat "$TMP/claims.err")" | head -c 500)"
      die "spike findings claim unfetched sources: $violations"
    fi
    uvpy -m factory.policy evidence-table --results "$res_research" "$res_implement" >"$TMP/evidence.md" \
      || die "evidence table failed"
    { printf '%s\n' "$FINDINGS_MARKER"
      jq -r '.findings_md' "$f"
      printf '\n## Evidence (recorded by the pipeline)\n\n'
      cat "$TMP/evidence.md"
      printf '\n---\n_Factory run %s_\n' "$RUN_ID"
    } | sanitize >"$TMP/findings.md"
    # sanitize leaves the marker intact (no @), so the comment still starts with it
    upsert_comment "$ISSUE" "$FINDINGS_MARKER" "$TMP/findings.md"
    edit_labels issue "$ISSUE" "status:done" "status:in-progress,status:plan-review,status:backlog"
    if [ "$(gh issue view "$ISSUE" --repo "$TARGET_REPO" --json state --jq .state)" != CLOSED ]; then
      gh issue close "$ISSUE" --repo "$TARGET_REPO" --reason completed >/dev/null
    fi
    log "spike findings posted on #$ISSUE; issue closed (no PR)"
    return 0
  fi
  local branch title ok prefix cur ahead existing remote_out remote_oid pr_num res chk chk_reason claimed_ok
  branch="$(jq -r '.branch' "$f")"
  if ! [[ "$branch" =~ ^(feat|fix)/[0-9]+-[a-z0-9-]+$ ]]; then die "branch '$branch' does not match feat|fix/<N>-<slug>"; fi
  prefix="${branch%%/*}"
  if { [ "$AGENT" = builder ] && [ "$prefix" != feat ]; } || { [ "$AGENT" = bug-fixer ] && [ "$prefix" != fix ]; }; then
    die "branch prefix '$prefix' not allowed for $AGENT"
  fi
  if [[ "${branch#*/}" != "$ISSUE-"* ]]; then die "branch number must equal issue #$ISSUE"; fi
  cur="$(git -C "$WORK_DIR" rev-parse --abbrev-ref HEAD)"
  if [ "$cur" != "$branch" ]; then
    # The pipeline creates the branch (inputs/branch.txt) before implement; the proposal's name is advisory.
    if [ -s "$INPUTS_DIR/branch.txt" ] && [ "$(cat "$INPUTS_DIR/branch.txt")" = "$cur" ]; then
      warn "proposal branch '$branch' differs from the pipeline branch '$cur'; using '$cur'"
      branch="$cur"
    else
      die "work/ is on '$cur', proposal says '$branch'"
    fi
  fi
  ahead="$(git -C "$WORK_DIR" rev-list --count "origin/$DEFAULT_BRANCH..HEAD")"
  [ "$ahead" -gt 0 ] || die "no commits ahead of $DEFAULT_BRANCH"
  if [ -n "$(git -C "$WORK_DIR" status --porcelain)" ]; then warn "uncommitted changes in work/ are not pushed"; fi
  guard_diff "origin/$DEFAULT_BRANCH...HEAD"

  existing="$(open_pr_for "$branch")"
  if [ -n "$existing" ]; then
    log "PR #$existing already open for $branch"
    printf '%s' "$existing" >"$OUT_DIR/created-pr.txt"
    return 0
  fi
  remote_out="$(gh_retry git_auth -C "$WORK_DIR" ls-remote --heads origin "refs/heads/$branch")" \
    || die "git ls-remote failed for $branch"
  remote_oid="$(awk 'NR==1 {print $1}' <<<"$remote_out")"
  if [ -n "$remote_oid" ] && [[ "$branch" =~ ^(feat|fix)/${ISSUE}- ]]; then
    warn "overwriting orphaned remote branch '$branch' (${remote_oid:0:12}) with no open PR"
    gh_retry git_auth -C "$WORK_DIR" push --force-with-lease="refs/heads/$branch:$remote_oid" -u origin "$branch" \
      || die "git push failed for $branch"
  else
    gh_retry git_auth -C "$WORK_DIR" push -u origin "$branch" || die "git push failed for $branch"
  fi

  title="$(jq -r '.title' "$f")"
  res="$(result_path implement)"
  chk="$(uvpy -m factory.policy verify-checks --proposal "$f" --result "$res" --factory "$INPUTS_DIR/factory.json")" || die "verify-checks failed"
  ok="$(jq -er '.passed | tostring' <<<"$chk")" || die "verify-checks returned '$chk'"
  chk_reason="$(jq -r '.reason // ""' <<<"$chk")"
  claimed_ok="$(jq -r '.checks_passed' "$f")"
  if [ "$claimed_ok" = "true" ] && [ "$ok" != "true" ]; then
    warn "proposal claimed checks_passed=true but checks not verified ($chk_reason); opening as draft"
  fi
  { jq -r '.body' "$f"
    if ! grep -qiE "closes #$ISSUE([^0-9]|$)" < <(jq -r '.body' "$f"); then printf '\n\nCloses #%s\n' "$ISSUE"; fi
    if [ "$claimed_ok" = "true" ] && [ "$ok" != "true" ]; then
      printf '\n> Note: opened as draft because checks were not verified (%s).\n' "$chk_reason"
    fi
    printf '\n---\n_Factory run %s_\n' "$RUN_ID"
  } | sanitize >"$TMP/pr.md"
  local args=(--repo "$TARGET_REPO" --base "$DEFAULT_BRANCH" --head "$branch" --title "$title" --body-file "$TMP/pr.md")
  if [ "$ok" != "true" ]; then args+=(--draft); fi
  pr_num="$(create_pr "$branch" "${args[@]}")" || die "pull request for $branch not created"
  printf '%s' "$pr_num" >"$OUT_DIR/created-pr.txt"
  edit_labels issue "$ISSUE" "status:in-review" "status:in-progress,status:plan-review,status:backlog"
  log "opened PR #$pr_num for $branch"
}

# ---------------------------------------------------------------- reviewer
post_review() { # <proposal> <head_sha>
  local f=$1 sha=$2 event body_attempt footer
  event="$(jq -r '{approve: "COMMENT", comment: "COMMENT", needs_human: "COMMENT", request_changes: "REQUEST_CHANGES"}[.verdict]' "$f")"
  # GitHub answers 422 to REQUEST_CHANGES on the author's own PR; the factory's PRs are authored by the App.
  if [ "$(jq -r '.author' "$INPUTS_DIR/pr.json")" = "app/$APP_SLUG" ]; then event=COMMENT; fi
  jq -r --arg marker "$REVIEW_MARKER" '
    $marker + "\n**Verdict:** " + .verdict + "\n\n" + .summary_md
    + (if (.summary_md | test("questions for the human"; "i")) then "" else
        (if (.agent_checks | length) > 0 then "\n\n### Agent checks\n\n| Check | Status | Detail |\n|---|---|---|\n"
           + ([.agent_checks[] | "| \(.name) | \(.status) | \(.detail | gsub("\n"; " ") | gsub("\\|"; "/")) |"] | join("\n")) else "" end)
        + (if (.questions_for_human | length) > 0 then "\n\n### Questions for the human\n\n" + ([.questions_for_human[] | "- " + .] | join("\n")) else "" end)
      end)' "$f" | sanitize >"$TMP/review.md"
  # The footer is pipeline text (real mentions), appended after the model text is sanitised.
  footer="$(amigos_footer)"
  if [ -n "$footer" ]; then
    printf '\n---\n%s\nQuestions for the human are for product and testing; merge of a lit PR needs an APPROVED review from one of these logins.\n' "$footer" >>"$TMP/review.md"
  fi
  jq -r '.inline_comments[] | "- `\(.path):\(.line)` \(.body)"' "$f" | sanitize >"$TMP/inline.md"
  # Attempt 1: event + inline comments. 2: event, inline in body. 3: COMMENT, inline in body.
  jq -n --rawfile b "$TMP/review.md" --arg e "$event" --arg sha "$sha" --slurpfile p "$f" "$JQ_NOAT"'
    {commit_id: $sha, event: $e, body: $b,
     comments: [$p[0].inline_comments[] | {path, line, side: "RIGHT", body: (.body | noat)}]}' >"$TMP/rv1.json"
  { cat "$TMP/review.md"; if [ -s "$TMP/inline.md" ]; then printf '\n\n### Inline notes\n\n'; cat "$TMP/inline.md"; fi; } >"$TMP/review2.md"
  jq -n --rawfile b "$TMP/review2.md" --arg e "$event" --arg sha "$sha" '{commit_id: $sha, event: $e, body: $b}' >"$TMP/rv2.json"
  jq -n --rawfile b "$TMP/review2.md" --arg sha "$sha" '{commit_id: $sha, event: "COMMENT", body: $b}' >"$TMP/rv3.json"
  for body_attempt in rv1 rv2 rv3; do
    if gh api -X POST "repos/$TARGET_REPO/pulls/$PR/reviews" --input "$TMP/$body_attempt.json" >/dev/null 2>"$TMP/rv.err"; then return 0; fi
    warn "review attempt $body_attempt failed: $(head -c 200 "$TMP/rv.err")"
  done
  die "could not post review"
}

apply_review() {
  local f; f="$(proposal_path review)"; validate_and_guard review "$f"
  [ -n "$PR" ] || die "review requires PR"
  local head_sha existing verdict fresh author autonomy plan_comment trigger decision merge linked
  head_sha="$(gh pr view "$PR" --repo "$TARGET_REPO" --json headRefOid --jq .headRefOid)"
  existing="$(gh api --paginate "repos/$TARGET_REPO/pulls/$PR/reviews" \
    | jq -s -r --arg m "$REVIEW_MARKER" --arg s "$head_sha" '[.[][] | select(((.body // "") | contains($m)) and .commit_id == $s)] | length')"
  if [ "$existing" = "0" ]; then post_review "$f" "$head_sha"; else log "review for $head_sha already posted"; fi
  verdict="$(jq -r '.verdict' "$f")"
  if [ "$verdict" = "needs_human" ]; then edit_labels pr "$PR" "needs-human" ""; fi

  fresh="$TMP/pr.fresh.json"
  fetch_pr_json "$PR" >"$fresh"
  autonomy="$(uvpy -m factory.policy classify-autonomy --pr "$fresh" --factory "$INPUTS_DIR/factory.json" | tr -d '[:space:]')"
  case "$autonomy" in dark|lit) ;; *) die "classify-autonomy returned '$autonomy'" ;; esac
  if [ "$autonomy" = dark ]; then edit_labels pr "$PR" "autonomy:dark" "autonomy:lit"; else edit_labels pr "$PR" "autonomy:lit" "autonomy:dark"; fi

  author="$(jq -r '.author' "$fresh")"
  trigger=webhook
  if [ "$author" = "app/dependabot" ]; then trigger=cron; fi
  local pf_args=()
  plan_comment="$(jq -r '.plan_comment // empty' "$fresh")"
  if [ -n "$plan_comment" ]; then
    printf '%s\n' "$plan_comment" | sed -n 's/.*<!-- factory:plan-files \(.*\) -->.*/\1/p' | head -n1 | jq -c '.files' >"$OUT_DIR/plan_files.json" 2>/dev/null || true
    if [ -s "$OUT_DIR/plan_files.json" ]; then pf_args=(--plan-files "$OUT_DIR/plan_files.json"); fi
  fi
  decision="$(uvpy -m factory.policy merge-policy --pr "$fresh" --factory "$INPUTS_DIR/factory.json" ${pf_args[@]+"${pf_args[@]}"} --trigger "$trigger")"
  merge="$(jq -r '.merge' <<<"$decision")"
  log "merge-policy: $(jq -c '.' <<<"$decision")"

  local has_blocked=false
  if jq -e 'any(.labels[]; . == "merge:blocked")' "$fresh" >/dev/null; then has_blocked=true; fi
  if [ "$merge" != "true" ] && [ "$(jq -r '.approved // false' <<<"$decision")" = "true" ]; then
    # Approved but blocked: tell the human on the PR (label for the dashboard, one comment listing the blockers).
    edit_labels pr "$PR" "merge:blocked" "" || warn "could not add merge:blocked"
    { printf '%s\n**Approved, but the merge rules block it.**\n\n' "$MERGE_BLOCKED_MARKER"
      jq -r '(.reasons // [])[] | "- \(.)"' <<<"$decision"
      printf '\nThe reviewer re-checks on the next approval, push or CI run. Fix the blockers, or merge by hand if you accept them.\n'
    } | sanitize >"$TMP/merge-blocked.md"
    upsert_comment_if_changed "$PR" "$MERGE_BLOCKED_MARKER" "$TMP/merge-blocked.md" \
      || warn "could not upsert the merge-blocked comment"
  elif [ "$has_blocked" = true ]; then
    edit_labels pr "$PR" "" "merge:blocked" || warn "could not remove merge:blocked"
  fi

  if [ "$merge" = "true" ]; then
    gh pr merge "$PR" --repo "$TARGET_REPO" --squash --delete-branch
    linked="$(jq -r '.body | capture("(?i)(closes|fixes|resolves) #(?<n>[0-9]+)") | .n' "$fresh" 2>/dev/null || true)"
    if [ -n "$linked" ]; then edit_labels issue "$linked" "status:done" "status:in-review"; fi
    return 0
  fi

  if [ "$(jq -r '.ci_fix.attempted' "$f")" = "true" ]; then
    if jq -e 'any(.labels[]; . == "ci-fix:attempted")' "$fresh" >/dev/null; then
      log "ci-fix already attempted; handing to a human"
      edit_labels pr "$PR" "needs-human" ""
    else
      do_ci_fix "$f" "$fresh"
    fi
  else
    log "not mergeable: nothing more to do"
    if [ "$verdict" = "request_changes" ] \
      && [ "$author" = "app/$APP_SLUG" ] \
      && [[ "$(jq -r '.headRefName' "$fresh")" =~ ^(feat|fix)/[0-9]+- ]]; then
      if jq -e 'any(.labels[]; . == "revise:attempted")' "$fresh" >/dev/null; then
        log "revise already attempted; handing to a human"
        edit_labels pr "$PR" "needs-human" ""
      elif jq -e 'any(.labels[]; . == "revise:requested")' "$fresh" >/dev/null; then
        log "revise already requested"
      elif jq -e 'any(.labels[]; . == "needs-human")' "$fresh" >/dev/null; then
        log "needs-human present; no revise"
      else
        edit_labels pr "$PR" "revise:requested" ""
        log "revise requested"
      fi
    fi
  fi
}

# apply_revise: one bounded fix of a factory PR after a request_changes review; pushes to the PR head.
apply_revise() {
  # The one-attempt invariant: every exit of this function leaves revise:requested off, so the tick never
  # dispatches a second revise. A failure hands the PR to a human; a success only marks the attempt.
  revise_fail() {
    if [ -n "$PR" ]; then edit_labels pr "$PR" "revise:attempted,needs-human" "revise:requested" || true; fi
    die "$@"
  }
  local f; f="$(proposal_path revise)"
  (validate_and_guard revise "$f") || revise_fail "revise proposal rejected"
  [ -n "$PR" ] || die "revise requires PR"
  [ -n "$ISSUE" ] || revise_fail "revise requires ISSUE"
  local head branch cur ahead draft prefix res chk ok chk_reason
  head="$(jq -r '.headRefName' "$INPUTS_DIR/pr.json")"
  branch="$(jq -r '.branch' "$f")"
  if ! [[ "$head" =~ ^(feat|fix)/[0-9]+-[a-z0-9-]+$ ]]; then revise_fail "PR head '$head' does not match feat|fix/<N>-<slug>"; fi
  prefix="${head%%/*}"
  if { [ "$AGENT" = builder ] && [ "$prefix" != feat ]; } || { [ "$AGENT" = bug-fixer ] && [ "$prefix" != fix ]; }; then
    revise_fail "branch prefix '$prefix' not allowed for $AGENT"
  fi
  if [ "$branch" != "$head" ]; then revise_fail "proposal branch '$branch' is not the PR head '$head'"; fi
  if [[ "${head#*/}" != "$ISSUE-"* ]]; then revise_fail "branch number must equal issue #$ISSUE"; fi
  cur="$(git -C "$WORK_DIR" rev-parse --abbrev-ref HEAD)"
  if [ "$cur" != "$head" ]; then revise_fail "work/ is on '$cur', PR head is '$head'"; fi
  if ! git -C "$WORK_DIR" merge-base --is-ancestor "origin/$head" HEAD; then
    revise_fail "revise branch '$head' diverged from origin/$head (non-fast-forward)"
  fi
  ahead="$(git -C "$WORK_DIR" rev-list --count "origin/$head..HEAD")"
  [ "$ahead" -ge 1 ] || revise_fail "revise produced no commits"
  if [ -n "$(git -C "$WORK_DIR" status --porcelain)" ]; then warn "uncommitted changes in work/ are not pushed"; fi
  (guard_diff "origin/$head...HEAD") || revise_fail "revise diff rejected by the guard"
  : >"$OUT_DIR/revise-guard-ok"
  res="$(result_path revise)"
  chk="$(uvpy -m factory.policy verify-checks --proposal "$f" --result "$res" --factory "$INPUTS_DIR/factory.json")" || die "verify-checks failed"
  ok="$(jq -er '.passed | tostring' <<<"$chk")" || die "verify-checks returned '$chk'"
  chk_reason="$(jq -r '.reason // ""' <<<"$chk")"
  # Labels first: if this fails nothing has been pushed; if the push fails the PR is already handed over.
  edit_labels pr "$PR" "revise:attempted" "revise:requested" || die "could not mark the revise attempt; nothing pushed"
  if ! gh_retry git_auth -C "$WORK_DIR" push origin "HEAD:refs/heads/$head"; then
    edit_labels pr "$PR" "needs-human" "" || true
    die "revise push failed"
  fi
  if [ "$ok" = "true" ]; then
    draft="$(gh pr view "$PR" --repo "$TARGET_REPO" --json isDraft --jq .isDraft)"
    if [ "$draft" = "true" ]; then gh pr ready "$PR" --repo "$TARGET_REPO" >/dev/null; fi
  elif [ "$(jq -r '.checks_passed' "$f")" = "true" ]; then
    warn "revise claimed checks_passed=true but checks not verified ($chk_reason); keeping draft state"
  fi
  { printf '<!-- factory:revise -->\n\n'; jq -r '.body' "$f"; printf '\n\n_Factory run %s_\n' "$RUN_ID"; } | sanitize >"$TMP/revise.md"
  gh pr comment "$PR" --repo "$TARGET_REPO" --body-file "$TMP/revise.md" >/dev/null
  log "revised PR #$PR on $head"
}

do_ci_fix() { # <proposal> <fresh pr.json>
  local f=$1 fresh=$2 head msg fmt
  head="$(jq -r '.headRefName' "$fresh")"
  if ! [[ "$head" =~ ^(feat|fix)/[0-9]+-[a-z0-9-]+$ ]]; then
    warn "ci-fix only on factory branches ($head); labelling needs-human"
    edit_labels pr "$PR" "needs-human" ""
    return 0
  fi
  fmt="$(jq -r '.toolchain.format // empty' "$INPUTS_DIR/factory.json")"
  if [ -z "$fmt" ]; then
    warn "ci-fix: profile has no toolchain.format; labelling needs-human"
    edit_labels pr "$PR" "needs-human" ""
    return 0
  fi
  (cd "$WORK_DIR" && env -u GH_TOKEN -u GITHUB_TOKEN sh -c "$fmt") || warn "toolchain.format failed"
  if [ -z "$(git -C "$WORK_DIR" status --porcelain)" ]; then
    warn "ci-fix produced no changes"
    edit_labels pr "$PR" "ci-fix:attempted,needs-human" ""
    return 0
  fi
  git -C "$WORK_DIR" add -A
  guard_diff --cached
  msg="$(jq -r '.ci_fix.commit_message // "apply formatting fixes"' "$f")"
  git -C "$WORK_DIR" -c user.name="$APP_SLUG" -c user.email="$APP_SLUG@users.noreply.github.com" commit -q -m "[ci-fix] ${msg#\[ci-fix\] }"
  git_auth -C "$WORK_DIR" push origin "HEAD:refs/heads/$head"
  edit_labels pr "$PR" "ci-fix:attempted" ""
}

# ---------------------------------------------------------------- verifier
apply_verify() {
  local f; f="$(proposal_path verify)"; validate_and_guard verify "$f"
  local outcome title lbls num comment
  outcome="$(jq -r '.outcome' "$f")"
  if [ "$outcome" = "skipped" ]; then log "verifier skipped"; return 0; fi
  num=""
  if [ "$outcome" = "fail" ] && [ "$(jq '.bug != null' "$f")" = "true" ]; then
    title="$(jq -r '.bug.title' "$f")"
    jq -r '.bug.body' "$f" | sanitize >"$TMP/bug.md"
    lbls="$(jq -c '(.bug.labels // []) + ["bug", "status:backlog", "size:S"]' "$f" | filter_labels | csv)"
    lbls="${lbls:+$lbls,}factory:accepted"
    num="$(create_issue "$title" "$TMP/bug.md" "$lbls")"
  fi
  if [ -n "$PR" ]; then
    comment="$(jq -r '.pr_comment // .evidence_md' "$f")"
    { printf '%s\n' "$VERIFY_MARKER"; printf '%s\n' "$comment"; if [ -n "$num" ]; then printf '\nFiled #%s\n' "$num"; fi; } | sanitize >"$TMP/vc.md"
    upsert_comment "$PR" "$VERIFY_MARKER" "$TMP/vc.md"
  else
    log "no PR to comment on"
  fi
}

# ---------------------------------------------------------------- incident responder
apply_incident() {
  local f; f="$(proposal_path respond)"; validate_and_guard respond "$f"
  local count i sig hash marker title prio lbls existing
  count="$(jq '.incidents | length' "$f")"
  if [ "$count" -gt 5 ]; then warn "incident: capping at 5 issues"; count=5; fi
  for ((i = 0; i < count; i++)); do
    existing="$(jq -r ".incidents[$i].existing_issue // empty" "$f")"
    if [ -n "$existing" ]; then log "incident $i already tracked by #$existing"; continue; fi
    sig="$(jq -r ".incidents[$i].signature" "$f")"
    hash="$(printf '%s' "$sig" | sha256sum | cut -c1-12)"
    marker="<!-- factory:incident:$hash -->"
    title="$(jq -r ".incidents[$i].title" "$f")"
    prio="$(jq -r ".incidents[$i].priority" "$f")"
    { printf '%s\n' "$marker"; jq -r ".incidents[$i].body" "$f"; } | sanitize >"$TMP/inc.md"
    lbls="$(jq -c ".incidents[$i].labels + [\"bug\", \"status:backlog\", \"priority:$prio\"]" "$f" | filter_labels | csv)"
    lbls="${lbls:+$lbls,}factory:accepted"
    create_issue "$title" "$TMP/inc.md" "$lbls" "$marker" >/dev/null
  done
}

# ---------------------------------------------------------------- security triage
# sev_priority <severity>: critical|high -> 1, medium -> 2, anything else -> 3
sev_priority() { case "$1" in critical|high) printf 1 ;; medium) printf 2 ;; *) printf 3 ;; esac; }

apply_security() {
  local f sec; f="$(proposal_path triage)"; validate_and_guard triage "$f"
  sec="$INPUTS_DIR/security.json"
  [ -s "$sec" ] || die "security-triage apply needs $sec"
  local count i new_count=0 finding sig source existing kind entry sev prio agent_prio rel pkg pat hash marker title lbls needs_human
  count="$(jq '.findings | length' "$f")"
  for ((i = 0; i < count; i++)); do
    finding="$(jq -c ".findings[$i]" "$f")"
    existing="$(jq -r '.existing_issue // empty' <<<"$finding")"
    sig="$(jq -r '.signature' <<<"$finding")"
    if [ -n "$existing" ]; then log "security finding $i ($sig) already tracked by #$existing"; continue; fi
    if jq -e --arg s "$sig" 'any(.tracked_issues[]; .signature == $s)' "$sec" >/dev/null; then
      log "security finding $i ($sig) already has an open issue"; continue
    fi
    # The inputs are the source of truth for kind, severity and relationship, not the agent.
    entry="$(jq -c --arg s "$sig" '
      ((.code_scanning[] | select(.signature == $s)) | {kind: "code_scanning", severity: .security_severity}) //
      ((.dependabot[] | select(.signature == $s)) | {kind: "dependabot", severity: .max_severity, relationship, package, open_pr}) //
      ((.secret_scanning.types[] | select(.signature == $s)) | {kind: "secret_scanning", severity: "high"}) // empty' "$sec" | head -n1)"
    [ -n "$entry" ] || die "security finding $i: signature '$sig' is not in $sec"
    kind="$(jq -r '.kind' <<<"$entry")"
    source="$(jq -r '.source' <<<"$finding")"
    if [ "$source" != "$kind" ]; then warn "security finding $i: source '$source' differs from the inputs ('$kind'); using '$kind'"; fi
    if [ "$kind" = dependabot ] && [ -n "$(jq -r '.open_pr // empty' <<<"$entry")" ]; then
      log "security finding $i ($sig) has open Dependabot PR #$(jq -r '.open_pr' <<<"$entry")"; continue
    fi
    if [ "$new_count" -ge 5 ]; then log "security: 5 new issues this run; leaving $sig for the next run"; continue; fi
    new_count=$((new_count + 1))

    sev="$(jq -r '.severity // ""' <<<"$entry")"
    if [ "$kind" = secret_scanning ]; then prio=1; else prio="$(sev_priority "$sev")"; fi
    agent_prio="$(jq -r '.priority' <<<"$finding")"
    if [ "$agent_prio" != "$prio" ]; then warn "security finding $i: priority $agent_prio overridden to $prio (severity '${sev:-none}')"; fi

    needs_human=false
    if [ "$kind" = secret_scanning ]; then needs_human=true; fi
    if [ "$kind" = dependabot ]; then
      rel="$(jq -r '.relationship' <<<"$entry")"; pkg="$(jq -r '.package' <<<"$entry")"
      if [ "$rel" != direct ]; then needs_human=true; fi
      while IFS= read -r pat; do
        [ -n "$pat" ] || continue
        # shellcheck disable=SC2254
        case "$pkg" in $pat) needs_human=true ;; *) ;; esac
      done < <(jq -r '.lit_dependencies[]?' "$INPUTS_DIR/factory.json")
    fi

    lbls="$(jq -c --argjson nh "$needs_human" --arg p "$prio" \
      '.labels + ["bug", "security", "status:backlog", "priority:\($p)"] + (if $nh then ["needs-human"] else [] end)' <<<"$finding" | filter_labels | csv)"
    case ",$lbls," in *,risk:*) ;; *) lbls="${lbls:+$lbls,}risk:high" ;; esac
    lbls="${lbls:+$lbls,}factory:accepted"

    hash="$(printf '%s' "$sig" | sha256sum | cut -c1-12)"
    marker="<!-- factory:security:$hash -->"
    title="$(jq -r '.title' <<<"$finding")"
    { printf '%s\n' "$marker"; jq -r '.body' <<<"$finding"; printf '\n---\n_Factory run %s_\n' "$RUN_ID"; } | sanitize >"$TMP/sec.md"
    create_issue "$title" "$TMP/sec.md" "$lbls" "$marker" >/dev/null
  done

  local rcount num note
  rcount="$(jq '.resolved | length' "$f")"
  for ((i = 0; i < rcount; i++)); do
    num="$(jq -r ".resolved[$i].issue" "$f")"
    if ! jq -e --argjson n "$num" 'any(.tracked_issues[]; .number == $n and .signature == null and ((.labels | index("status:done")) | not))' "$sec" >/dev/null; then
      log "security resolved #$num: not a tracked issue with a closed alert; skipped"; continue
    fi
    note="$(jq -r ".resolved[$i].note" "$f")"
    { printf '%s\n' '<!-- factory:security:resolved -->'; printf '%s\n' "$note"; printf '\n---\n_Factory run %s_\n' "$RUN_ID"; } | sanitize >"$TMP/res.md"
    upsert_comment "$num" '<!-- factory:security:resolved -->' "$TMP/res.md"
    edit_labels issue "$num" "status:done" "status:backlog,status:plan-review,status:in-progress,status:in-review"
    gh issue close "$num" --repo "$TARGET_REPO" --reason completed >/dev/null
    log "security issue #$num resolved and closed"
  done
}

# ---------------------------------------------------------------- dispatch
if [ "$MODE" = "--auto" ]; then
  phases=()
  if [ -s "$OUT_DIR/phases_ok.txt" ]; then read -r -a phases <"$OUT_DIR/phases_ok.txt"; fi
  if [ ${#phases[@]} -eq 0 ]; then log "no successful phases to apply"; exit 0; fi
else
  phases=("$MODE")
fi

for phase in "${phases[@]}"; do
  case "$AGENT:$phase" in
    triage:triage) apply_triage ;;
    builder:research|bug-fixer:research) log "research has no side effects" ;;
    builder:plan|bug-fixer:plan) apply_plan ;;
    builder:implement|bug-fixer:implement) apply_implement ;;
    builder:revise|bug-fixer:revise) apply_revise ;;
    reviewer:review) apply_review ;;
    verifier:verify) apply_verify ;;
    incident-responder:respond) apply_incident ;;
    security-triage:triage) apply_security ;;
    *) die "no apply handler for $AGENT:$phase" ;;
  esac
done
