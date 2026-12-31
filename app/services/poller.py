"""轮询调度：定时拉取账号时间线 → 去重入库 → AI 主判定（规则兜底）→ 命中则全渠道推送；
渠道失败的命中由每轮开头的补推扫描按渠道重发（成功渠道不重发）。
每轮结束后交由 source_watch 评估数据源健康（连续失败自告警）。"""

from __future__ import annotations

import asyncio
import logging
import time

from app.core.security import safe_error
from app.core.timeutil import hours_ago_iso
from app.integrations import notifiers
from app.integrations.sources import fetch_with_failover
from app.repositories import notify_retry
from app.repositories import polls as poll_repo
from app.repositories import tweets as tweet_repo
from app.services import (
    account_meta,
    forecast_history,
    reset_forecast,
    review_state,
    source_watch,
    subscriptions,
)
from app.services import ai as ai_service
from app.services.classifier import classify_tweet
from app.services.notify import dispatch_hit_dedup, push_extra, stored_match

log = logging.getLogger("poller")


async def _retry_failed_pushes(app):
    """补推扫描：窗口内命中但未全部送达的推文，只向最近一次失败的渠道重发。

    成功过的渠道不重发，避免重复打扰；失败渠道后来被停用/解配置时视为完成，
    防止候选被无限扫描。命中时未配置任何渠道的推文没有尝试记录，不参与补推。
    """
    cfg = app.state.cfg
    window_start = hours_ago_iso(cfg.lookback_hours)
    attempted = await notify_retry.attempted_tweet_ids()
    suppressed = await review_state.suppressed_ids()
    for tw in await notify_retry.retry_candidates(window_start, attempted):
        if tw.get("ai_verdict") == "miss" or tw["id"] in suppressed:
            continue
        try:
            failed = [ch for ch, ok in (await notify_retry.latest_channel_results(tw["id"])).items() if not ok]
            if not failed:
                await tweet_repo.mark_notified(tw["id"])
                continue
            mres = stored_match(tw)
            # 与首次推送同一套附件（译文走缓存）：保证失败渠道收到的内容与其他渠道一致
            extra = await push_extra(cfg, app.state.client, tw)
            results = await notifiers.dispatch_hit(cfg, app.state.client, tw, mres, only_channels=failed, extra=extra)
            if not results or all(r["ok"] for r in results):
                await tweet_repo.mark_notified(tw["id"])
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("补推推文异常：id=%s", tw.get("id"))


async def _run_post_poll_tasks(cfg, client) -> None:
    """轮询锁释放后执行的衍生任务：预测刷新、预测记录归档与访客订阅入队，互不阻断。"""
    for label, coro in (
        ("预测刷新", reset_forecast.refresh(cfg, client)),
        ("预测归档", forecast_history.capture(cfg)),
        ("访客订阅入队", subscriptions.queue_events(cfg)),
    ):
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("轮询后置任务异常（%s），不影响公告通知", label)


async def run_poll(app) -> dict:
    """执行一轮全部账号的检查，返回健康摘要供 source_watch 判定。

    ok=True 要求所有「实际发起了数据源请求」的账号都成功；没配置任何源的账号
    不参与判定（空跑不是故障）。手动 /api/poll-now 也走这里，但其返回值不进入
    自监控计数——只有 poll_loop 里的定时轮询才调用 observe。
    """
    cfg = app.state.cfg
    rules = app.state.rules
    summary: dict = {"ok": True, "accounts": list(cfg.accounts), "failed_accounts": [], "errors": []}
    async with app.state.poll_lock:
        await _retry_failed_pushes(app)
        with ai_service.ai_batch_breaker():
            for account in cfg.accounts:
                try:
                    backfill = not await tweet_repo.account_has_tweets(account)
                    tweets, meta, used, attempts = await fetch_with_failover(app.state, account, backfill=backfill)
                    for a in attempts:
                        await poll_repo.log_poll(
                            account,
                            a["source"],
                            a["state"] == "ok",
                            a.get("count", 0),
                            a.get("error"),
                            a.get("latency_ms"),
                        )
                    if used is None:
                        await poll_repo.log_poll(account, "(all)", False, 0, "所有已启用数据源均失败或未配置", None)
                        # attempts 非空说明源已配置且确实尝试过——真失败；为空说明压根没配置，不算
                        if attempts:
                            summary["failed_accounts"].append(account)
                            summary["errors"].extend(a["error"] for a in attempts if a.get("error"))
                        log.warning("账号 @%s 所有数据源失败或未配置", account)
                        continue
                    # 顺带刷新账号昵称/头像缓存（提取不到时内部直接跳过，不影响本轮）
                    await account_meta.upsert_from_source(account, meta)
                    window_start = hours_ago_iso(cfg.lookback_hours)
                    new_count = 0
                    for tw in tweets:
                        tw["account"] = account
                        try:
                            if not await tweet_repo.upsert_tweet(tw):
                                continue
                            new_count += 1
                            mres = await classify_tweet(cfg, app.state.client, tw, rules)
                            if not mres["matched"]:
                                continue
                            # 只对时间窗口内的新推文推送告警，避免首次回填历史时误扰
                            if tw["created_at"] >= window_start:
                                await dispatch_hit_dedup(cfg, app.state.client, tw, mres)
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            log.exception("处理推文异常：account=@%s id=%s", account, tw.get("id"))
                    log.info("账号 @%s 检查完成：来源=%s 新推文=%d 总抓取=%d", account, used, new_count, len(tweets))
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    err = safe_error(f"{type(e).__name__}: {e}", cfg) or type(e).__name__
                    log.error("账号 @%s 轮询异常：%s", account, err)
                    summary["failed_accounts"].append(account)
                    summary["errors"].append(err)
    # 锁释放后即解除手动触发合并标记，避免耗时预测刷新阻塞后续手动轮询
    current = asyncio.current_task()
    if current is not None and getattr(app.state, "_inflight_poll", None) is current:
        app.state._inflight_poll = None
    await _run_post_poll_tasks(cfg, app.state.client)
    if summary["failed_accounts"]:
        summary["ok"] = False
        summary["errors"] = summary["errors"][:5]
    return summary


async def poll_once_or_join(app) -> dict:
    """手动触发轮询的并发合并入口：已有进行中的轮询时复用同一任务，避免重复消耗付费源额度。"""
    task: asyncio.Task[dict] | None = getattr(app.state, "_inflight_poll", None)
    if task is None or task.done():
        task = asyncio.create_task(run_poll(app))
        app.state._inflight_poll = task

        def _clear(done_task: asyncio.Task[dict]) -> None:
            if getattr(app.state, "_inflight_poll", None) is done_task:
                app.state._inflight_poll = None
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_clear)
    return await asyncio.shield(task)


async def poll_loop(app):
    cfg = app.state.cfg
    interval = max(1, int(cfg.poll_interval_minutes)) * 60
    while True:
        t0 = time.monotonic()
        result: dict = {"ok": True, "accounts": list(cfg.accounts)}
        try:
            result = await run_poll(app)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # 轮询任务本身抛异常（如数据库故障）同样视为一轮失败，交给自监控计数
            err = safe_error(f"{type(e).__name__}: {e}", cfg) or type(e).__name__
            log.error("轮询任务异常：%s", err)
            result = {
                "ok": False,
                "accounts": list(cfg.accounts),
                "failed_accounts": list(cfg.accounts),
                "errors": [err],
            }
        try:
            await source_watch.observe(cfg, app.state.client, result)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("数据源自监控评估异常")
        sleep_s = max(30, interval - (time.monotonic() - t0))
        await asyncio.sleep(sleep_s)
