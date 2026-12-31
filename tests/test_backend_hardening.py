"""后端加固回归测试：覆盖脱敏、渠道边界、自告警状态机、限流与代理来源、预测评估、人工复核与领域一致性。

所有测试均使用隔离临时 SQLite 库或内存夹具，不访问真实业务库、不发送外部请求、不包含任何真实凭证。
"""

from __future__ import annotations

import asyncio
import os
import secrets
import tempfile
import time
import unittest
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from app.api import auth as auth_api
from app.api import event_reviews as reviews_api
from app.api import exports as exports_api
from app.api import mcp as mcp_api
from app.api import polls as polls_api
from app.api import stats as stats_api
from app.api import status as status_api
from app.api import subscriptions as subscription_api
from app.api import tweets as tweets_api
from app.core.config import BarkConfig, Settings, WecomConfig
from app.core.errors import register_exception_handlers
from app.core.security import (
    bearer_identity,
    create_access_token,
    reset_login_limiter,
    safe_error,
)
from app.core.timeutil import iso_utc
from app.db import database
from app.integrations import translate as translate_integration
from app.integrations.notifiers import bark, wecom
from app.repositories import app_state, healths, polls, tweets
from app.repositories import forecast_history as fh_repo
from app.schemas.event import ResetEventOut
from app.schemas.forecast import ResetForecastOut
from app.schemas.tweet import TweetOut
from app.services import (
    account_meta,
    calendar,
    events,
    forecast_history,
    poller,
    reset_forecast,
    review_state,
    source_watch,
    stats,
    status,
)
from app.services import ai as ai_service
from fastapi import FastAPI


def _isolated_db_patches(temp_dir: str):
    return [
        patch.object(database, "DB_PATH", Path(temp_dir) / "hardening.db"),
        patch.object(database, "_engine", None),
        patch.object(database, "_session_factory", None),
    ]


class CredentialRedactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="crm-hardening-redact-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.rss_key = "rsskey_" + secrets.token_hex(12)
        self.tg_token = "123456:AA" + secrets.token_urlsafe(18)
        self.bearer = "tok_" + secrets.token_urlsafe(18)
        self.feishu_secret = "wh_" + secrets.token_hex(12)
        with patch.dict(
            os.environ,
            {
                "RSSHUB_BASE_URL": "https://rss.example.invalid",
                "RSSHUB_ACCESS_KEY": self.rss_key,
                "FEISHU_WEBHOOK": f"https://open.feishu.cn/open-apis/bot/v2/hook/{self.feishu_secret}",
                "TELEGRAM_BOT_TOKEN": self.tg_token,
            },
            clear=True,
        ):
            self.cfg = Settings(_env_file=None, monitor_cleanup_on_startup=False)
        for p in _isolated_db_patches(self.temp.name):
            p.start()
            self.addCleanup(p.stop)
        await database.init_db(self.cfg)
        self.app = FastAPI()
        self.app.state.cfg = self.cfg
        register_exception_handlers(self.app)
        self.app.include_router(status_api.router)
        self.app.include_router(polls_api.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def asyncTearDown(self):
        await database.get_engine().dispose()

    def test_safe_error_strips_query_keys_telegram_bearer_and_webhook_secrets(self):
        raw = (
            f"Client error '403 Forbidden' for url "
            f"'https://rss.example.invalid/twitter/user/thsottiaux?key={self.rss_key}' | "
            f"https://api.telegram.org/bot{self.tg_token}/sendMessage | "
            f"Authorization: Bearer {self.bearer} | "
            f"{self.cfg.feishu_webhook}"
        )
        cleaned = safe_error(raw, self.cfg)
        for leaked in (self.rss_key, self.tg_token, self.bearer, self.feishu_secret, self.cfg.feishu_webhook):
            self.assertNotIn(leaked, cleaned)
        self.assertIn("403 Forbidden", cleaned)

    async def test_public_status_and_polls_redact_stored_errors(self):
        leaked_rss = f"HTTPStatusError: https://rss.example.invalid/feed?key={self.rss_key}"
        leaked_tg = f"POST https://api.telegram.org/bot{self.tg_token}/sendMessage Bearer {self.bearer}"
        await healths.set_health("rsshub", False, leaked_rss)
        await polls.log_poll("rsshub", "thsottiaux", False, 0, f"{leaked_rss} {leaked_tg} {self.cfg.feishu_webhook}")

        status_resp = await self.client.get("/api/status")
        self.assertEqual(status_resp.status_code, 200)
        status_text = status_resp.text
        self.assertNotIn(self.rss_key, status_text)

        polls_resp = await self.client.get("/api/polls?limit=10")
        self.assertEqual(polls_resp.status_code, 200)
        polls_text = polls_resp.text
        for leaked in (self.rss_key, self.tg_token, self.bearer, self.feishu_secret):
            self.assertNotIn(leaked, polls_text)

    async def test_source_watch_redacts_last_error_before_sending_alert(self):
        self.cfg.monitor_source_alert_threshold = 1
        leaked = (
            f"HTTPStatusError for 'https://rss.example.invalid/feed?key={self.rss_key}' "
            f"Bearer {self.bearer} {self.cfg.feishu_webhook}"
        )
        with patch.object(
            source_watch,
            "send_alert",
            AsyncMock(return_value=[{"channel": "feishu", "ok": True, "error": None}]),
        ) as send_mock:
            await source_watch.observe(
                self.cfg,
                None,
                {"ok": False, "accounts": ["thsottiaux"], "failed_accounts": ["thsottiaux"], "errors": [leaked]},
            )
            send_mock.assert_awaited_once()
            detail = send_mock.call_args.args[3]
            for secret_val in (self.rss_key, self.bearer, self.feishu_secret):
                self.assertNotIn(secret_val, detail["last_error"])


class IntegrationHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_wecom_utf8_byte_truncation_preserves_direct_url(self):
        url = "https://x.com/thsottiaux/status/2026123199999999999"
        long_chinese_body = "重置额度已全面生效，请刷新页面查看最新可用次数。" * 60
        self.assertGreater(len(long_chinese_body.encode("utf-8")), wecom.MAX_BYTES)
        resp = Mock(status_code=200)
        resp.json.return_value = {"errcode": 0, "errmsg": "ok"}
        client = SimpleNamespace(post=AsyncMock(return_value=resp))
        cfg = WecomConfig(webhook="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=fixture")

        ok, err = await wecom.send(
            client,
            cfg,
            {"title": "🚨 Codex 重置监控命中", "body": long_chinese_body, "url": url},
        )
        self.assertTrue(ok)
        self.assertIsNone(err)
        sent_content = client.post.call_args.kwargs["json"]["text"]["content"]
        self.assertLessEqual(len(sent_content.encode("utf-8")), wecom.MAX_BYTES)
        self.assertTrue(sent_content.endswith(url))

    async def test_bark_handles_slashes_in_title_and_body_via_json_post(self):
        resp = Mock(status_code=200)
        resp.json.return_value = {"code": 200, "message": "success"}
        client = SimpleNamespace(post=AsyncMock(return_value=resp), get=AsyncMock())
        cfg = BarkConfig(server_url="https://api.day.app/fixture_device_key/")

        msg = {
            "title": "Codex / ChatGPT Reset 12/31",
            "body": "Day 6/ Reset complete — see https://x.com/thsottiaux/status/123",
            "url": "https://x.com/thsottiaux/status/123",
        }
        ok, err = await bark.send(client, cfg, msg)
        self.assertTrue(ok)
        self.assertIsNone(err)
        client.get.assert_not_awaited()
        client.post.assert_awaited_once()
        self.assertEqual(client.post.call_args.args[0], "https://api.day.app/fixture_device_key")
        payload = client.post.call_args.kwargs["json"]
        self.assertEqual(payload["title"], msg["title"])
        self.assertEqual(payload["body"], msg["body"])
        self.assertEqual(payload["url"], msg["url"])

    async def test_mymemory_never_sends_en_to_en_langpair(self):
        resp = Mock(status_code=200)
        resp.json.return_value = {
            "responseStatus": 200,
            "responseData": {"translatedText": "Quota reset complete.", "detectedLanguage": "zh"},
        }
        client = SimpleNamespace(get=AsyncMock(return_value=resp))

        await translate_integration._via_mymemory(client, "额度已经重置完成", "en")
        self.assertEqual(client.get.call_args.kwargs["params"]["langpair"], "zh|en")

        await translate_integration._via_mymemory(client, "Les limites sont reinitialisees", "en")
        self.assertEqual(client.get.call_args.kwargs["params"]["langpair"], "autodetect|en")

        await translate_integration._via_mymemory(client, "Limits have been reset", "zh-CN")
        self.assertEqual(client.get.call_args.kwargs["params"]["langpair"], "en|zh-CN")


class SourceWatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="crm-hardening-sw-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        with patch.dict(os.environ, {}, clear=True):
            self.cfg = Settings(_env_file=None, monitor_cleanup_on_startup=False)
        self.cfg.monitor_source_alert_threshold = 2
        self.cfg.monitor_source_alert_repeat_minutes = 60
        for p in _isolated_db_patches(self.temp.name):
            p.start()
            self.addCleanup(p.stop)
        await database.init_db(self.cfg)

    async def asyncTearDown(self):
        await database.get_engine().dispose()

    async def test_failed_and_unconfigured_alerts_do_not_activate_or_clear_state(self):
        fail_result = {"ok": False, "accounts": ["thsottiaux"], "failed_accounts": ["thsottiaux"], "errors": ["err"]}
        ok_result = {"ok": True, "accounts": ["thsottiaux"], "failed_accounts": [], "errors": []}

        # 0 channels configured -> consecutive reaches threshold, but KEY_ACTIVE must stay unset
        with patch.object(source_watch, "send_alert", AsyncMock(return_value=[])):
            await source_watch.observe(self.cfg, None, fail_result)
            await source_watch.observe(self.cfg, None, fail_result)
        st = await app_state.get_by_prefix(source_watch.KEY_PREFIX)
        self.assertEqual(st.get(source_watch.KEY_CONSECUTIVE), "2")
        self.assertIsNone(st.get(source_watch.KEY_ACTIVE))
        self.assertIsNone(st.get(source_watch.KEY_LAST_SENT))

        # All channels fail -> still must NOT set KEY_ACTIVE / KEY_LAST_SENT
        with patch.object(
            source_watch,
            "send_alert",
            AsyncMock(return_value=[{"channel": "feishu", "ok": False, "error": "timeout"}]),
        ):
            await source_watch.observe(self.cfg, None, fail_result)
        st = await app_state.get_by_prefix(source_watch.KEY_PREFIX)
        self.assertEqual(st.get(source_watch.KEY_CONSECUTIVE), "3")
        self.assertIsNone(st.get(source_watch.KEY_ACTIVE))
        self.assertIsNone(st.get(source_watch.KEY_LAST_SENT))

        # Channel succeeds -> activates alert state
        with patch.object(
            source_watch,
            "send_alert",
            AsyncMock(return_value=[{"channel": "feishu", "ok": True, "error": None}]),
        ):
            await source_watch.observe(self.cfg, None, fail_result)
        st = await app_state.get_by_prefix(source_watch.KEY_PREFIX)
        self.assertEqual(st.get(source_watch.KEY_ACTIVE), "1")
        self.assertTrue(st.get(source_watch.KEY_LAST_SENT))

        # Recovery send fails on all channels -> must NOT wipe active alert state
        with patch.object(
            source_watch,
            "send_alert",
            AsyncMock(return_value=[{"channel": "feishu", "ok": False, "error": "dns error"}]),
        ):
            await source_watch.observe(self.cfg, None, ok_result)
        st = await app_state.get_by_prefix(source_watch.KEY_PREFIX)
        self.assertEqual(st.get(source_watch.KEY_ACTIVE), "1")

        # Recovery send succeeds -> wipes active alert state
        with patch.object(
            source_watch,
            "send_alert",
            AsyncMock(return_value=[{"channel": "feishu", "ok": True, "error": None}]),
        ):
            await source_watch.observe(self.cfg, None, ok_result)
        st = await app_state.get_by_prefix(source_watch.KEY_PREFIX)
        self.assertEqual(st, {})


class AuthAndSubscriptionHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="crm-hardening-auth-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.password = secrets.token_urlsafe(20)
        with patch.dict(
            os.environ,
            {
                "MONITOR_ADMIN_USER": "admin-owner",
                "MONITOR_ADMIN_PASSWORD": self.password,
                "MONITOR_PUBLIC_SUBSCRIPTIONS": "true",
                "MONITOR_PUBLIC_BASE_URL": "https://public.example.invalid",
                "MONITOR_SUBSCRIPTION_SECRET": os.urandom(32).hex(),
                "MONITOR_SMTP_HOST": "localhost",
                "MONITOR_SMTP_FROM": "noreply@example.invalid",
                "MONITOR_SMTP_STARTTLS": "false",
            },
            clear=True,
        ):
            self.cfg = Settings(_env_file=None, monitor_cleanup_on_startup=False)
        for p in _isolated_db_patches(self.temp.name):
            p.start()
            self.addCleanup(p.stop)
        await database.init_db(self.cfg)
        reset_login_limiter()
        subscription_api._requests.clear()
        self.addCleanup(reset_login_limiter)
        self.addCleanup(subscription_api._requests.clear)

        self.app = FastAPI()
        self.app.state.cfg = self.cfg
        register_exception_handlers(self.app)
        self.app.include_router(auth_api.router)
        self.app.include_router(subscription_api.router)
        self.app.include_router(mcp_api.router)
        self.app.include_router(exports_api.router)
        # Simulate TLS-terminating reverse proxy: internal base_url is http://
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://internal.proxy.invalid",
        )
        self.addAsyncCleanup(self.client.aclose)

    async def asyncTearDown(self):
        await database.get_engine().dispose()

    async def test_login_rate_limiter_locks_out_and_bearer_verifies_sub(self):
        with patch("app.api.auth.asyncio.sleep", AsyncMock()):
            for _ in range(5):
                resp = await self.client.post(
                    "/api/login",
                    json={"username": "admin-owner", "password": "wrong-password"},
                )
                self.assertEqual(resp.status_code, 401)
            locked = await self.client.post(
                "/api/login",
                json={"username": "admin-owner", "password": self.password},
            )
            self.assertEqual(locked.status_code, 429)

        reset_login_limiter()
        ok_resp = await self.client.post(
            "/api/login",
            json={"username": "admin-owner", "password": self.password},
        )
        self.assertEqual(ok_resp.status_code, 200)
        valid_token = ok_resp.json()["data"]["access_token"]
        self.assertEqual(bearer_identity(self.cfg, f"Bearer {valid_token}"), "admin-owner")

        # Token minted for a different username must be rejected even if signed with the same secret
        other_token, _ = create_access_token(self.cfg, "stale-other-admin")
        self.assertIsNone(bearer_identity(self.cfg, f"Bearer {other_token}"))

    async def test_subscription_rate_limiter_evicts_instead_of_global_dos_and_allows_public_origin(self):
        now = time.monotonic()
        # Saturate _requests beyond _MAX_RATE_KEYS with distinct visitor keys
        for i in range(subscription_api._MAX_RATE_KEYS + 5):
            subscription_api._requests[(f"198.51.100.{i % 250}:{i}", "/api/subscriptions/confirm")] = deque([now])

        body = {
            "email": "visitor@example.invalid",
            "preferences": {"kinds": ["quota", "quota"], "phases": ["completed"], "lang": "en"},
            "consent": True,
        }
        with patch(
            "app.services.subscriptions.public_notifications.send_email",
            AsyncMock(return_value=(True, None)),
        ):
            # Configured public HTTPS origin must pass even when proxy base_url is http://internal.proxy.invalid
            resp = await self.client.post(
                "/api/subscriptions/email",
                json=body,
                headers={"Origin": "https://public.example.invalid"},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertLessEqual(len(subscription_api._requests), subscription_api._MAX_RATE_KEYS)

            # Unconfigured cross-origin must still be rejected with 403
            bad_origin = await self.client.post(
                "/api/subscriptions/email",
                json=body,
                headers={"Origin": "https://evil.example.invalid"},
            )
            self.assertEqual(bad_origin.status_code, 403)

        # Reverse-proxy configured origin also works on /mcp
        mcp_ok = await self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={"Origin": "https://public.example.invalid"},
        )
        self.assertEqual(mcp_ok.status_code, 200)
        mcp_bad = await self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={"Origin": "https://evil.example.invalid"},
        )
        self.assertEqual(mcp_bad.status_code, 403)

    async def test_exports_prefer_public_base_url_and_private_cache_on_fallback(self):
        with patch("app.api.exports.events.all_events", AsyncMock(return_value=[])):
            resp_pub = await self.client.get("/feed.atom")
            self.assertEqual(resp_pub.status_code, 200)
            self.assertIn("https://public.example.invalid", resp_pub.text)
            self.assertIn("public", resp_pub.headers["cache-control"])
            self.assertEqual(resp_pub.headers["x-content-type-options"], "nosniff")

            self.cfg.monitor_public_base_url = ""
            self.cfg.monitor_public_url = ""
            resp_priv = await self.client.get("/feed.rss")
            self.assertEqual(resp_priv.status_code, 200)
            self.assertIn("private", resp_priv.headers["cache-control"])
            self.assertEqual(resp_priv.headers["x-content-type-options"], "nosniff")

    async def test_missing_service_worker_returns_404_not_500(self):
        from app import main as app_main

        with patch.object(app_main, "DIST_DIR", Path(self.temp.name) / "nonexistent-dist"):
            resp = await app_main.service_worker()
            self.assertEqual(resp.status_code, 404)


class ForecastAndPipelineHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="crm-hardening-pipe-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        with patch.dict(os.environ, {}, clear=True):
            self.cfg = Settings(_env_file=None, monitor_cleanup_on_startup=False)
        for p in _isolated_db_patches(self.temp.name):
            p.start()
            self.addCleanup(p.stop)
        await database.init_db(self.cfg)

    async def asyncTearDown(self):
        await database.get_engine().dispose()

    def test_forecast_evaluate_scores_announced_deadline_window_and_keeps_estimated_strict(self):
        published_at = "2030-05-01T10:00:00Z"
        deadline = "2030-05-01T18:00:00Z"
        captured_at = "2030-05-01T10:05:00Z"  # Poller captures 5 minutes after publication
        now = datetime(2030, 5, 3, 0, tzinfo=timezone.utc)

        announced_record = {
            "id": "ann-1",
            "account": "thsottiaux",
            "created_at": captured_at,
            "payload": ResetForecastOut(
                status="announced",
                window_start=published_at,
                window_end=deadline,
            ).model_dump_json(),
        }
        completed_event = ResetEventOut(
            id="ev-1",
            account="thsottiaux",
            kind="quota",
            phase="completed",
            announced_at="2030-05-01T15:00:00Z",
            updated_at="2030-05-01T15:00:00Z",
            completed_at="2030-05-01T15:00:00Z",
        )
        # Before the fix, created_at >= window_start unconditionally returned "ineligible"
        self.assertEqual(
            forecast_history.evaluate(announced_record, [completed_event], now)["outcome"],
            "within_window",
        )
        self.assertEqual(
            forecast_history.evaluate(announced_record, [], now)["outcome"],
            "outside_window",
        )
        # Captured at/after deadline is still ineligible
        late_announced = {**announced_record, "created_at": deadline}
        self.assertEqual(
            forecast_history.evaluate(late_announced, [completed_event], now)["outcome"],
            "ineligible",
        )
        # Estimated cadence windows still strictly require created_at < window_start
        estimated_record = {
            "id": "est-1",
            "account": "thsottiaux",
            "created_at": captured_at,
            "payload": ResetForecastOut(
                status="estimated",
                window_start=published_at,
                window_end=deadline,
            ).model_dump_json(),
        }
        self.assertEqual(
            forecast_history.evaluate(estimated_record, [completed_event], now)["outcome"],
            "ineligible",
        )

    async def test_forecast_history_outcomes_group_by_rate_with_five_samples(self):
        for i in range(5):
            sid = f"snap-{i}"
            await fh_repo.append_snapshot(
                {
                    "id": sid,
                    "created_at": f"2030-01-0{i + 1}T00:00:00Z",
                    "account": "thsottiaux",
                    "model": "deterministic",
                    "policy_version": forecast_history.POLICY,
                    "payload": ResetForecastOut().model_dump_json(),
                }
            )
            await fh_repo.append_evaluation(
                {
                    "snapshot_id": sid,
                    "evaluated_at": f"2030-01-0{i + 3}T00:00:00Z",
                    "outcome": "within_window" if i < 4 else "outside_window",
                    "evidence_ids": "[]",
                }
            )
        summary = await forecast_history.history(10)
        self.assertEqual(summary["evaluated"], 5)
        self.assertEqual(summary["within_window"], 4)
        self.assertAlmostEqual(summary["window_match_rate"], 0.8)

    def test_extract_json_handles_surrounding_braces_in_prose(self):
        raw = 'Note: ignore {placeholder} here.\n{"hit": true, "reason": "explicit reset"}\nTrailing {note}.'
        parsed = ai_service.extract_json(raw)
        self.assertEqual(parsed, {"hit": True, "reason": "explicit reset"})

    async def test_poll_once_or_join_coalesces_concurrent_calls(self):
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def fake_run_poll(_app):
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return {"ok": True}

        app_stub = SimpleNamespace(state=SimpleNamespace())
        with patch.object(poller, "run_poll", side_effect=fake_run_poll):
            t1 = asyncio.create_task(poller.poll_once_or_join(app_stub))
            await started.wait()
            t2 = asyncio.create_task(poller.poll_once_or_join(app_stub))
            release.set()
            r1, r2 = await asyncio.gather(t1, t2)
        self.assertEqual(calls, 1)
        self.assertEqual((r1, r2), ({"ok": True}, {"ok": True}))


class EventReviewAndDomainHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="crm-hardening-domain-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        with patch.dict(os.environ, {}, clear=True):
            self.cfg = Settings(_env_file=None, monitor_cleanup_on_startup=False)
        for p in _isolated_db_patches(self.temp.name):
            p.start()
            self.addCleanup(p.stop)
        await database.init_db(self.cfg)
        self.app = FastAPI()
        self.app.state.cfg = self.cfg
        register_exception_handlers(self.app)
        self.app.include_router(reviews_api.router)
        self.app.include_router(stats_api.router)
        self.app.include_router(status_api.router)
        self.app.include_router(tweets_api.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def asyncTearDown(self):
        await database.get_engine().dispose()

    async def add_hit(self, identifier: str, at: datetime, text: str, account: str = "thsottiaux", ai_verdict=None):
        await tweets.upsert_tweet(
            {
                "id": identifier,
                "account": account,
                "created_at": iso_utc(at),
                "text": text,
                "url": f"https://x.com/{account}/status/{identifier}",
                "source": "fixture",
            }
        )
        await tweets.mark_hit(identifier, "fixture", ["reset"])
        if ai_verdict:
            await tweets.save_ai_review(identifier, ai_verdict, "fixture verdict")

    async def review(self, action: str, event_id: str, revision: int, **extra):
        return await self.client.post(
            "/api/admin/event-reviews",
            json=dict(action=action, event_id=event_id, expected_revision=revision, reason="qa verification", **extra),
        )

    async def test_classify_multi_tweet_event_does_not_split_or_double_count_resets(self):
        now = datetime.now(timezone.utc)
        # Preview + completion 8 hours apart (> 6h dedup window), linked via explicit quote
        await self.add_hit("pre", now - timedelta(hours=10), "Global reset by midnight UTC")
        await self.add_hit(
            "done",
            now - timedelta(hours=2),
            "All propagated. Tibo: Global reset by midnight UTC",
        )
        before = await events.all_events(self.cfg)
        self.assertEqual(len(before), 1)
        self.assertEqual(len(before[0].evidence), 2)

        resp = await self.review("classify", before[0].id, 0, kind="quota", phase="completed")
        self.assertEqual(resp.status_code, 200)

        after = await events.all_events(self.cfg)
        self.assertEqual(len(after), 1)
        self.assertEqual((after[0].kind, after[0].phase), ("quota", "completed"))

        rows = await tweets.tweet_page(None, None, identifiers=["pre", "done"])
        analysis = reset_forecast.fallback_events(rows)
        applied, _ = await review_state.apply_analysis(rows, analysis, collapse_merges=True)
        out = reset_forecast.calculate(rows, applied, now)
        self.assertEqual(out.sample_events, 1)

    async def test_unmerge_by_target_id_and_reject_when_no_active_merge(self):
        now = datetime.now(timezone.utc)
        await self.add_hit("m1", now - timedelta(hours=20), "Usage limits have been reset.")
        await self.add_hit("m2", now - timedelta(hours=8), "Usage limits have been reset.")

        # Unmerging without an active merge must fail with 400 (not silent 200)
        self.assertEqual((await self.review("unmerge", "m2", 0)).status_code, 400)

        # Merge m1 into m2
        self.assertEqual((await self.review("merge", "m1", 0, target_id="m2")).status_code, 200)
        merged = await events.all_events(self.cfg)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].id, "m2")

        # Unmerge using the visible merged TARGET id "m2"
        self.assertEqual((await self.review("unmerge", "m2", 1)).status_code, 200)
        restored = await events.all_events(self.cfg)
        self.assertEqual(len(restored), 2)

    async def test_merge_then_withdraw_newer_does_not_erase_valid_preview(self):
        now = datetime.now(timezone.utc)
        await self.add_hit("old-preview", now - timedelta(hours=3), "Today is a reset.")
        await self.add_hit("new-preview", now - timedelta(hours=1), "Reset day today.")

        # Merge older into newer, then withdraw the newer tweet
        self.assertEqual((await self.review("merge", "old-preview", 0, target_id="new-preview")).status_code, 200)
        # Withdraw only "new-preview" via direct review entry (simulating withdrawing the merged newer tweet)
        rows = await tweets.tweet_page(None, None, identifiers=["old-preview", "new-preview"])
        base_analysis = [
            {
                "id": "old-preview",
                "kind": "quota",
                "phase": "scheduled",
                "explicit": False,
                "start": None,
                "end": None,
                "reason": "preview",
            },
            {
                "id": "new-preview",
                "kind": "quota",
                "phase": "scheduled",
                "explicit": False,
                "start": None,
                "end": None,
                "reason": "preview",
            },
        ]
        _, _, reviews = await review_state.state()
        synthetic_reviews = [
            *reviews,
            {
                "id": 99,
                "action": "withdraw",
                "event_id": "new-preview",
                "payload": {"source_ids": ["new-preview"]},
            },
        ]
        review_data = review_state.state_from_reviews(synthetic_reviews)
        collapsed, withdrawn = await review_state.apply_analysis(
            rows, base_analysis, collapse_merges=True, review_data=review_data
        )
        by_id = {item["id"]: item for item in collapsed}
        self.assertTrue(withdrawn.get("new-preview"))
        self.assertEqual(by_id["new-preview"]["kind"], "other")
        # Valid non-withdrawn preview MUST be preserved, not overwritten to other/unknown
        self.assertEqual((by_id["old-preview"]["kind"], by_id["old-preview"]["phase"]), ("quota", "scheduled"))

    async def test_stats_status_and_hits_consistently_exclude_withdrawn_and_miss(self):
        now = datetime.now(timezone.utc)
        await self.add_hit("keep-hit", now - timedelta(hours=10), "Usage limits have been reset.")
        await self.add_hit("withdrawn-hit", now - timedelta(hours=1), "Usage limits have been reset.")
        await self.add_hit("miss-hit", now - timedelta(minutes=30), "Reset mentioned in passing", ai_verdict="miss")

        self.assertEqual((await self.review("withdraw", "withdrawn-hit", 0)).status_code, 200)

        st = await stats.assemble_stats(self.cfg)
        self.assertEqual(st.total_hits, 1)
        self.assertEqual(st.hits_30d, 1)

        panel = await status.assemble_status(self.cfg, self.cfg.matcher.rules)
        self.assertEqual(panel.hit_count_24h, 1)
        self.assertEqual([h.id for h in panel.hits], ["keep-hit"])
        self.assertEqual(panel.latest_hit.id, "keep-hit")

        hits_resp = (await self.client.get("/api/hits")).json()["data"]
        self.assertEqual([h["id"] for h in hits_resp], ["keep-hit"])

        # Raw /api/tweets all-posts stream still retains all posts
        all_resp = (await self.client.get("/api/tweets")).json()["data"]
        self.assertEqual({t["id"] for t in all_resp}, {"keep-hit", "withdrawn-hit", "miss-hit"})

    async def test_calendar_buffer_month_rollover_and_withdrawn_filtering(self):
        dec31 = datetime(2025, 12, 31, 20, 0, tzinfo=timezone.utc)
        jan01 = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)
        jan15 = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
        await self.add_hit("dec-edge", dec31, "Usage limits have been reset.")
        await self.add_hit("jan-edge", jan01, "Usage limits have been reset.")
        await self.add_hit("jan-withdrawn", jan15, "Usage limits have been reset.")

        self.assertEqual((await self.review("withdraw", "jan-withdrawn", 0)).status_code, 200)

        dec_cal = await calendar.assemble_calendar(2025, 12, self.cfg)
        self.assertEqual({e.id for e in dec_cal.events}, {"dec-edge", "jan-edge"})

        jan_cal = await calendar.assemble_calendar(2026, 1, self.cfg)
        self.assertEqual({e.id for e in jan_cal.events}, {"dec-edge", "jan-edge"})
        self.assertNotIn("jan-withdrawn", {e.id for e in jan_cal.events})

    async def test_account_meta_prefix_fetch_partial_merge_and_corrupt_json_tolerance(self):
        await app_state.set_many(
            {
                "reset_forecast_v1": '{"huge": "blob"}',
                "account_meta:corrupt": "{not-valid-json",
            }
        )
        await account_meta.upsert_from_source("thsottiaux", {"name": "Tibo"})
        await account_meta.upsert_from_source("thsottiaux", {"avatar": "https://pbs.twimg.com/profile/a.jpg"})

        with patch.object(app_state, "get_all", AsyncMock(side_effect=AssertionError("must use get_by_prefix"))):
            metas = await account_meta.all_meta()
        self.assertEqual(
            metas,
            {"thsottiaux": {"name": "Tibo", "avatar": "https://pbs.twimg.com/profile/a.jpg"}},
        )

        dto = TweetOut(
            id="t1",
            account="thsottiaux",
            text="hello",
            url="https://x.com/thsottiaux/status/1",
            created_at=iso_utc(),
            source="fixture",
            matched=1,
            notified=0,
        )
        await account_meta.enrich_tweets([dto])
        self.assertEqual(dto.author_name, "Tibo")
        self.assertEqual(dto.author_avatar, "https://pbs.twimg.com/profile/a.jpg")


if __name__ == "__main__":
    unittest.main()
