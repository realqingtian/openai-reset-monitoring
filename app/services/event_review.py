"""管理员纠错的验证与事件合并；审计理由仅管理员可读。"""

from __future__ import annotations

from datetime import datetime, timezone

from app.core.config import Settings
from app.core.errors import BizError
from app.core.timeutil import iso_utc
from app.repositories import event_reviews, tweets
from app.services import events, review_state

# 保持向后兼容导出；实际合并逻辑位于 review_state，避免 events <-> event_review 循环导入。
merge_events = review_state.merge_events


async def submit(cfg: Settings, body, actor: str) -> dict:
    review_data = await review_state.state()
    groups = await events.all_events(cfg, include_withdrawn=True, review_data=review_data)
    source = next(
        (
            event
            for event in groups
            if event.id == body.event_id or any(row.id == body.event_id for row in event.evidence)
        ),
        None,
    )
    if source is None:
        raise BizError(404, "事件不存在")
    source_ids = [row.id for row in sorted(source.evidence, key=lambda row: (row.created_at, row.id))]
    payload: dict = {
        "source_ids": source_ids,
        "before": source.model_dump(mode="json"),
        "kind": body.kind,
        "phase": body.phase,
        "target_id": body.target_id,
    }
    if body.action == "classify" and (body.kind is None or body.phase is None):
        raise BizError(400, "分类和阶段必填")
    if body.action == "merge":
        target = next((event for event in groups if event.id == body.target_id), None)
        if not target or target is source or target.account != source.account or target.kind != source.kind:
            raise BizError(400, "仅可合并同账号、同类型的两个独立事件")
        payload["target_id"] = target.id
    if body.action == "unmerge":
        current_merges = review_state.active_merges(review_data[2])
        matched_merges = [
            m for m in current_merges if body.event_id == m["event_id"] or body.event_id in m["payload"]["source_ids"]
        ]
        if not matched_merges:
            target_candidates = {body.event_id, source.id, *source_ids}
            matched_merges = [m for m in current_merges if m["payload"]["target_id"] in target_candidates]
        if not matched_merges:
            raise BizError(400, "该事件没有生效中的人工合并记录")
        payload["unmerged_event_ids"] = [m["event_id"] for m in matched_merges]
    identifier = await event_reviews.append(
        {
            "created_at": iso_utc(datetime.now(timezone.utc)),
            "actor": actor,
            "action": body.action,
            "event_id": body.event_id,
            "reason": body.reason.strip(),
            "payload": payload,
        },
        body.expected_revision,
    )
    return {"revision": identifier}


async def audit(limit: int) -> dict:
    _, withdrawn, rows = await review_state.state()
    ids = [identifier for identifier, removed in withdrawn.items() if removed]
    sources = await tweets.tweet_page(None, None, identifiers=ids) if ids else []
    return {
        "revision": rows[-1]["id"] if rows else 0,
        "items": list(reversed(rows))[:limit],
        "withdrawn": [
            {"id": row["id"], "account": row["account"], "created_at": row["created_at"], "text": row["text"]}
            for row in sources
        ],
    }
