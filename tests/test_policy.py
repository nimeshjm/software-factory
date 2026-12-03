from factory.policy import author_gate, classify_autonomy, merge_policy, parse_depends_on, slug


def test_classify(factory_cfg):
    assert classify_autonomy(["test/a_test.py", "docs/x.md", "README.md", "src/ui.py"], factory_cfg) == "dark"
    assert classify_autonomy([{"path": "docs/a/b.md"}], factory_cfg) == "dark"
    assert classify_autonomy(["test/a.py", "src/index.py"], factory_cfg) == "lit"
    assert classify_autonomy([], factory_cfg) == "lit"
    assert classify_autonomy(["docs/a.md"], factory_cfg, ["@scope/types"]) == "lit"
    assert classify_autonomy(["docs/a.md"], factory_cfg, ["left-pad"]) == "dark"


def _pr(**kw):
    pr = {"number": 7, "title": "feat: x", "body": "Closes #3", "author": "factory-bot[bot]", "headRefName": "feat/3-x",
          "isDraft": False, "mergeable": "MERGEABLE",
          "files": [{"path": "docs/a.md", "additions": 10, "deletions": 2}],
          "checks": [{"name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"}],
          "reviews": [], "reviewThreads": [{"id": "1", "isResolved": True}]}
    pr.update(kw)
    return pr


def test_merge_dark_ok(factory_cfg):
    d = merge_policy(_pr(), factory_cfg, ["docs/a.md"], False, "pull_request")
    assert d.merge and d.reasons == ["autonomy:dark"]


def test_merge_blockers(factory_cfg):
    def blocked(pr, plan=("docs/a.md",), dep=False, trig="pull_request"):
        d = merge_policy(pr, factory_cfg, list(plan) if plan is not None else None, dep, trig)
        assert not d.merge
        return " | ".join(d.reasons)

    assert "CI not green" in blocked(_pr(checks=[{"name": "ci", "status": "COMPLETED", "conclusion": "FAILURE"}]))
    assert "no CI checks" in blocked(_pr(checks=[]))
    assert "unresolved" in blocked(_pr(reviewThreads=[{"id": "1", "isResolved": False}]))
    assert "Closes" in blocked(_pr(body="nothing"))
    assert "outside plan" in blocked(_pr(), plan=("other.md",))
    assert "no plan file list" in blocked(_pr(), plan=None)
    big = [{"path": f"docs/{i}.md", "additions": 1, "deletions": 0} for i in range(9)]
    assert "too many files" in blocked(_pr(files=big), plan=[f["path"] for f in big])
    assert "diff too large" in blocked(_pr(files=[{"path": "docs/a.md", "additions": 300, "deletions": 1}]))
    assert "draft" in blocked(_pr(isDraft=True))
    assert "diff too large: 301 lines > 300 (lockfiles and deleted files excluded)" in blocked(
        _pr(files=[{"path": "docs/a.md", "additions": 300, "deletions": 1}]))


def _lock_files(lock="package-lock.json", adds=250, dels=100):
    return [{"path": "package.json", "additions": 1, "deletions": 1},
            {"path": lock, "additions": adds, "deletions": dels}]


def test_merge_lockfiles_excluded_from_line_count(factory_cfg):
    def run(files, cfg=factory_cfg, **kw):
        plan = [f["path"] for f in files]
        return merge_policy(_pr(files=files, reviews=[{"author": "maintainer", "state": "APPROVED"}], **kw),
                            cfg, plan, False, "pull_request")

    d = run(_lock_files())
    assert d.merge, d.reasons
    d = run(_lock_files("web/yarn.lock"))
    assert d.merge, d.reasons
    # a non-lockfile of the same size is still blocked, with the new text
    d = run(_lock_files("src/data.json"))
    assert not d.merge and "diff too large: 352 lines > 300 (lockfiles and deleted files excluded)" in d.reasons
    # a name that merely ends in a lockfile name is not a lockfile
    assert not run(_lock_files("my-package-lock.json")).merge
    # lockfiles still count toward max_diff_files
    many = [{"path": f"sub{i}/package-lock.json", "additions": 500, "deletions": 0} for i in range(9)]
    d = run(many)
    assert not d.merge and d.reasons == ["too many files: 9 > 8 (deleted files excluded)"]


