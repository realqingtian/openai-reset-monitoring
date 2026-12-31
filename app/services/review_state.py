"""人工判断优先于自动分析，仅影响派生视图；保留原始 AI 结论与推送事实。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.core.timeutil import parse_time
from app.repositories import event_reviews
from app.schemas.event import ResetEventOut

ReviewState = tuple[dict[str, dict[str, Any]], dict[str, bool], list[dict[str, Any]]]


def state_from_reviews(reviews: list[dict[str, Any]]) -> ReviewState:
    overrides: dict[str, dict[str, Any]] = {}
    withdrawn: dict[str, bool] = {}
    for review in reviews:
        payload = review["payload"]
        source_ids = list(payload["source_ids"])
        if review["action"] == "classify":
            # 多帖事件人工标为完成时，只把终态完成阶段落到最后一条证据，避免把早先预告也改成完成导致拆分与重复计数。
            if payload["phase"] == "completed" and len(source_ids) > 1:
                before_evidence = payload.get("before", {}).get("evidence") or []
                before_map = {item["id"]: item for item in before_evidence if isinstance(item, dict) and item.get("id")}
                terminal_id = source_ids[-1]
                terminal_created = parse_time(before_map.get(terminal_id, {}).get("created_at"))
                for identifier in source_ids[:-1]:
                    prev = before_map.get(identifier, {})
                    prev_phase = prev.get("phase")
                    prev_created = parse_time(prev.get("created_at"))
                    if (
                        prev_phase == "completed"
                        and payload["kind"] == "quota"
                        and terminal_created is not None
                        and prev_created is not None
                        and timedelta(0) <= terminal_created - prev_created < timedelta(hours=6)
                    ):
                        overrides[identifier] = {
                            "kind": payload["kind"],
                            "phase": "completed",
                            "explicit": False,
                            "start": None,
                            "end": None,
                            "reason": "人工复核",
                            "manual": True,
                        }
                    else:
                        earlier_phase = prev_phase if prev_phase in {"scheduled", "unknown"} else "scheduled"
                        overrides[identifier] = {
                            "kind": payload["kind"],
                            "phase": earlier_phase,
                            "explicit": False,
                            "start": None,
                            "end": None,
                            "reason": "人工复核",
                            "manual": True,
                            "_preserve_non_completed": True,
                        }
                overrides[terminal_id] = {
                    "kind": payload["kind"],
                    "phase": "completed",
                    "explicit": False,
                    "start": None,
                    "end": None,
                    "reason": "人工复核",
                    "manual": True,
                }
            else:
                for identifier in source_ids:
                    overrides[identifier] = {
                        "kind": payload["kind"],
                        "phase": payload["phase"],
                        "explicit": False,
                        "start": None,
                        "end": None,
                        "reason": "人工复核",
                        "manual": True,
                    }
        elif review["action"] in {"withdraw", "restore"}:
            for identifier in source_ids:
                withdrawn[identifier] = review["action"] == "withdraw"
    return overrides, withdrawn, reviews


async def state(reviews: list[dict[str, Any]] | None = None) -> ReviewState:
    if reviews is None:
        reviews = await event_reviews.all_reviews()
    return state_from_reviews(reviews)


def active_merges(reviews: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按审计顺序回放生效中的人工合并；支持按源 ID 或合并后可见目标 ID 解除合并。"""
    active: list[dict[str, Any]] = []
    for review in reviews:
        if review["action"] == "merge":
            active = [m for m in active if m["event_id"] != review["event_id"]]
            active.append(review)
        elif review["action"] == "unmerge":
            explicit = set(review["payload"].get("unmerged_event_ids") or [])
            if explicit:
                active = [m for m in active if m["event_id"] not in explicit]
            else:
                event_id = review["event_id"]
                by_source = [m for m in active if m["event_id"] == event_id or event_id in m["payload"]["source_ids"]]
                if by_source:
                    drop = {id(m) for m in by_source}
                    active = [m for m in active if id(m) not in drop]
                else:
                    active = [m for m in active if m["payload"]["target_id"] != event_id]
    return active


