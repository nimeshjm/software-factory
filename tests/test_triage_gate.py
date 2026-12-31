"""Unit tests for factory.policy.triage_gate and `factory.policy triage-normalize` CLI."""

from __future__ import annotations

import json
from pathlib import Path

from factory.policy import find_triage_refinement_targets, normalize_triage
from factory.policy.__main__ import main as policy_main
from factory.policy.triage_gate import allowed_labels_from_config

ROOT = Path(__file__).resolve().parent.parent


def _allowed() -> set[str]:
    cfg = json.loads((ROOT / "factory.config.json").read_text(encoding="utf-8"))
    return allowed_labels_from_config(cfg)


def test_valid_split_inherits_labels_remaps_children_and_marks_epic():
    allowed = _allowed()
    open_issues = [
        {
            "number": 100,
            "authorAssociation": "OWNER",
            "labels": ["enhancement", "priority:1", "risk:high", "size:L", "status:backlog", "security"],
            "body_excerpt": "Parent story",
        },
        {
            "number": 200,
            "authorAssociation": "OWNER",
            "labels": ["feature", "size:M"],
            "body_excerpt": "Another issue",
        },
    ]
    proposal = {
        "issues": [
            {
                "number": 100,
                "labels_add": ["status:backlog", "needs-human"],
                "labels_remove": ["needs-human", "plan:approved"],
                "comment": "Split into size:S slices.",
            },
        ],
        "new_issues": [
            {"title": "Dropped invalid parent", "body": "x", "labels": ["size:S"], "parent": 999},
            {
                "title": "Slice 1",
                "body": "Depends on: none",
                "labels": ["size:L", "status:in-progress", "epic", "needs-human", "plan:approved"],
                "parent": 100,
            },
            {
                "title": "Slice 2",
                "body": "Depends on {child:2} and {child:1}",
                "labels": ["bug", "priority:2", "risk:low", "size:M"],
                "parent": 100,
            },
        ],
        "summary": "split 100",
    }
    res = normalize_triage(proposal, open_issues, allowed)
    assert any("parent #999" in w for w in res["warnings"])
    assert len(res["new_issues"]) == 2
    c1, c2 = res["new_issues"]
    assert c1["parent"] == 100 and c1["split_depth"] == 1
    assert set(c1["labels"]) == {"status:backlog", "size:S", "enhancement", "priority:1", "risk:high", "security", "factory:accepted"}
    assert c2["parent"] == 100 and c2["split_depth"] == 1
    assert set(c2["labels"]) == {"status:backlog", "size:S", "bug", "priority:2", "risk:low", "security", "factory:accepted"}
    # Child indices remapped after child #1 (parent 999) was dropped: {child:2} -> {child:1}, {child:1} -> (unresolved)
    assert c2["body"] == "Depends on {child:1} and (unresolved)"

    parent_upd = res["issues"][0]
    assert parent_upd["number"] == 100
    assert parent_upd["labels_add"] == ["epic"]
    assert set(parent_upd["labels_remove"]) >= {"status:backlog", "status:plan-review", "status:in-progress", "plan:approved"}