def test_merge_approved_field(factory_cfg):
    src = [{"path": "src/index.py", "additions": 400, "deletions": 0}]
    review = [{"author": "maintainer", "state": "APPROVED"}]
    d = merge_policy(_pr(files=src, reviews=review), factory_cfg, ["src/index.py"], False, "pull_request")
    assert not d.merge and d.approved  # approved, blocked by size
    d = merge_policy(_pr(files=src), factory_cfg, ["src/index.py"], False, "pull_request")
    assert not d.merge and not d.approved
    d = merge_policy(_pr(), factory_cfg, ["docs/a.md"], False, "pull_request")
    assert d.merge and d.approved
    d = merge_policy(_pr(isDraft=True), factory_cfg, ["docs/a.md"], False, "pull_request")
    assert not d.merge and d.approved  # dark


def test_merge_lit_needs_human(factory_cfg):
    files = [{"path": "src/index.py", "additions": 5, "deletions": 1}]
    assert not merge_policy(_pr(files=files), factory_cfg, ["src/index.py"], False, "pull_request").merge
    approved = _pr(files=files, reviews=[{"author": "maintainer", "state": "APPROVED"}])
    assert merge_policy(approved, factory_cfg, ["src/index.py"], False, "pull_request").merge
    bot = _pr(files=files, reviews=[{"author": "x[bot]", "state": "APPROVED"}])
    assert not merge_policy(bot, factory_cfg, ["src/index.py"], False, "pull_request").merge


def test_dependabot(factory_cfg):
    pr = _pr(title="Bump badlib from 3 to 4", headRefName="dependabot/npm_and_yarn/badlib-4", body="",
             author="dependabot[bot]", files=[{"path": "deps.lock", "additions": 1, "deletions": 1}],
             reviews=[{"author": "maintainer", "state": "APPROVED"}])
    assert "cron trigger" in " ".join(merge_policy(pr, factory_cfg, None, True, "pull_request").reasons)
    assert merge_policy(pr, factory_cfg, None, True, "cron").merge  # human approved, no plan or Closes needed
    factory_cfg2 = {**factory_cfg, "dark_paths": factory_cfg["dark_paths"] + ["deps.lock"]}
    pr2 = {**pr, "reviews": [], "title": "Bump left-pad from 1 to 2"}
    assert merge_policy(pr2, factory_cfg2, None, True, "cron").merge
    pr3 = {**pr, "reviews": []}  # lit dependency, no approval
    assert not merge_policy(pr3, factory_cfg2, None, True, "cron").merge


def test_author_gate():
    assert author_gate("OWNER", []) and author_gate("collaborator", [])
    assert not author_gate("NONE", []) and not author_gate(None, None)
    assert author_gate("NONE", ["factory:accepted"])


def test_slug():
    assert slug("Add /status endpoint (gated)!") == "add-status-endpoint-gated"
    assert slug("   ") == "change" and slug("!!!") == "change"
    assert len(slug("word " * 30)) <= 40 and not slug("word " * 30).endswith("-")


def test_parse_depends_on():
    assert parse_depends_on("x\nDepends on #12, #13 and #12\nfoo #99") == [12, 13]
    assert parse_depends_on("depends on #4\nDepends On #5") == [4, 5]
    assert parse_depends_on(None) == [] and parse_depends_on("see #3") == []


