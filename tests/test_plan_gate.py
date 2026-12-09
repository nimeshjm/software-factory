import json

import pytest
from pydantic import ValidationError

from factory.policy import parse_split_depth, plan_gate
from factory.policy.__main__ import main as policy_main
from factory.schemas.target_profile import Amigos, PlanReview, TargetProfile


def test_defaults():
    p = TargetProfile()
    assert p.limits.max_context_chars == 60000
    assert p.amigos.all() == [] and p.amigos.two_hats() == {}
    assert p.plan_review.hold_on == ["risk:high"]


def test_login_validation():
    a = Amigos(product=["Alice", "alice", "bob-1"], development=["ALICE"], testing=[])
    assert a.product == ["alice", "bob-1"]
    assert a.all() == ["alice", "bob-1"]
    assert a.two_hats() == {"alice": ["product", "development"]}
    for bad in ["-a", "a-", "a--b", "a b", "", "x" * 40, "a_b"]:
        with pytest.raises(ValidationError):
            Amigos(product=[bad])
    with pytest.raises(ValidationError):
        Amigos(testing=[f"u{i}" for i in range(11)])
    assert len(Amigos(testing=[f"u{i}" for i in range(10)]).testing) == 10
    with pytest.raises(ValidationError):
        Amigos(owner=["x"])


def test_two_hats_across_roles():
    a = Amigos(product=["a", "b"], development=["b"], testing=["c", "b", "a"])
    assert a.two_hats() == {"a": ["product", "testing"], "b": ["product", "development", "testing"]}
    assert a.all() == ["a", "b", "c"]


@pytest.mark.parametrize("bad", ["plan:approved", "needs-human", "status:backlog", "", "  "])
def test_hold_on_rejects(bad):
    with pytest.raises(ValidationError):
        PlanReview(hold_on=[bad])


def test_hold_on_limit():
    with pytest.raises(ValidationError):
        PlanReview(hold_on=[f"l{i}" for i in range(21)])
    assert PlanReview(hold_on=[]).hold_on == []


def test_plan_gate_truth_table():
    prof = {"plan_review": {"hold_on": ["risk:high"]}}
    assert plan_gate([], prof, False).hold is False
    d = plan_gate(["risk:high"], prof, False)
    assert d.hold and d.reasons == ["label:risk:high"]
    assert not plan_gate(["risk:high", "plan:approved"], prof, False).hold
    d = plan_gate(["risk:high", "plan:approved"], prof, True)
    assert d.hold and d.reasons == ["needs_human"]
    d = plan_gate(["risk:high"], prof, True)
    assert d.reasons == ["needs_human", "label:risk:high"]
    custom = {"plan_review": {"hold_on": ["size:L"]}}
    assert plan_gate(["size:L"], custom, False).reasons == ["label:size:L"]
    assert not plan_gate(["risk:high"], custom, False).hold
    assert plan_gate(["risk:high"], {}, False).hold  # defaults when plan_review is absent
    assert plan_gate(["size:L"], TargetProfile(plan_review={"hold_on": ["size:L"]}), False).hold


def _write(tmp_path, name, obj):
    p = tmp_path / name
    p.write_text(json.dumps(obj))
    return str(p)


def test_plan_gate_cli(tmp_path, capsys):
    factory = _write(tmp_path, "factory.json", {"plan_review": {"hold_on": ["risk:high"]}})
    plan = _write(tmp_path, "proposal.json", {"needs_human": False, "files": ["a.py"]})
    issue = _write(tmp_path, "issue.json", {"labels": [{"name": "risk:high"}, "feature"]})
    assert policy_main(["plan-gate", "--issue", issue, "--factory", factory, "--plan", plan]) == 0
    assert json.loads(capsys.readouterr().out) == {"hold": True, "reasons": ["label:risk:high"]}
    issue = _write(tmp_path, "issue.json", {"labels": ["risk:high", "plan:approved"]})
    policy_main(["plan-gate", "--issue", issue, "--factory", factory, "--plan", plan])
    assert json.loads(capsys.readouterr().out) == {"hold": False, "reasons": []}
    nh = _write(tmp_path, "nh.json", {"needs_human": True, "files": ["a.py"]})
    policy_main(["plan-gate", "--issue", str(tmp_path / "missing.json"), "--factory", factory, "--plan", nh])
    assert json.loads(capsys.readouterr().out) == {"hold": True, "reasons": ["needs_human"]}


def test_amigos_cli(tmp_path, capsys):
    factory = _write(tmp_path, "factory.json", {"amigos": {"product": ["Ann"], "development": ["bo", "ann"]}})
    assert policy_main(["amigos", "--factory", factory]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "product": ["ann"], "development": ["bo", "ann"], "testing": [],
        "two_hats": {"ann": ["product", "development"]}, "any": True}
    policy_main(["amigos", "--factory", _write(tmp_path, "empty.json", {})])
    assert json.loads(capsys.readouterr().out)["any"] is False


def test_plan_gate_protected_files():
    prof = {"plan_review": {"hold_on": ["risk:high"]}, "protected": {"paths": ["package.json", "infra/**"]}}
    files = ["src/a.py", "package.json", ".github/workflows/ci.yml", "factory.yml", "infra/x/y.tf", ".git/config"]
    d = plan_gate([], prof, False, files)
    assert d.hold and d.reasons == ["protected:package.json", "protected:.github/workflows/ci.yml",
                                    "protected:factory.yml", "protected:infra/x/y.tf", "protected:.git/config",
                                    "oversize_plan"]
    assert plan_gate([], prof, False, ["package.json", ".git/config"]).reasons == [
        "protected:package.json", "protected:.git/config"]
    d = plan_gate(["risk:high", "plan:approved"], prof, False, ["package.json"])
    assert d.hold and d.reasons == ["protected:package.json"]  # approval does not lift it
    d = plan_gate(["risk:high"], prof, True, ["package.json"])
    assert d.reasons == ["needs_human", "protected:package.json", "label:risk:high"]
    assert not plan_gate([], prof, False, ["src/a.py"]).hold
    assert not plan_gate([], {}, False, ["package.json"]).hold  # only the baseline without a profile
    assert plan_gate([], TargetProfile(protected={"paths": ["package.json"]}), False, ["package.json"]).hold
    assert plan_gate([], {}, False, ["./factory.yml"]).reasons == ["protected:./factory.yml"]


