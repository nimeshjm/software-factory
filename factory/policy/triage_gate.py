"""Triage size and split normalisation. Pure."""

from __future__ import annotations

import re
from typing import Any

from .plan_gate import MAX_SPLIT_DEPTH, SPIKE, parse_split_depth

HUMAN_ONLY_LABELS = frozenset({
    "plan:approved", "factory:accepted", "ci-fix:attempted", "autonomy:dark",
    "autonomy:lit", "revise:requested", "revise:attempted", "merge:blocked",
})
PROTECTED_REMOVALS = frozenset({"needs-human", "plan:approved", "factory:accepted"})
TRUSTED_ASSOCS = frozenset({"OWNER", "COLLABORATOR", "MEMBER"})
TYPE_LABELS = frozenset({"feature", "enhancement", "chore", "bug", "performance"})
OVERSIZE_LABELS = frozenset({"size:M", "size:L"})
SPLIT_CLEAR_LABELS = ("status:backlog", "status:plan-review", "status:in-progress", "plan:approved")
MAX_NEW_ISSUES = 10
_CHILD_REF_RE = re.compile(r"\{child:(\d+)\}")


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def _append_note(comment: str | None, note: str) -> str:
    base = (comment or "").strip()
    if not base:
        return note
    if note in base:
        return base
    return f"{base}\n\n{note}"


def _label_names(raw: Any) -> list[str]:
    out: list[str] = []
    for item in raw or []:
        name = item.get("name") if isinstance(item, dict) else item
        if name is not None and str(name) != "":
            out.append(str(name))
    return out


def _is_trusted(issue: dict[str, Any]) -> bool:
    labels = _label_names(issue.get("labels"))
    return issue.get("authorAssociation") in TRUSTED_ASSOCS or "factory:accepted" in labels


def allowed_labels_from_config(cfg: dict[str, Any]) -> set[str]:
    """Return all valid label names defined under `cfg['labels']`."""
    groups = cfg.get("labels") or {}
    return {str(name) for group in groups.values() if isinstance(group, list) for name in group}


def _filter_add(raw: list[Any], allowed: set[str]) -> list[str]:
    return _dedupe([str(x) for x in raw if str(x) in allowed and str(x) not in HUMAN_ONLY_LABELS])


def _filter_remove(raw: list[Any]) -> list[str]:
    return _dedupe([
        str(x) for x in raw
        if str(x) not in PROTECTED_REMOVALS and not str(x).startswith("autonomy:")
    ])


def _normalize_split_child_labels(raw: list[Any], parent_labels: list[str], allowed: set[str]) -> list[str]:
    labels = [
        lbl for lbl in _filter_add(raw, allowed)
        if not lbl.startswith(("size:", "status:")) and lbl not in ("epic", "needs-human")
    ]
    labels.extend(["status:backlog", "size:S"])
    if not any(lbl in TYPE_LABELS for lbl in labels):
        ptype = next((lbl for lbl in parent_labels if lbl in TYPE_LABELS), None)
        if ptype:
            labels.append(ptype)
    if not any(lbl.startswith("priority:") for lbl in labels):
        pprio = next((lbl for lbl in parent_labels if lbl.startswith("priority:")), None)
        if pprio:
            labels.append(pprio)
    if not any(lbl.startswith("risk:") for lbl in labels):
        prisk = next((lbl for lbl in parent_labels if lbl.startswith("risk:")), None)
        if prisk:
            labels.append(prisk)
    if "security" in parent_labels and "security" not in labels and "security" in allowed:
        labels.append("security")
    labels.append("factory:accepted")
    return _dedupe(labels)


def _rewrite_child_refs(body: str, index_map: dict[int, int]) -> str:
    def _sub(match: re.Match[str]) -> str:
        old_idx = int(match.group(1))
        new_idx = index_map.get(old_idx)
        return f"{{child:{new_idx}}}" if new_idx is not None else "(unresolved)"

    return _CHILD_REF_RE.sub(_sub, body)