def test_split_depth_uses_full_issue_body_and_blocks_at_depth_3():
    allowed = _allowed()
    open_issues = [
        {"number": 50, "authorAssociation": "OWNER", "labels": ["feature", "size:M"], "body_excerpt": "Short excerpt"},
        {"number": 51, "authorAssociation": "OWNER", "labels": ["feature", "size:M"], "body_excerpt": "Short excerpt"},
    ]
    issue_obj_d2 = {
        "number": 50,
        "authorAssociation": "OWNER",
        "labels": ["feature", "size:M", "status:backlog"],
        "body": ("x" * 600) + "\n<!-- factory:split-depth 2 -->",
    }
    proposal_d2 = {
        "issues": [],
        "new_issues": [
            {"title": "A", "body": "a", "labels": ["size:S"], "parent": 50},
            {"title": "B", "body": "b", "labels": ["size:S"], "parent": 50},
        ],
        "summary": "split depth 2->3",
    }
    res_d2 = normalize_triage(proposal_d2, open_issues, allowed, issue_obj=issue_obj_d2)
    assert len(res_d2["new_issues"]) == 2
    assert all(c["split_depth"] == 3 for c in res_d2["new_issues"])
    assert res_d2["issues"][0]["number"] == 50 and res_d2["issues"][0]["labels_add"] == ["epic"]

    issue_obj_d3 = {
        "number": 51,
        "authorAssociation": "OWNER",
        "labels": ["feature", "size:M", "status:backlog"],
        "body": ("x" * 600) + "\n<!-- factory:split-depth 3 -->",
    }
    proposal_d3 = {
        "issues": [],
        "new_issues": [
            {"title": "A", "body": "a", "labels": ["size:S"], "parent": 51},
            {"title": "B", "body": "b", "labels": ["size:S"], "parent": 51},
        ],
        "summary": "split depth 3 blocked",
    }
    res_d3 = normalize_triage(proposal_d3, open_issues, allowed, issue_obj=issue_obj_d3)
    assert res_d3["new_issues"] == []
    assert res_d3["issues"][0]["number"] == 51
    assert res_d3["issues"][0]["labels_add"] == ["needs-human"]
    assert "Split depth limit (3)" in (res_d3["issues"][0]["comment"] or "")


def test_invalid_split_fewer_than_two_children_holds_parent():
    res = normalize_triage(
        {
            "issues": [],
            "new_issues": [{"title": "Only one", "body": "a", "labels": ["size:S"], "parent": 10}],
            "summary": "bad split",
        },
        [{"number": 10, "authorAssociation": "OWNER", "labels": ["bug", "size:M", "status:backlog"], "body_excerpt": ""}],
        _allowed(),
    )
    assert res["new_issues"] == []
    assert res["issues"][0]["labels_add"] == ["needs-human"]
    assert "status:backlog" in res["issues"][0]["labels_remove"]
    assert "fewer than 2 child issues" in (res["issues"][0]["comment"] or "")


def test_untrusted_author_gets_needs_human_only():
    res = normalize_triage(
        {
            "issues": [{"number": 7, "labels_add": ["status:backlog", "size:S"], "labels_remove": ["needs-human"], "comment": "hi"}],
            "new_issues": [],
            "summary": "stranger",
        },
        [{"number": 7, "authorAssociation": "NONE", "labels": [], "body_excerpt": ""}],
        _allowed(),
    )
    assert res["issues"] == [{"number": 7, "labels_add": ["needs-human"], "labels_remove": [], "comment": "hi"}]


def test_downsizing_removes_oversize_and_blocks_unsplit_oversize_or_unsized():
    allowed = _allowed()
    open_issues = [
        {"number": 1, "authorAssociation": "OWNER", "labels": ["feature", "size:M", "status:backlog"], "body_excerpt": ""},
        {"number": 2, "authorAssociation": "OWNER", "labels": ["feature", "size:L", "status:backlog"], "body_excerpt": ""},
        {"number": 3, "authorAssociation": "OWNER", "labels": ["bug"], "body_excerpt": ""},
        {"number": 4, "authorAssociation": "OWNER", "labels": ["enhancement", "spike"], "body_excerpt": ""},
    ]
    res = normalize_triage(
        {
            "issues": [
                {"number": 1, "labels_add": ["size:S"], "labels_remove": [], "comment": "Actually small."},
                {"number": 2, "labels_add": ["risk:low"], "labels_remove": [], "comment": None},
                {"number": 3, "labels_add": ["status:backlog", "risk:low"], "labels_remove": [], "comment": None},
                {"number": 4, "labels_add": ["status:backlog", "risk:low"], "labels_remove": [], "comment": None},
            ],
            "new_issues": [],
            "summary": "refine",
        },
        open_issues,
        allowed,
    )
    i1, i2, i3, i4 = res["issues"]
    assert i1["labels_add"] == ["size:S"] and "size:M" in i1["labels_remove"]
    assert "needs-human" in i2["labels_add"] and "status:backlog" in i2["labels_remove"]
    assert "Larger than size:S" in (i2["comment"] or "")
    assert "needs-human" in i3["labels_add"] and "status:backlog" not in i3["labels_add"]
    assert "No size:S label assigned" in (i3["comment"] or "")
    # Spike exempt from size:S
    assert i4["labels_add"] == ["status:backlog", "risk:low"] and "needs-human" not in i4["labels_add"]