def merge_events(groups: list[ResetEventOut], reviews: list[dict[str, Any]]) -> list[ResetEventOut]:
    for active_review in active_merges(reviews):
        source_ids = set(active_review["payload"]["source_ids"])
        target_id = active_review["payload"]["target_id"]
        source = next(
            (
                event
                for event in groups
                if event.id in source_ids or source_ids.intersection(s.id for s in event.evidence)
            ),
            None,
        )
        target = next(
            (event for event in groups if target_id == event.id or any(s.id == target_id for s in event.evidence)), None
        )
        if (
            not source
            or not target
            or source is target
            or source.account != target.account
            or source.kind != target.kind
        ):
            continue
        source_is_newer = source.updated_at > target.updated_at
        target.evidence = sorted(
            {s.id: s for s in [*target.evidence, *source.evidence]}.values(), key=lambda s: (s.created_at, s.id)
        )
        target.announced_at = min(target.announced_at, source.announced_at)
        target.updated_at = max(target.updated_at, source.updated_at)
        if source.completed_at or source.phase == "completed":
            if source.completed_at:
                target.completed_at = min(source.completed_at, target.completed_at or source.completed_at)
            target.phase = "completed"
        elif target.phase == "unknown" and source.phase == "scheduled":
            target.phase = "scheduled"
        if (
            source.window_start
            and source.window_end
            and (not target.window_start or not target.window_end or source_is_newer)
        ):
            target.window_start = source.window_start
            target.window_end = source.window_end
        groups.remove(source)
    return sorted(groups, key=lambda event: (event.updated_at, event.id), reverse=True)


async def apply_analysis(
    rows: list[dict[str, Any]],
    analysis: list[dict[str, Any]],
    collapse_merges: bool = False,
    *,
    review_data: ReviewState | None = None,
) -> tuple[list[dict[str, Any]], dict[str, bool]]:
    overrides, withdrawn, reviews = review_data if review_data is not None else await state()
    known = {event["id"]: event for event in analysis}
    for row in rows:
        identifier = row["id"]
        if withdrawn.get(identifier):
            known[identifier] = {
                "id": identifier,
                "kind": "other",
                "phase": "unknown",
                "explicit": False,
                "start": None,
                "end": None,
                "reason": "人工撤回",
            }
        elif identifier in overrides:
            override = overrides[identifier]
            if override.get("_preserve_non_completed"):
                base = known.get(identifier)
                if base is not None and base.get("phase") != "completed":
                    known[identifier] = {
                        **base,
                        "id": identifier,
                        "kind": override["kind"],
                        "reason": override["reason"],
                        "manual": True,
                    }
                else:
                    known[identifier] = {
                        "id": identifier,
                        **{k: v for k, v in override.items() if k != "_preserve_non_completed"},
                    }
            else:
                known[identifier] = {
                    "id": identifier,
                    **{k: v for k, v in override.items() if k != "_preserve_non_completed"},
                }
    if collapse_merges:
        by_id = {row["id"]: row for row in rows}
        parents: dict[str, str] = {}

        def root(identifier: str) -> str:
            parents.setdefault(identifier, identifier)
            while parents[identifier] != identifier:
                identifier = parents[identifier]
            return identifier

        for merge in active_merges(reviews):
            target = merge["payload"]["target_id"]
            if target not in by_id or target not in known:
                continue
            if withdrawn.get(target) or known[target]["kind"] == "other":
                continue
            target_account = by_id[target]["account"]
            target_kind = known[target]["kind"]
            for identifier in merge["payload"]["source_ids"]:
                if identifier not in by_id or identifier not in known:
                    continue
                if withdrawn.get(identifier) or known[identifier]["kind"] == "other":
                    continue
                # 与 merge_events 口径对齐：撤回、改为 other、或分类变化后不同账号/类型不再折叠。
                if by_id[identifier]["account"] != target_account or known[identifier]["kind"] != target_kind:
                    continue
                parents[root(identifier)] = root(target)
        components: dict[str, list[str]] = {}
        for identifier in parents:
            if (
                identifier in by_id
                and identifier in known
                and not withdrawn.get(identifier)
                and known[identifier]["kind"] != "other"
            ):
                components.setdefault(root(identifier), []).append(identifier)
        for identifiers in components.values():
            if len(identifiers) <= 1:
                continue
            completed = [
                identifier
                for identifier in identifiers
                if known[identifier]["kind"] == "quota" and known[identifier]["phase"] == "completed"
            ]
            scheduled = [identifier for identifier in identifiers if known[identifier]["phase"] == "scheduled"]
            if completed:
                keep = min(completed, key=lambda identifier: by_id[identifier]["created_at"])
            elif scheduled:
                keep = max(scheduled, key=lambda identifier: by_id[identifier]["created_at"])
            else:
                keep = max(identifiers, key=lambda identifier: by_id[identifier]["created_at"])
            for identifier in identifiers:
                if identifier != keep:
                    known[identifier] = {
                        **known[identifier],
                        "kind": "other",
                        "phase": "unknown",
                        "reason": "人工合并的关联证据",
                    }
    return list(known.values()), withdrawn


def suppressed_from_state(overrides: dict[str, dict[str, Any]], withdrawn: dict[str, bool]) -> set[str]:
    return {identifier for identifier, removed in withdrawn.items() if removed} | {
        identifier for identifier, metadata in overrides.items() if metadata["kind"] == "other"
    }


async def suppressed_ids(review_data: ReviewState | None = None) -> set[str]:
    overrides, withdrawn, _ = review_data if review_data is not None else await state()
    return suppressed_from_state(overrides, withdrawn)