def normalize_triage(
    proposal: dict[str, Any],
    open_issues: list[dict[str, Any]],
    allowed_labels: set[str],
    *,
    issue_obj: dict[str, Any] | None = None,
    target_issue: int | None = None,
) -> dict[str, Any]:
    """Enforce size:S, split depth, author trust, and label invariants on a TriageProposal."""
    by_num: dict[int, dict[str, Any]] = {
        int(item["number"]): dict(item)
        for item in open_issues
        if item.get("number") is not None
    }
    if isinstance(issue_obj, dict) and issue_obj.get("number") is not None:
        by_num[int(issue_obj["number"])] = dict(issue_obj)

    warnings: list[str] = []
    raw_new = list(proposal.get("new_issues") or [])
    if len(raw_new) > MAX_NEW_ISSUES:
        warnings.append(f"triage: capping new issues at {MAX_NEW_ISSUES}")
        raw_new = raw_new[:MAX_NEW_ISSUES]

    children_by_parent: dict[int, list[int]] = {}
    for idx, item in enumerate(raw_new, 1):
        parent = item.get("parent")
        if parent is not None:
            children_by_parent.setdefault(int(parent), []).append(idx)

    valid_parents: dict[int, int] = {}
    rejected_parents: dict[int, str] = {}
    dropped_indices: set[int] = set()

    for parent, indices in children_by_parent.items():
        p_obj = by_num.get(parent)
        if p_obj is None:
            warnings.append(f"triage: split parent #{parent} not in open issues; dropped {len(indices)} child issue(s)")
            dropped_indices.update(indices)
            continue
        if not _is_trusted(p_obj):
            warnings.append(f"triage: split parent #{parent} is not trusted; dropped {len(indices)} child issue(s)")
            dropped_indices.update(indices)
            continue
        if len(indices) < 2:
            rejected_parents[parent] = (
                "Triage proposed fewer than 2 child issues; split into at least 2 size:S child issues "
                "or relabel size:S manually, then remove needs-human."
            )
            warnings.append(f"triage: split for #{parent} had < 2 children; held with needs-human")
            dropped_indices.update(indices)
            continue
        depth = parse_split_depth(p_obj.get("body"))
        if depth >= MAX_SPLIT_DEPTH:
            rejected_parents[parent] = (
                f"Split depth limit ({MAX_SPLIT_DEPTH}) reached; break this issue down manually, "
                "then remove needs-human."
            )
            warnings.append(f"triage: split for #{parent} exceeded split depth {MAX_SPLIT_DEPTH}; held with needs-human")
            dropped_indices.update(indices)
            continue
        valid_parents[parent] = depth + 1

    target_trusted = target_issue is not None and target_issue in by_num and _is_trusted(by_num[target_issue])
    surviving: list[dict[str, Any]] = []
    index_map: dict[int, int] = {}

    for old_idx, item in enumerate(raw_new, 1):
        if old_idx in dropped_indices:
            continue
        parent = item.get("parent")
        if parent is not None:
            pnum = int(parent)
            p_labels = _label_names(by_num[pnum].get("labels"))
            labels = _normalize_split_child_labels(item.get("labels") or [], p_labels, allowed_labels)
            depth_out: int | None = valid_parents[pnum]
        else:
            pnum = None
            labels = _filter_add(item.get("labels") or [], allowed_labels)
            if target_trusted and "factory:accepted" not in labels:
                labels.append("factory:accepted")
            if SPIKE not in labels and ("size:S" not in labels or any(x in OVERSIZE_LABELS for x in labels)):
                if "status:backlog" in labels:
                    labels = [x for x in labels if x != "status:backlog"]
                    warnings.append(
                        f"triage: stripped status:backlog from standalone new issue '{item.get('title', '')}' without size:S"
                    )
            depth_out = None
        index_map[old_idx] = len(surviving) + 1
        surviving.append({
            "title": str(item.get("title") or ""),
            "body": str(item.get("body") or ""),
            "labels": _dedupe(labels),
            "parent": pnum,
            "split_depth": depth_out,
        })

    for item in surviving:
        item["body"] = _rewrite_child_refs(item["body"], index_map)

    raw_issues = list(proposal.get("issues") or [])
    normalized_issues: list[dict[str, Any]] = []
    seen_nums: set[int] = set()

    def _normalize_issue_entry(num: int, entry: dict[str, Any]) -> dict[str, Any]:
        cur = by_num[num]
        cur_labels = _label_names(cur.get("labels"))
        comment = entry.get("comment")
        comment = str(comment) if comment is not None and str(comment) != "" else None

        if not _is_trusted(cur):
            return {
                "number": num,
                "labels_add": ["needs-human"],
                "labels_remove": [],
                "comment": comment,
            }

        labels_add = _filter_add(entry.get("labels_add") or [], allowed_labels)
        labels_remove = _filter_remove(entry.get("labels_remove") or [])

        if num in valid_parents:
            labels_add = _dedupe([
                x for x in labels_add if not x.startswith("status:") and x != "needs-human"
            ] + ["epic"])
            labels_remove = _dedupe([x for x in labels_remove if x != "epic"] + list(SPLIT_CLEAR_LABELS))
            return {
                "number": num,
                "labels_add": labels_add,
                "labels_remove": labels_remove,
                "comment": comment,
            }

        if num in rejected_parents:
            labels_add = _dedupe([x for x in labels_add if not x.startswith("status:") and x != "epic"] + ["needs-human"])
            labels_remove = _dedupe([x for x in labels_remove if x != "needs-human"] + list(SPLIT_CLEAR_LABELS))
            comment = _append_note(comment, rejected_parents[num])
            return {
                "number": num,
                "labels_add": labels_add,
                "labels_remove": labels_remove,
                "comment": comment,
            }

        if "epic" in labels_add:
            if "epic" in cur_labels:
                labels_add = [x for x in labels_add if x != "epic"]
            else:
                labels_add = _dedupe([x for x in labels_add if not x.startswith("status:") and x != "epic"] + ["needs-human"])
                labels_remove = _dedupe([x for x in labels_remove if x != "needs-human"] + list(SPLIT_CLEAR_LABELS))
                warnings.append(f"triage: stripped epic from #{num} without >= 2 new child issues; held with needs-human")
                comment = _append_note(
                    comment,
                    "Cannot apply epic without creating at least 2 new size:S child issues; "
                    "split into 2+ size:S child issues or relabel size:S manually, then remove needs-human.",
                )
                return {
                    "number": num,
                    "labels_add": labels_add,
                    "labels_remove": labels_remove,
                    "comment": comment,
                }

        if "size:S" in labels_add and not (set(labels_add) & OVERSIZE_LABELS):
            for oversize in sorted(OVERSIZE_LABELS):
                if oversize in cur_labels and oversize not in labels_remove:
                    labels_remove.append(oversize)

        final = (set(cur_labels) - set(labels_remove)) | set(labels_add)
        if "epic" not in final and SPIKE not in final and "needs-human" not in final:
            if final & OVERSIZE_LABELS:
                labels_add = _dedupe([x for x in labels_add if x != "status:backlog"] + ["needs-human"])
                if "status:backlog" in cur_labels and "status:backlog" not in labels_remove:
                    labels_remove.append("status:backlog")
                comment = _append_note(
                    comment,
                    "Larger than size:S without a split into size:S child issues; "
                    "split manually or re-run triage, then remove needs-human.",
                )
            elif "status:backlog" in final and "size:S" not in final:
                labels_add = _dedupe([x for x in labels_add if x != "status:backlog"] + ["needs-human"])
                if "status:backlog" in cur_labels and "status:backlog" not in labels_remove:
                    labels_remove.append("status:backlog")
                comment = _append_note(
                    comment,
                    "No size:S label assigned; confirm size:S or split into size:S child issues, "
                    "then remove needs-human.",
                )

        return {
            "number": num,
            "labels_add": labels_add,
            "labels_remove": labels_remove,
            "comment": comment,
        }

    for entry in raw_issues:
        num = int(entry["number"])
        if num not in by_num:
            warnings.append(f"triage: #{num} not in open issues; skipped")
            continue
        if num in seen_nums:
            continue
        seen_nums.add(num)
        normalized_issues.append(_normalize_issue_entry(num, entry))

    for parent in sorted(set(valid_parents) | set(rejected_parents)):
        if parent not in seen_nums:
            seen_nums.add(parent)
            normalized_issues.append(_normalize_issue_entry(parent, {"number": parent}))

    return {
        "issues": normalized_issues,
        "new_issues": surviving,
        "warnings": warnings,
        "summary": str(proposal.get("summary") or ""),
    }