def test_standalone_new_issue_without_size_s_loses_status_backlog_and_cli(tmp_path, capsys):
    prop = tmp_path / "p.json"
    issues = tmp_path / "issues.json"
    prop.write_text(json.dumps({
        "issues": [],
        "new_issues": [
            {"title": "Seed 1", "body": "b", "labels": ["feature", "status:backlog", "risk:low", "size:M"], "parent": None},
            {"title": "Seed 2", "body": "b", "labels": ["enhancement", "status:backlog", "risk:low", "size:S"], "parent": None},
            {"title": "Seed 3", "body": "b", "labels": ["enhancement", "status:backlog", "risk:low", "spike"], "parent": None},
        ],
        "summary": "seeds",
    }))
    issues.write_text(json.dumps([
        {"number": 9, "authorAssociation": "OWNER", "labels": []},
    ]))
    rc = policy_main([
        "triage-normalize",
        "--proposal", str(prop),
        "--issues", str(issues),
        "--config", str(ROOT / "factory.config.json"),
        "--target-issue", "9",
    ])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    s1, s2, s3 = out["new_issues"]
    assert "status:backlog" not in s1["labels"] and "factory:accepted" in s1["labels"]
    assert "status:backlog" in s2["labels"] and "size:S" in s2["labels"]
    assert "status:backlog" in s3["labels"] and "spike" in s3["labels"]


