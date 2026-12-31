"""启动回扫：用 AI 主判定（规则兜底）重扫历史推文，补齐命中记录与错过的推送。

有效 AI 结论复用，尚未判定的历史帖子采用当前识别流程，面板记录随识别能力自愈。
补推送是用户确认的取舍：只补推 24 小时内发布且
从未有过推送尝试的错过公告，更早的只补记录不再推送（避免陈旧告警打扰）；已有
渠道尝试记录的推文仍归每轮轮询开头的补推扫描管，避免重复发送。
"""

from __future__ import annotations

import asyncio
import logging

from app.core.timeutil import hours_ago_iso
from app.repositories import notify_retry
from app.repositories import tweets as tweet_repo
from app.services import ai as ai_service
from app.services.classifier import classify_tweet
from app.services.notify import dispatch_hit_dedup, stored_match

log = logging.getLogger("rescan")

# 补推窗口：发布超过 24 小时的历史帖子不再通知，只补面板命中记录
PUSH_WINDOW_HOURS = 24
# 重扫范围与日志保留期一致（30 天）
SCAN_WINDOW_HOURS = 24 * 30

# 向后兼容旧内部名
_stored_match = stored_match


async def rescan_once(application) -> None:
    """启动时执行一次；与轮询共用 poll_lock 串行，避免与首轮轮询并发推送。"""
    async with application.state.poll_lock:
        cfg = application.state.cfg
        rules = application.state.rules
        try:
            # 1) 未命中及尚无 AI 结论的旧版候选共用主判定；有效结论复用，已推送记录不重判。
            #    复用仓库现成的 tweets_since 读路径，命中/推送候选在 Python 侧分筛：
            #    单账号推文表量级很小，不值得为此加新的 SQL 查询。
            rows = await tweet_repo.tweets_since(hours_ago_iso(SCAN_WINDOW_HOURS))
            rescanned = patched = 0
            ai_active = cfg.ai.enabled and cfg.ai.review
            with ai_service.ai_batch_breaker():
                for tw in rows:
                    if tw["notified"] == 1:
                        continue
                    verdict = tw.get("ai_verdict")
                    # 已落库的稳定 AI 结论无需重复写入或计入重扫数量（保留 matched=1 + miss 撤销与 matched=0 + hit 补齐）
                    if verdict == "miss" and tw["matched"] == 0:
                        continue
                    if verdict == "hit" and tw["matched"] == 1:
                        continue
                    if tw["matched"] == 1 and not ai_active and verdict not in ("hit", "miss"):
                        continue
                    rescanned += 1
                    was_matched = tw["matched"] == 1
                    try:
                        mres = await classify_tweet(cfg, application.state.client, tw, rules)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        log.exception("回扫判定异常：id=%s", tw.get("id"))
                        continue
                    if mres["matched"] and not was_matched:
                        patched += 1

            # 2) 补推：24 小时内命中但从未推送过的（重取一次以反映步骤 1 的新标记），
            #    按时间升序推送；已有渠道尝试记录的交给既有补推扫描，避免重复发送
            pushed = 0
            attempted = await notify_retry.attempted_tweet_ids()
            fresh = await tweet_repo.tweets_since(hours_ago_iso(PUSH_WINDOW_HOURS))
            for tw in sorted(fresh, key=lambda r: r["created_at"] or ""):
                if tw["matched"] != 1 or tw["notified"] != 0 or tw["id"] in attempted:
                    continue
                try:
                    if await dispatch_hit_dedup(cfg, application.state.client, tw, stored_match(tw)):
                        pushed += 1
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("回扫补推异常：id=%s", tw.get("id"))
            log.info("回扫完成：检查 %d 条，补命中 %d 条，补推 %d 条", rescanned, patched, pushed)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception(f"回扫任务异常: {e}")