def find_triage_refinement_targets(
    proposal: dict[str, Any],
    open_issues: list[dict[str, Any]],
    allowed_labels: set[str],
    *,
    issue_obj: dict[str, Any] | None = None,
    target_issue: int | None = None,
) -> list[dict[str, Any]]:
    """Return trusted, non-epic, non-spike, non-needs-human issues below depth cap that still need size:S or split."""
    by_num: dict[int, dict[str, Any]] = {
        int(item["number"]): dict(item)
        for item in open_issues
        if item.get("number") is not None
    }
    if isinstance(issue_obj, dict) and issue_obj.get("number") is not None:
        by_num[int(issue_obj["number"])] = dict(issue_obj)

    raw_new = list(proposal.get("new_issues") or [])[:MAX_NEW_ISSUES]
    children_by_parent: dict[int, list[int]] = {}
    for idx, item in enumerate(raw_new, 1):
        parent = item.get("parent")
        if parent is not None:
            children_by_parent.setdefault(int(parent), []).append(idx)

    valid_parents: set[int] = set()
    targets_by_num: dict[int, dict[str, Any]] = {}
    for parent, indices in children_by_parent.items():
        p_obj = by_num.get(parent)
        if p_obj is None or not _is_trusted(p_obj):
            continue
        if parse_split_depth(p_obj.get("body")) >= MAX_SPLIT_DEPTH:
            continue
        if len(indices) < 2:
            targets_by_num[parent] = {"number": parent, "reason": "invalid_split", "labels": []}
        else:
            valid_parents.add(parent)

    entries = list(proposal.get("issues") or [])
    seen_nums: set[int] = set()
    for entry in entries:
        if entry.get("number") is not None:
            seen_nums.add(int(entry["number"]))
    if target_issue is not None and int(target_issue) not in seen_nums and int(target_issue) in by_num:
        entries.append({"number": int(target_issue)})

    evaluated: set[int] = set()
    for entry in entries:
        if entry.get("number") is None:
            continue
        num = int(entry["number"])
        if num in evaluated or num not in by_num or num in valid_parents or num in targets_by_num:
            continue
        evaluated.add(num)
        cur = by_num[num]
        if not _is_trusted(cur) or parse_split_depth(cur.get("body")) >= MAX_SPLIT_DEPTH:
            continue
        cur_labels = _label_names(cur.get("labels"))
        labels_add = _filter_add(entry.get("labels_add") or [], allowed_labels)
        labels_remove = _filter_remove(entry.get("labels_remove") or [])
        if "size:S" in labels_add and not (set(labels_add) & OVERSIZE_LABELS):
            for oversize in sorted(OVERSIZE_LABELS):
                if oversize in cur_labels and oversize not in labels_remove:
                    labels_remove.append(oversize)
        final = (set(cur_labels) - set(labels_remove)) | set(labels_add)
        if "epic" in labels_add and "epic" not in cur_labels:
            if SPIKE not in final and "needs-human" not in final:
                targets_by_num[num] = {
                    "number": num,
                    "reason": "empty_epic",
                    "labels": sorted(set(cur_labels) & OVERSIZE_LABELS),
                }
            continue
        if "epic" in final or SPIKE in final or "needs-human" in final:
            continue
        oversize_present = sorted(final & OVERSIZE_LABELS)
        if oversize_present:
            targets_by_num[num] = {"number": num, "reason": "oversize", "labels": oversize_present}
        elif "status:backlog" in final and "size:S" not in final:
            targets_by_num[num] = {"number": num, "reason": "unsized", "labels": []}

    return [targets_by_num[n] for n in sorted(targets_by_num)]