def test_find_triage_refinement_targets_covers_oversize_unsized_invalid_and_skips():
    allowed = _allowed()
    open_issues = [
        {"number": 10, "authorAssociation": "OWNER", "labels": ["feature", "size:L", "status:backlog"], "body_excerpt": ""},
        {"number": 11, "authorAssociation": "OWNER", "labels": ["feature"], "body_excerpt": ""},
        {"number": 12, "authorAssociation": "OWNER", "labels": ["bug", "size:M"], "body_excerpt": ""},
        {"number": 13, "authorAssociation": "OWNER", "labels": ["feature", "size:S", "status:backlog"], "body_excerpt": ""},
        {"number": 14, "authorAssociation": "OWNER", "labels": ["enhancement", "spike", "status:backlog"], "body_excerpt": ""},
        {"number": 15, "authorAssociation": "OWNER", "labels": ["epic", "size:L"], "body_excerpt": ""},
        {"number": 16, "authorAssociation": "NONE", "labels": ["feature", "size:L", "status:backlog"], "body_excerpt": ""},
        {"number": 17, "authorAssociation": "OWNER", "labels": ["feature", "size:L", "status:backlog"], "body_excerpt": ""},
        {"number": 18, "authorAssociation": "OWNER", "labels": ["feature", "size:M", "status:backlog"], "body_excerpt": ""},
    ]
    issue_obj = {
        "number": 18,
        "authorAssociation": "OWNER",
        "labels": ["feature", "size:M", "status:backlog"],
        "body": "<!-- factory:split-depth 3 -->",
    }
    proposal = {
        "issues": [
            {"number": 10, "labels_add": ["size:L", "status:backlog"], "labels_remove": []},
            {"number": 11, "labels_add": ["status:backlog"], "labels_remove": []},
            {"number": 12, "labels_add": ["size:S"], "labels_remove": []},
            {"number": 13, "labels_add": ["risk:low"], "labels_remove": []},
            {"number": 14, "labels_add": ["risk:low"], "labels_remove": []},
            {"number": 15, "labels_add": [], "labels_remove": []},
            {"number": 16, "labels_add": ["status:backlog"], "labels_remove": []},
            {"number": 18, "labels_add": [], "labels_remove": []},
        ],
        "new_issues": [
            {"title": "Only one", "body": "a", "labels": ["size:S"], "parent": 17},
        ],
        "summary": "mixed",
    }
    targets = find_triage_refinement_targets(proposal, open_issues, allowed, issue_obj=issue_obj)
    assert targets == [
        {"number": 10, "reason": "oversize", "labels": ["size:L"]},
        {"number": 11, "reason": "unsized", "labels": []},
        {"number": 17, "reason": "invalid_split", "labels": []},
    ]

    # target_issue omitted from proposal.issues is still flagged when oversize or unsized
    omitted = find_triage_refinement_targets(
        {"issues": [], "new_issues": [], "summary": "empty"},
        [{"number": 102, "authorAssociation": "OWNER", "labels": ["feature", "size:L", "status:backlog"]}],
        allowed,
        target_issue=102,
    )
    assert omitted == [{"number": 102, "reason": "oversize", "labels": ["size:L"]}]

    omitted_unsized = find_triage_refinement_targets(
        {"issues": [], "new_issues": [], "summary": "empty"},
        [{"number": 103, "authorAssociation": "OWNER", "labels": ["feature", "status:backlog"]}],
        allowed,
        target_issue=103,
    )
    assert omitted_unsized == [{"number": 103, "reason": "unsized", "labels": []}]

    # Oversize without status:backlog, conflicting size:S+size:M, and invalid_split on untrusted/depth-3 parents
    edge_targets = find_triage_refinement_targets(
        {
            "issues": [
                {"number": 20, "labels_add": ["risk:low"], "labels_remove": []},
                {"number": 21, "labels_add": ["size:S", "size:M"], "labels_remove": []},
            ],
            "new_issues": [
                {"title": "Untrusted child", "body": "a", "labels": ["size:S"], "parent": 22},
                {"title": "Depth 3 child", "body": "b", "labels": ["size:S"], "parent": 23},
            ],
            "summary": "edges",
        },
        [
            {"number": 20, "authorAssociation": "OWNER", "labels": ["feature", "size:M"]},
            {"number": 21, "authorAssociation": "OWNER", "labels": ["feature", "size:M"]},
            {"number": 22, "authorAssociation": "NONE", "labels": ["feature", "size:L"]},
            {"number": 23, "authorAssociation": "OWNER", "labels": ["feature", "size:L"],
             "body": "<!-- factory:split-depth 3 -->"},
        ],
        allowed,
    )
    assert edge_targets == [
        {"number": 20, "reason": "oversize", "labels": ["size:M"]},
        {"number": 21, "reason": "oversize", "labels": ["size:M"]},
    ]


def test_empty_epic_without_children_is_stripped_and_held_with_needs_human():
    allowed = _allowed()
    open_issues = [
        {
            "number": 102,
            "authorAssociation": "OWNER",
            "labels": ["feature", "priority:2", "risk:low", "status:backlog"],
            "body_excerpt": "Parent story referencing existing issues.",
        }
    ]
    proposal = {
        "issues": [
            {
                "number": 102,
                "labels_add": ["epic"],
                "labels_remove": ["status:backlog"],
                "comment": "Tracking #10 and #11.",
            }
        ],
        "new_issues": [],
        "summary": "marked 102 as epic",
    }
    res = normalize_triage(proposal, open_issues, allowed, target_issue=102)
    upd = res["issues"][0]
    assert upd["number"] == 102
    assert upd["labels_add"] == ["needs-human"]
    assert "epic" not in upd["labels_add"]
    assert set(upd["labels_remove"]) >= {"status:backlog", "status:plan-review", "status:in-progress", "plan:approved"}
    assert "Cannot apply epic without creating at least 2 new size:S child issues" in (upd["comment"] or "")
    assert "Tracking #10 and #11." in (upd["comment"] or "")
    assert any("stripped epic from #102" in w for w in res["warnings"])


