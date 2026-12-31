"""面板状态聚合：数据与字段与旧版 /api/status 完全一致（新增 ai 能力状态块）。"""

from app.core.config import RuleConfig, Settings
from app.core.security import collect_secrets, safe_error
from app.core.timeutil import hours_ago_iso
from app.integrations.ai import default_model
from app.integrations.notifiers import notifier_states
from app.integrations.sources import source_states
from app.repositories import healths as health_repo
from app.repositories import polls as poll_repo
from app.repositories import tweets as tweet_repo
from app.schemas import AiState, NotifierState, RuleInfo, SourceState, StatusOut, TweetOut
from app.services import account_meta, review_state


async def assemble_status(cfg: Settings, rules: list[RuleConfig]) -> StatusOut:
    """rules 为启用的原始规则配置（cfg.matcher.rules），仅用于展示字段。"""
    since = hours_ago_iso(cfg.lookback_hours)
    recent = [TweetOut.model_validate(t) for t in await tweet_repo.tweets_since(since)]
    await account_meta.enrich_tweets(recent)
    suppressed = await review_state.suppressed_ids()
    hits = [t for t in recent if t.matched and t.ai_verdict != "miss" and t.id not in suppressed]
    last_polls = await poll_repo.recent_polls(1)
    healths = await health_repo.get_healths()
    secrets = collect_secrets(cfg)
    source_rows = source_states(cfg, healths)
    for source in source_rows:
        if source.get("last_error"):
            source["last_error"] = safe_error(source["last_error"], secrets=secrets)
    ai = cfg.ai
    return StatusOut(
        demo=cfg.demo,
        debug=cfg.debug,
        access_protected=cfg.access_protected,
        env_mode=cfg.env_mode,
        site_name=cfg.site_name,
        avatar_mirror=cfg.avatar_mirror,
        config_file=cfg.config_file,
        accounts=cfg.accounts,
        poll_interval_minutes=cfg.poll_interval_minutes,
        lookback_hours=cfg.lookback_hours,
        last_poll_at=last_polls[0]["ts"] if last_polls else None,
        tweets_24h=len(recent),
        hit_count_24h=len(hits),
        latest_hit=hits[0] if hits else None,
        hits=hits,
        sources=[SourceState.model_validate(s) for s in source_rows],
        notifiers=[NotifierState.model_validate(n) for n in notifier_states(cfg)],
        ai=AiState(
            provider=ai.provider,
            model=default_model(ai),
            enabled=ai.enabled,
            review=ai.review,
        ),
        rules=[RuleInfo(name=r.name, patterns=r.all_patterns or []) for r in rules or [] if r.enabled],
    )
