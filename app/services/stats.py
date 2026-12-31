"""命中历史仍独立统计；重置预测只使用完成事件与 AI 时间分析。"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.config import Settings
from app.core.timeutil import iso_utc, parse_time
from app.repositories import tweets as tweet_repo
from app.schemas import DayHitOut, StatsOut
from app.schemas.event import ResetEventOut
from app.schemas.forecast import ResetForecastOut
from app.services import events, reset_forecast, review_state

# 采样上限：保留期内命中量级远小于此，仅作防御
SAMPLE_LIMIT = 500
# 迷你时间线最多展示的命中点位数
SPARK_POINTS = 12


async def assemble_stats(
    cfg: Settings | None = None,
    *,
    precomputed_events: list[ResetEventOut] | None = None,
    precomputed_forecast: ResetForecastOut | None = None,
    review_data: review_state.ReviewState | None = None,
    matched_rows: list[dict[str, Any]] | None = None,
) -> StatsOut:
    resolved_review = await review_state.state() if review_data is None else review_data
    suppressed = review_state.suppressed_from_state(resolved_review[0], resolved_review[1])
    if matched_rows is not None:
        all_matched = matched_rows
        rows = all_matched[:SAMPLE_LIMIT]
    elif precomputed_events is None:
        # 复用单次匹配查询给命中采样与事件归组，减少热路径重复扫表。
        all_matched = await tweet_repo.tweet_page(None, None, matched=True)
        rows = all_matched[:SAMPLE_LIMIT]
    else:
        all_matched = None
        rows = await tweet_repo.matched_tweets(SAMPLE_LIMIT)
    # AI 判定无关及人工撤回/归类为无关的记录不进入命中与热力图采样。
    hits = [h for h in rows if h.get("ai_verdict") != "miss" and h["id"] not in suppressed]
    times = sorted(t for t in (parse_time(h["created_at"]) for h in hits) if t is not None)
    now = datetime.now(timezone.utc)
    forecast = precomputed_forecast if precomputed_forecast is not None else await reset_forecast.snapshot(cfg, now)
    avg = forecast.median_interval_hours
    last = times[-1] if times else None
    daily = Counter(t.date().isoformat() for t in times)
    independent = (
        precomputed_events
        if precomputed_events is not None
        else await events.all_events(cfg, review_data=resolved_review, rows=all_matched)
    )
    cutoff = iso_utc(now - timedelta(days=30))
    return StatsOut(
        total_hits=len(times),
        hits_30d=sum(1 for t in times if t >= now - timedelta(days=30)),
        completed_events_30d=sum(
            e.kind == "quota" and e.phase == "completed" and (e.completed_at or "") >= cutoff for e in independent
        ),
        card_events_30d=sum(e.kind == "card" and e.announced_at >= cutoff for e in independent),
        avg_interval_hours=round(avg, 1) if avg else None,
        last_hit_at=iso_utc(last) if last else None,
        next_expected_at=forecast.expected_at,
        forecast=forecast,
        since=iso_utc(times[0]) if times else None,
        recent_hits=[iso_utc(t) for t in times[-SPARK_POINTS:]],
        daily_hits=[DayHitOut(day=d, count=n) for d, n in sorted(daily.items())],
    )