def test_epic_with_single_child_or_depth_cap_strips_epic_and_holds():
    allowed = _allowed()
    open_issues = [
        {"number": 60, "authorAssociation": "OWNER", "labels": ["feature", "size:M", "status:backlog"], "body_excerpt": ""},
        {"number": 61, "authorAssociation": "OWNER", "labels": ["feature", "size:M", "status:backlog"], "body_excerpt": ""},
    ]
    res_one = normalize_triage(
        {
            "issues": [{"number": 60, "labels_add": ["epic"], "labels_remove": ["status:backlog"], "comment": None}],
            "new_issues": [{"title": "Only child", "body": "a", "labels": ["size:S"], "parent": 60}],
            "summary": "one child",
        },
        open_issues,
        allowed,
    )
    u60 = res_one["issues"][0]
    assert u60["labels_add"] == ["needs-human"]
    assert "epic" not in u60["labels_add"]

    res_depth = normalize_triage(
        {
            "issues": [{"number": 61, "labels_add": ["epic"], "labels_remove": ["status:backlog"], "comment": None}],
            "new_issues": [
                {"title": "C1", "body": "a", "labels": ["size:S"], "parent": 61},
                {"title": "C2", "body": "b", "labels": ["size:S"], "parent": 61},
            ],
            "summary": "depth 3",
        },
        open_issues,
        allowed,
        issue_obj={
            "number": 61,
            "authorAssociation": "OWNER",
            "labels": ["feature", "size:M", "status:backlog"],
            "body": "<!-- factory:split-depth 3 -->",
        },
    )
    u61 = res_depth["issues"][0]
    assert u61["labels_add"] == ["needs-human"]
    assert "epic" not in u61["labels_add"]
    assert "Split depth limit (3)" in (u61["comment"] or "")


def test_redundant_epic_on_existing_epic_is_dropped_without_needs_human():
    allowed = _allowed()
    open_issues = [
        {"number": 70, "authorAssociation": "OWNER", "labels": ["epic", "feature", "priority:2"], "body_excerpt": ""},
    ]
    res = normalize_triage(
        {
            "issues": [{"number": 70, "labels_add": ["epic", "risk:low"], "labels_remove": [], "comment": "Updated risk."}],
            "new_issues": [],
            "summary": "existing epic",
        },
        open_issues,
        allowed,
    )
    u70 = res["issues"][0]
    assert u70["labels_add"] == ["risk:low"]
    assert "needs-human" not in u70["labels_add"]
    assert res["warnings"] == []


def test_find_triage_refinement_targets_flags_empty_epic():
    allowed = _allowed()
    open_issues = [
        {"number": 102, "authorAssociation": "OWNER", "labels": ["feature", "status:backlog"], "body_excerpt": ""},
        {"number": 103, "authorAssociation": "OWNER", "labels": ["epic", "feature"], "body_excerpt": ""},
        {"number": 104, "authorAssociation": "OWNER", "labels": ["feature", "size:L"], "body_excerpt": ""},
    ]
    targets = find_triage_refinement_targets(
        {
            "issues": [
                {"number": 102, "labels_add": ["epic"], "labels_remove": ["status:backlog"]},
                {"number": 103, "labels_add": ["epic"], "labels_remove": []},
                {"number": 104, "labels_add": ["epic", "needs-human"], "labels_remove": []},
            ],
            "new_issues": [],
            "summary": "empty epic",
        },
        open_issues,
        allowed,
    )
    assert targets == [{"number": 102, "reason": "empty_epic", "labels": []}]
