"""帖子列表 / 命中历史查询。"""

from __future__ import annotations

from app.core.config import Settings
from app.core.timeutil import hours_ago_iso
from app.repositories import tweets as tweet_repo
from app.schemas import TweetOut
from app.schemas.event import EventKind, EventPhase
from app.services import account_meta, events, review_state


async def _page(
    cfg: Settings | None,
    limit: int | None,
    before: str | None,
    since: str | None,
    matched: bool,
    kind: EventKind | None,
    phase: EventPhase | None,
    account: str | None,
    *,
    exclude_suppressed: bool = False,
) -> list[TweetOut]:
    if kind is not None or phase is not None or exclude_suppressed:
        # 账号条件直接下推到 SQL；有序可见集在 Python 按 before 锚点切片，避免二次无界 IN(...) 查询。
        raw_visible = await tweet_repo.tweet_page(None, None, since=since, matched=matched, account=account)
        anchor_row = next((row for row in raw_visible if row["id"] == before), None) if before is not None else None
        review_data = await review_state.state() if exclude_suppressed else None
        if exclude_suppressed and review_data is not None:
            suppressed = review_state.suppressed_from_state(review_data[0], review_data[1])
            visible = [row for row in raw_visible if row.get("ai_verdict") != "miss" and row["id"] not in suppressed]
        else:
            visible = raw_visible
        metadata = await events.annotations(visible, cfg, review_data=review_data)
        if kind is not None or phase is not None:
            visible = [
                row
                for row in visible
                if (kind is None or metadata[row["id"]]["kind"] == kind)
                and (phase is None or metadata[row["id"]]["phase"] == phase)
            ]
        if before is not None:
            if anchor_row is None:
                anchor_row = await tweet_repo.get_tweet(before)
            if anchor_row is None:
                rows = []
            else:
                anchor_key = (anchor_row["created_at"], anchor_row["id"])
                rows = [row for row in visible if (row["created_at"], row["id"]) < anchor_key]
        else:
            rows = visible
        if limit is not None:
            rows = rows[:limit]
    else:
        rows = await tweet_repo.tweet_page(limit, before, since=since, matched=matched, account=account)
        metadata = await events.annotations(rows, cfg)
    dtos = [
        TweetOut.model_validate({**row, "kind": metadata[row["id"]]["kind"], "phase": metadata[row["id"]]["phase"]})
        for row in rows
    ]
    await account_meta.enrich_tweets(dtos)
    return dtos


async def list_tweets(
    hours: float | None,
    cfg: Settings,
    limit: int | None = None,
    before: str | None = None,
    kind: EventKind | None = None,
    phase: EventPhase | None = None,
    account: str | None = None,
) -> list[TweetOut]:
    """时间窗口内的推文 DTO 列表；hours 为空时用配置的回看窗口。"""
    since = hours_ago_iso(hours if hours is not None else cfg.lookback_hours)
    return await _page(cfg, limit, before, since, False, kind, phase, account, exclude_suppressed=False)


async def list_hits(
    limit: int,
    before: str | None = None,
    cfg: Settings | None = None,
    kind: EventKind | None = None,
    phase: EventPhase | None = None,
    account: str | None = None,
) -> list[TweetOut]:
    """历史命中 DTO 列表（按发布时间倒序截断；自动排除已撤回与归类无关的误报）。"""
    return await _page(cfg, limit, before, None, True, kind, phase, account, exclude_suppressed=True)