def test_policy_cli_and_validate_cli(tmp_path, capsys):
    import json
    from factory.policy.__main__ import main as policy_main
    from factory.schemas import main as schemas_main
    from factory.guards.output_guard import main as guard_main

    pr = {"number": 1, "title": "Docs", "body": "Closes #1", "author": "app/factory-bot", "headRefName": "feat/1-docs",
          "files": [{"path": "docs/a.md", "additions": 1, "deletions": 0}],
          "checks": [{"name": "ci", "status": "completed", "conclusion": "success"}], "reviewThreads": [], "reviews": []}
    factory = {"dark_paths": ["docs/**"], "lit_dependencies": [], "limits": {"max_diff_lines": 300, "max_diff_files": 8}}
    (tmp_path / "pr.json").write_text(json.dumps(pr))
    (tmp_path / "factory.json").write_text(json.dumps(factory))
    (tmp_path / "plan.json").write_text(json.dumps(["docs/a.md"]))
    assert policy_main(["classify-autonomy", "--pr", str(tmp_path / "pr.json"), "--factory", str(tmp_path / "factory.json")]) == 0
    assert capsys.readouterr().out.strip() == "dark"
    assert policy_main(["merge-policy", "--pr", str(tmp_path / "pr.json"), "--factory", str(tmp_path / "factory.json"),
                        "--plan-files", str(tmp_path / "plan.json"), "--trigger", "webhook"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["merge"] is True, out
    assert list(out) == ["merge", "reasons", "approved"] and out["approved"] is True

    good = {"issues": [], "new_issues": [], "summary": "ok"}
    (tmp_path / "p.json").write_text(json.dumps(good))
    assert schemas_main(["validate", "--agent", "triage", "--phase", "triage", "--file", str(tmp_path / "p.json")]) == 0
    (tmp_path / "bad.json").write_text(json.dumps({"issues": "nope"}))
    assert schemas_main(["validate", "--agent", "triage", "--phase", "triage", "--file", str(tmp_path / "bad.json")]) == 1

    (tmp_path / "clean.txt").write_text("mentions APP_TOKEN by name only")
    assert guard_main(["--file", str(tmp_path / "clean.txt")]) == 0
    (tmp_path / "leak.txt").write_text("hcaik_abc123")
    assert guard_main(["--file", str(tmp_path / "leak.txt")]) == 2


def test_always_lit_paths(factory_cfg):
    cfg = {**factory_cfg, "dark_paths": ["**"]}
    assert classify_autonomy(["docs/a.md"], cfg) == "dark"
    assert classify_autonomy(["factory.yml"], cfg) == "lit"
    assert classify_autonomy(["docs/a.md", "factory.yml"], cfg) == "lit"
    assert classify_autonomy([".github/workflows/x.yml"], cfg) == "lit"
    assert classify_autonomy([{"path": ".github/workflows/x.yml"}], cfg) == "lit"
    assert classify_autonomy(["sub/factory.yml"], cfg) == "dark"


def test_merge_uses_profile_dependency_files(factory_cfg):
    cfg = {**factory_cfg, "toolchain": {"dependency_files": ["*.lock"]}}
    pr = _pr(title="Bump left-pad from 1 to 2", headRefName="dependabot/x", body="", author="dependabot[bot]",
             files=[{"path": "deps.lock", "additions": 1, "deletions": 1}])
    assert not merge_policy(pr, cfg, None, True, "cron").merge  # not dark, no human review


def test_dark_dependency_bumps(factory_cfg):
    cfg = {**factory_cfg, "dark_dependency_bumps": True,
           "toolchain": {"dependency_files": ["package.json", "package-lock.json"]}}
    dep_files = [{"path": "package.json", "additions": 1, "deletions": 1},
                 {"path": "package-lock.json", "additions": 9, "deletions": 9}]
    assert classify_autonomy(dep_files, cfg, ["left-pad"]) == "dark"
    assert classify_autonomy(dep_files, cfg, ["badlib"]) == "lit"  # lit_dependencies still wins
    assert classify_autonomy(dep_files, cfg, ["@scope/x"]) == "lit"
    assert classify_autonomy(dep_files, cfg, []) == "lit"  # not a bump
    assert classify_autonomy(dep_files + [{"path": "src/a.ts"}], cfg, ["left-pad"]) == "lit"  # code outside deps
    assert classify_autonomy(dep_files, {**cfg, "dark_dependency_bumps": False}, ["left-pad"]) == "lit"
    assert classify_autonomy(dep_files, {**cfg, "toolchain": {}}, ["left-pad"]) == "lit"  # no dependency_files

    pr = _pr(title="Bump left-pad from 1 to 2", headRefName="dependabot/npm_and_yarn/left-pad-2", body="",
             author="dependabot[bot]", files=dep_files)
    assert merge_policy(pr, cfg, None, True, "cron").merge  # green CI, no human review needed
    red = {**pr, "checks": [{"name": "ci", "status": "COMPLETED", "conclusion": "FAILURE"}]}
    assert "CI not green" in " ".join(merge_policy(red, cfg, None, True, "cron").reasons)
    lit = {**pr, "title": "Bump badlib from 3 to 4"}
    assert "human APPROVED" in " ".join(merge_policy(lit, cfg, None, True, "cron").reasons)
    assert not merge_policy(pr, cfg, None, True, "pull_request").merge  # still cron only


def test_branch_command_is_deterministic(tmp_path, capsys):
    from factory.policy.__main__ import main as policy_main

    f = tmp_path / "issue.json"
    f.write_text('{"number": 104, "title": "Document GET /version in the README dashboard route table"}')
    assert policy_main(["branch", "--agent", "builder", "--issue", str(f)]) == 0
    assert capsys.readouterr().out.strip() == "feat/104-document-get-version-in-the-readme"
    assert policy_main(["branch", "--agent", "bug-fixer", "--issue", str(f)]) == 0
    assert capsys.readouterr().out.strip().startswith("fix/104-")


def test_merge_with_amigos(factory_cfg):
    files = [{"path": "src/index.py", "additions": 5, "deletions": 1}]
    cfg = {**factory_cfg, "amigos": {"product": ["Maintainer"], "development": [], "testing": ["tess"]}}

    def decide(reviews, author="factory-bot[bot]", cfg=cfg):
        return merge_policy(_pr(files=files, author=author, reviews=reviews), cfg, ["src/index.py"], False, "pull_request")

    assert decide([{"author": "maintainer", "state": "APPROVED"}]).merge
    assert decide([{"author": "TESS", "state": "APPROVED"}]).merge
    d = decide([{"author": "stranger", "state": "APPROVED"}])
    assert not d.merge and d.reasons == ["autonomy:lit requires an APPROVED review from a named amigo"]
    assert not decide([{"author": "maintainer", "state": "APPROVED"}], author="maintainer").merge
    assert not decide([{"author": "tess[bot]", "state": "APPROVED"}]).merge
    assert decide([{"author": "stranger", "state": "APPROVED"}], cfg=factory_cfg).merge
    assert decide([], cfg=factory_cfg).reasons == ["autonomy:lit requires a human APPROVED review"]


def test_merge_deleted_files_excluded_from_diff_counts(factory_cfg):
    approved = [{"author": "maintainer", "state": "APPROVED"}]

    def decide(files, plan=None, reviews=approved):
        plan_list = [f["path"] for f in files] if plan is None else plan
        return merge_policy(_pr(files=files, reviews=reviews), factory_cfg, plan_list, False, "pull_request")

    # 1. 3 DELETED files (777 deletions) + 7 MODIFIED files (28 lines) = 10 total files -> allowed
    deleted = [{"path": f"src/old{i}.py", "additions": 0, "deletions": 259, "changeType": "DELETED"} for i in range(3)]
    modified = [{"path": f"src/mod{i}.py", "additions": 2, "deletions": 2, "changeType": "MODIFIED"} for i in range(7)]
    d = decide(deleted + modified)
    assert d.merge, d.reasons

    # 2. REST-style status: "removed" and lowercase changeType: "deleted" are also excluded
    rest_deleted = [
        {"path": "src/r1.py", "additions": 0, "deletions": 400, "status": "removed"},
        {"path": "src/r2.py", "additions": 0, "deletions": 400, "changeType": "deleted"},
    ]
    eight_mod = [{"path": f"src/m{i}.py", "additions": 1, "deletions": 0, "changeType": "MODIFIED"} for i in range(8)]
    assert decide(rest_deleted + eight_mod).merge

    # 3. Non-deleted files still trigger both limits
    nine_mod = [{"path": f"src/m{i}.py", "additions": 1, "deletions": 0, "changeType": "MODIFIED"} for i in range(9)]
    d_files = decide(deleted + nine_mod)
    assert not d_files.merge and d_files.reasons == ["too many files: 9 > 8 (deleted files excluded)"]

    big_mod = [{"path": "src/big.py", "additions": 300, "deletions": 1, "changeType": "MODIFIED"}]
    d_lines = decide(deleted + big_mod)
    assert not d_lines.merge and d_lines.reasons == ["diff too large: 301 lines > 300 (lockfiles and deleted files excluded)"]

    # 4. plan_files still enforced for deleted files
    d_plan = decide(deleted + modified[:1], plan=[modified[0]["path"]] + [f["path"] for f in deleted[:2]])
    assert not d_plan.merge and "files outside plan: src/old2.py" in d_plan.reasons

    # 5. classify_autonomy still enforced for deleted files
    dark_edit = [{"path": "docs/a.md", "additions": 1, "deletions": 0, "changeType": "MODIFIED"}]
    lit_delete = [{"path": "src/old.py", "additions": 0, "deletions": 10, "changeType": "DELETED"}]
    d_lit = decide(dark_edit + lit_delete, reviews=[])
    assert not d_lit.merge and d_lit.reasons == ["autonomy:lit requires a human APPROVED review"]

    # 6. All-deleted PR: 10 deleted docs -> dark & merges; deleted src file without approval -> lit & blocked
    ten_dark_del = [{"path": f"docs/old{i}.md", "additions": 0, "deletions": 100, "changeType": "DELETED"} for i in range(10)]
    assert decide(ten_dark_del, reviews=[]).merge
    assert decide(lit_delete, reviews=[]).reasons == ["autonomy:lit requires a human APPROVED review"]

    # 7. Interaction with lockfiles: lockfile counts toward max_diff_files (not lines), deleted counts toward neither
    lock = [{"path": "package-lock.json", "additions": 500, "deletions": 0, "changeType": "MODIFIED"}]
    seven_src = [{"path": f"src/s{i}.py", "additions": 2, "deletions": 1, "changeType": "MODIFIED"} for i in range(7)]
    assert decide(deleted + lock + seven_src).merge
    eight_src = [{"path": f"src/s{i}.py", "additions": 2, "deletions": 1, "changeType": "MODIFIED"} for i in range(8)]
    d_lock_files = decide(deleted + lock + eight_src)
    assert not d_lock_files.merge and d_lock_files.reasons == ["too many files: 9 > 8 (deleted files excluded)"]


def test_fetch_pr_json_preserves_change_type(tmp_path, factory_cfg):
    import json
    import os
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    raw_pr = {
        "number": 153,
        "title": "Remove unused client (#116)",
        "body": "Summary\n\nCloses #116\n",
        "author": {"login": "factory-bot", "is_bot": True},
        "labels": [],
        "headRefName": "feat/116-remove-unused",
        "baseRefName": "main",
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "files": [
            {"path": "src/old.ts", "additions": 0, "deletions": 387, "changeType": "DELETED"},
            {"path": "src/env.ts", "additions": 1, "deletions": 4, "changeType": "MODIFIED"},
        ],
        "statusCheckRollup": [{"name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"}],
        "reviews": [{"author": {"login": "maintainer", "is_bot": False}, "state": "APPROVED"}],
    }
    raw_file = tmp_path / "raw_pr.json"
    raw_file.write_text(json.dumps(raw_pr))

    stub = f"""#!/usr/bin/env bash
case "$1 $2" in
  "pr view") cat "{raw_file}" ;;
  "pr diff") printf 'diff --git a/src/env.ts b/src/env.ts\\n' ;;
  "api graphql") printf '[]' ;;
  "api --paginate") printf '[]' ;;
  api*)
    if [[ "$*" == *"/reviews"* || "$*" == *"/comments"* ]]; then
      printf '[]'
    else
      printf 'CONTRIBUTOR'
    fi
    ;;
esac
"""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(stub)
    gh.chmod(0o755)

    env = {
        **os.environ,
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "TARGET_REPO": "owner/repo",
    }
    proc = subprocess.run(
        ["bash", "-c", "source scripts/lib.sh; fetch_pr_json 153"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    pr = json.loads(proc.stdout)
    assert pr["files"] == [
        {"path": "src/old.ts", "additions": 0, "deletions": 387, "changeType": "DELETED"},
        {"path": "src/env.ts", "additions": 1, "deletions": 4, "changeType": "MODIFIED"},
    ]
    decision = merge_policy(pr, factory_cfg, ["src/old.ts", "src/env.ts"], False, "pull_request")
    assert decision.merge, decision.reasons