def test_plan_gate_cli_files(tmp_path, capsys):
    factory = _write(tmp_path, "factory.json", {"protected": {"paths": ["package.json"]}})
    plan = _write(tmp_path, "proposal.json", {"needs_human": False, "files": ["a.py", "package.json"]})
    policy_main(["plan-gate", "--factory", factory, "--plan", plan])
    assert json.loads(capsys.readouterr().out) == {"hold": True, "reasons": ["protected:package.json"]}


def test_baseline_globs_match_tool_guard():
    from factory.guards.tool_guard import BASELINE_PATH_RULES
    from factory.policy.protected import BASELINE_GLOBS

    assert tuple(g for _r, g, _t, _d in BASELINE_PATH_RULES) == BASELINE_GLOBS


def test_empty_plan_holds_even_when_approved_but_not_for_a_spike(tmp_path, capsys):
    factory = _write(tmp_path, "factory.json", {"plan_review": {"hold_on": ["risk:high"]}})
    plan = _write(tmp_path, "proposal.json", {"needs_human": False, "files": []})
    issue = _write(tmp_path, "issue.json", {"labels": ["risk:low"]})
    policy_main(["plan-gate", "--issue", issue, "--factory", factory, "--plan", plan])
    assert json.loads(capsys.readouterr().out) == {"hold": True, "reasons": ["empty_plan"]}
    issue = _write(tmp_path, "issue.json", {"labels": ["risk:high", "plan:approved"]})
    policy_main(["plan-gate", "--issue", issue, "--factory", factory, "--plan", plan])
    assert json.loads(capsys.readouterr().out) == {"hold": True, "reasons": ["empty_plan"]}
    issue = _write(tmp_path, "issue.json", {"labels": ["spike", "risk:low"]})
    policy_main(["plan-gate", "--issue", issue, "--factory", factory, "--plan", plan])
    assert json.loads(capsys.readouterr().out) == {"hold": False, "reasons": []}
    assert plan_gate(["risk:low"], {}, False).hold is False  # files not passed: no empty check


def test_oversize_plan_holds_even_when_approved_but_not_for_spike():
    assert not plan_gate(["risk:low"], {}, False, ["a.py", "b.py", "c.py"]).hold
    d = plan_gate(["risk:low"], {}, False, ["a.py", "b.py", "c.py", "d.py"])
    assert d.hold and d.reasons == ["oversize_plan"]
    d_app = plan_gate(["risk:high", "plan:approved"], {}, False, ["a.py", "b.py", "c.py", "d.py"])
    assert d_app.hold and d_app.reasons == ["oversize_plan"]
    assert not plan_gate(["risk:low"], {"limits": {"max_plan_files": 4}}, False, ["a.py", "b.py", "c.py", "d.py"]).hold
    assert not plan_gate(["spike", "risk:low"], {}, False, ["a", "b", "c", "d"]).hold


def test_split_plan_policy_and_depth():
    for depth in (0, 1, 2):
        d = plan_gate(["risk:high"], {}, False, [], split_count=2, split_depth=depth)
        assert d.hold and d.reasons == ["split_to_small"]
    d_one = plan_gate(["risk:low"], {}, False, [], split_count=1, split_depth=0)
    assert d_one.hold and d_one.reasons == ["invalid_split"]
    d_deep = plan_gate(["risk:low"], {}, False, [], split_count=2, split_depth=3)
    assert d_deep.hold and d_deep.reasons == ["split_depth_exceeded"]
    d_nh = plan_gate(["risk:high"], {}, True, [], split_count=2, split_depth=0)
    assert d_nh.hold and d_nh.reasons == ["needs_human", "split_to_small"]
    assert parse_split_depth(None) == 0
    assert parse_split_depth("plain body") == 0
    assert parse_split_depth("Part of #1\n<!-- factory:split-depth 2 -->") == 2


def test_plan_gate_cli_split_and_depth(tmp_path, capsys):
    factory = _write(tmp_path, "factory.json", {"plan_review": {"hold_on": ["risk:high"]}})
    split_plan = _write(tmp_path, "split.json", {
        "needs_human": False,
        "files": [],
        "split_issues": [{"title": "A", "body": "a", "labels": []}, {"title": "B", "body": "b", "labels": []}],
    })
    issue_d1 = _write(tmp_path, "i1.json", {"labels": ["risk:high"], "body": "<!-- factory:split-depth 1 -->"})
    assert policy_main(["plan-gate", "--issue", issue_d1, "--factory", factory, "--plan", split_plan]) == 0
    assert json.loads(capsys.readouterr().out) == {"hold": True, "reasons": ["split_to_small"]}

    issue_d3 = _write(tmp_path, "i3.json", {"labels": ["risk:low"], "body": "<!-- factory:split-depth 3 -->"})
    assert policy_main(["plan-gate", "--issue", issue_d3, "--factory", factory, "--plan", split_plan]) == 0
    assert json.loads(capsys.readouterr().out) == {"hold": True, "reasons": ["split_depth_exceeded"]}
