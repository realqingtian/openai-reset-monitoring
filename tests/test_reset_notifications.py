"""简写重置公告回归：真实临时库 + 模拟飞书响应，不访问真实数据或发送外部消息。

运行：uv run --isolated --group dev python -m unittest discover -s tests -v
"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

from app.core.config import AiConfig, FeishuConfig, MatcherConfig, Settings
from app.core.timeutil import iso_utc
from app.db import database
from app.integrations import notifiers
from app.integrations.notifiers import feishu
from app.repositories import notifies, notify_retry, tweets
from app.services import ai as ai_service
from app.services import classifier, poller, rescan
from app.services.matcher import compile_rules, match_text

ANNOUNCEMENT = (
    "Put the reset in the bag. All propagated.Tibo: Global reset by EOD. May the tokens do good things for you."
)


class ResetRulesTests(unittest.TestCase):
    def test_announcements_without_usage_limits(self):
        rules = compile_rules(MatcherConfig().rules)
        for text in (
            ANNOUNCEMENT,
            "Global reset by EOD. May the tokens do good things for you.",
            "Put the reset in the bag. All propagated.",
            "GLOBAL RESET by EOD.",
            "Usage limits have been reset for all paid ChatGPT Work and Codex users.",
            "A reset is also landing by midnight today.",
        ):
            with self.subTest(text=text):
                self.assertTrue(match_text(text, rules)["matched"])

    def test_ambiguous_reset_mentions_remain_unmatched(self):
        rules = compile_rules(MatcherConfig().rules)
        for text in (
            "Day 6/ Reset",
            "The day we reach perfection it will be resets from there onwardsTibo: Day 6/ Reset",
            "Pro users, would you rather have",
            "A factory reset fixed my phone.",
            "We reset our local development database.",
        ):
            with self.subTest(text=text):
                self.assertFalse(match_text(text, rules)["matched"])


class NotificationFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="codex-reset-notify-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        # 配置不读取 .env 或宿主环境，渠道通过 mock 启用，测试中不需要任何凭证。
        with patch.dict(os.environ, {}, clear=True):
            self.cfg = Settings(_env_file=None)
        self.cfg.monitor_ai_forecast = False
        for name, value in (
            ("DB_PATH", Path(self.temp.name) / "smoke.db"),
            ("_engine", None),
            ("_session_factory", None),
        ):
            p = patch.object(database, name, value)
            p.start()
            self.addCleanup(p.stop)
        await database.init_db(self.cfg)
        self.response = Mock()
        self.response.json.return_value = {"code": 0}
        self.client = SimpleNamespace(post=AsyncMock(return_value=self.response))
        self.app = SimpleNamespace(
            state=SimpleNamespace(
                cfg=self.cfg,
                rules=compile_rules(self.cfg.matcher.rules),
                client=self.client,
                poll_lock=asyncio.Lock(),
            )
        )
        for p in (
            patch.object(FeishuConfig, "enabled", new_callable=PropertyMock, return_value=True),
            patch.object(feishu, "is_configured", return_value=True),
            patch("app.services.notify.push_extra", new_callable=AsyncMock, return_value={}),
            patch("app.services.poller.push_extra", new_callable=AsyncMock, return_value={}),
        ):
            p.start()
            self.addCleanup(p.stop)

    async def asyncTearDown(self):
        await database.get_engine().dispose()

    def tweet(self, tweet_id="missed-reset", hours_old=1):
        return {
            "id": tweet_id,
            "account": "thsottiaux",
            "text": ANNOUNCEMENT,
            "url": "https://x.com/thsottiaux/status/" + tweet_id,
            "created_at": iso_utc(datetime.now(timezone.utc) - timedelta(hours=hours_old)),
            "source": "fixture",
        }


class ResetNotificationTests(NotificationFixture):
    async def test_poll_matches_and_sends_feishu_once(self):
        tw = self.tweet()
        with patch.object(poller, "fetch_with_failover", new_callable=AsyncMock) as fetch:
            fetch.return_value = ([tw], {}, "fixture", [])
            await poller.run_poll(self.app)
            await poller.run_poll(self.app)
        stored = await tweets.get_tweet(tw["id"])
        self.assertEqual((stored["matched"], stored["notified"]), (1, 1))
        self.client.post.assert_awaited_once()
        payload = self.client.post.call_args.kwargs["json"]
        self.assertEqual(payload["msg_type"], "interactive")
        card = payload["card"]
        self.assertTrue(card["config"]["wide_screen_mode"])
        self.assertEqual(card["header"]["template"], "blue")
        md_blocks = [el["content"] for el in card["elements"] if el.get("tag") == "markdown"]
        self.assertTrue(any(ANNOUNCEMENT in block for block in md_blocks))
        actions = [el for el in card["elements"] if el.get("tag") == "action"]
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["actions"][0]["url"], tw["url"])
        self.assertEqual(await notify_retry.latest_channel_results(tw["id"]), {"feishu": True})

    async def test_startup_rescan_recovers_missed_announcement_once(self):
        tw = self.tweet()
        await tweets.upsert_tweet(tw)
        self.assertEqual((await tweets.get_tweet(tw["id"]))["matched"], 0)
        await rescan.rescan_once(self.app)
        await rescan.rescan_once(self.app)
        stored = await tweets.get_tweet(tw["id"])
        self.assertEqual((stored["matched"], stored["notified"]), (1, 1))
        self.client.post.assert_awaited_once()

    async def test_rescan_older_announcement_only_patches_history(self):
        tw = self.tweet(hours_old=25)
        await tweets.upsert_tweet(tw)
        await rescan.rescan_once(self.app)
        stored = await tweets.get_tweet(tw["id"])
        self.assertEqual((stored["matched"], stored["notified"]), (1, 0))
        self.client.post.assert_not_awaited()

    async def test_rescan_leaves_attempted_announcement_for_channel_retry(self):
        tw = self.tweet()
        await tweets.upsert_tweet(tw)
        await notifies.log_notify(tw["id"], "feishu", False, "simulated failure")
        await rescan.rescan_once(self.app)
        self.client.post.assert_not_awaited()
        await poller._retry_failed_pushes(self.app)
        self.client.post.assert_awaited_once()
        self.assertEqual((await tweets.get_tweet(tw["id"]))["notified"], 1)

    async def test_feishu_rejection_is_retried_without_resending_success(self):
        tw = self.tweet()
        await tweets.upsert_tweet(tw)
        self.response.json.return_value = {"code": 1, "msg": "simulated failure"}
        await rescan.rescan_once(self.app)
        self.assertEqual((await tweets.get_tweet(tw["id"]))["notified"], 0)
        self.assertEqual(await notify_retry.latest_channel_results(tw["id"]), {"feishu": False})
        self.response.json.return_value = {"code": 0}
        await poller._retry_failed_pushes(self.app)
        await poller._retry_failed_pushes(self.app)
        self.assertEqual(self.client.post.await_count, 2)
        self.assertEqual((await tweets.get_tweet(tw["id"]))["notified"], 1)


SEMANTIC_ANNOUNCEMENT = "All Codex accounts now have their full allowance again. Rollout is complete."


class AiFirstNotificationTests(NotificationFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        p = patch.object(AiConfig, "enabled", new_callable=PropertyMock, return_value=True)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(ai_service.ai_upstream, "chat", new_callable=AsyncMock)
        self.chat = p.start()
        self.chat.return_value = '{"hit": true, "reason": "已明确宣布额度补满"}'
        self.addCleanup(p.stop)

    async def poll(self, tw):
        with patch.object(poller, "fetch_with_failover", new_callable=AsyncMock) as fetch:
            fetch.return_value = ([tw], {}, "fixture", [])
            await poller.run_poll(self.app)

    async def test_ai_can_notify_without_any_rule_hit(self):
        tw = self.tweet()
        tw["text"] = SEMANTIC_ANNOUNCEMENT
        self.assertFalse(match_text(tw["text"], self.app.state.rules)["matched"])
        with patch.object(classifier, "match_text") as fallback:
            await self.poll(tw)
            await self.poll(tw)
            await rescan.rescan_once(self.app)
            fallback.assert_not_called()
        stored = await tweets.get_tweet(tw["id"])
        self.assertEqual((stored["matched"], stored["notified"], stored["ai_verdict"]), (1, 1, "hit"))
        self.assertEqual(stored["rule_name"], classifier.AI_RULE_NAME)
        self.chat.assert_awaited_once()
        self.client.post.assert_awaited_once()

    async def test_ai_miss_overrides_regex_and_is_cached(self):
        tw = self.tweet()
        self.chat.return_value = '{"hit": false, "reason": "只是旧闻讨论"}'
        self.assertTrue(match_text(tw["text"], self.app.state.rules)["matched"])
        with patch.object(classifier, "match_text") as fallback:
            await self.poll(tw)
            await rescan.rescan_once(self.app)
            await rescan.rescan_once(self.app)
            fallback.assert_not_called()
        stored = await tweets.get_tweet(tw["id"])
        self.assertEqual((stored["matched"], stored["notified"], stored["ai_verdict"]), (0, 0, "miss"))
        self.chat.assert_awaited_once()
        self.client.post.assert_not_awaited()

    async def test_ai_timeout_uses_rules_without_caching_false_miss(self):
        self.chat.side_effect = TimeoutError("simulated timeout")
        hit = self.tweet("fallback-hit")
        miss = self.tweet("fallback-miss")
        miss["text"] = SEMANTIC_ANNOUNCEMENT
        await self.poll(hit)
        await self.poll(miss)
        for tw, matched, notified in ((hit, 1, 1), (miss, 0, 0)):
            stored = await tweets.get_tweet(tw["id"])
            self.assertEqual((stored["matched"], stored["notified"], stored["ai_verdict"]), (matched, notified, None))
        self.client.post.assert_awaited_once()

    async def test_disabled_ai_uses_rules_without_call(self):
        self.cfg.monitor_ai_review = False
        await self.poll(self.tweet())
        self.chat.assert_not_awaited()
        self.client.post.assert_awaited_once()

    async def test_unconfigured_ai_uses_rules_without_call(self):
        with patch.object(AiConfig, "enabled", new_callable=PropertyMock, return_value=False):
            await self.poll(self.tweet())
        self.chat.assert_not_awaited()
        self.client.post.assert_awaited_once()

    async def test_rescan_recovers_unmatched_post_via_ai_once(self):
        tw = self.tweet()
        tw["text"] = SEMANTIC_ANNOUNCEMENT
        await tweets.upsert_tweet(tw)
        await rescan.rescan_once(self.app)
        await rescan.rescan_once(self.app)
        stored = await tweets.get_tweet(tw["id"])
        self.assertEqual((stored["matched"], stored["notified"], stored["ai_verdict"]), (1, 1, "hit"))
        self.chat.assert_awaited_once()
        self.client.post.assert_awaited_once()

    async def test_rescan_old_post_uses_ai_but_does_not_push(self):
        tw = self.tweet(hours_old=25)
        tw["text"] = SEMANTIC_ANNOUNCEMENT
        await tweets.upsert_tweet(tw)
        await rescan.rescan_once(self.app)
        await rescan.rescan_once(self.app)
        stored = await tweets.get_tweet(tw["id"])
        self.assertEqual((stored["matched"], stored["notified"], stored["ai_verdict"]), (1, 0, "hit"))
        self.chat.assert_awaited_once()
        self.client.post.assert_not_awaited()

    async def test_rescan_rejects_legacy_regex_candidate(self):
        tw = self.tweet()
        await tweets.upsert_tweet(tw)
        await tweets.mark_hit(tw["id"], "legacy rule", ["reset"])
        self.chat.return_value = '{"hit": false, "reason": "历史讨论"}'
        await rescan.rescan_once(self.app)
        stored = await tweets.get_tweet(tw["id"])
        self.assertEqual((stored["matched"], stored["notified"], stored["ai_verdict"]), (0, 0, "miss"))
        self.client.post.assert_not_awaited()

    async def test_cached_miss_never_reaches_rescan_or_retry_push(self):
        tw = self.tweet()
        await tweets.upsert_tweet(tw)
        await tweets.mark_hit(tw["id"], "legacy rule", ["reset"])
        await tweets.save_ai_review(tw["id"], "miss", "此前已判定无关")
        await notifies.log_notify(tw["id"], "feishu", False, "simulated failure")
        await poller._retry_failed_pushes(self.app)
        await rescan.rescan_once(self.app)
        self.chat.assert_not_awaited()
        self.client.post.assert_not_awaited()
        self.assertEqual((await tweets.get_tweet(tw["id"]))["notified"], 0)

    async def test_failed_channel_retries_without_reclassifying(self):
        tw = self.tweet()
        tw["text"] = SEMANTIC_ANNOUNCEMENT
        self.response.json.return_value = {"code": 1, "msg": "simulated failure"}
        await self.poll(tw)
        self.response.json.return_value = {"code": 0}
        await self.poll(tw)
        await self.poll(tw)
        self.chat.assert_awaited_once()
        self.assertEqual(self.client.post.await_count, 2)
        self.assertEqual((await tweets.get_tweet(tw["id"]))["notified"], 1)

    async def test_cached_hit_is_used_after_restart_without_ai_call(self):
        tw = self.tweet()
        tw["text"] = SEMANTIC_ANNOUNCEMENT
        await tweets.upsert_tweet(tw)
        await tweets.save_ai_review(tw["id"], "hit", "此前已确认公告")
        await rescan.rescan_once(self.app)
        self.chat.assert_not_awaited()
        self.client.post.assert_awaited_once()


class AiResponseTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_responses_are_fail_open(self):
        with patch.dict(os.environ, {}, clear=True):
            cfg = Settings(_env_file=None)
        with (
            patch.object(AiConfig, "enabled", new_callable=PropertyMock, return_value=True),
            patch.object(ai_service.ai_upstream, "chat", new_callable=AsyncMock) as chat,
        ):
            for raw in (
                "not json",
                "{}",
                '{"hit": "false", "reason": "invalid type"}',
                '{"hit": null, "reason": "invalid type"}',
                '{"hit": 0, "reason": "invalid type"}',
                '{"hit": true}',
                '{"hit": false, "reason": null}',
                '{"hit": false, "reason": ""}',
                '{"hit": false, "reason": "   "}',
            ):
                with self.subTest(raw=raw):
                    chat.return_value = raw
                    self.assertIsNone(await ai_service.classify_text(cfg, None, ANNOUNCEMENT, "thsottiaux"))

    async def test_valid_fenced_response_and_prompt_do_not_require_rules(self):
        with patch.dict(os.environ, {}, clear=True):
            cfg = Settings(_env_file=None)
        with (
            patch.object(AiConfig, "enabled", new_callable=PropertyMock, return_value=True),
            patch.object(ai_service.ai_upstream, "chat", new_callable=AsyncMock) as chat,
        ):
            chat.return_value = '```json\n{"hit": true, "reason": "明确补满额度"}\n```'
            result = await ai_service.classify_text(cfg, None, SEMANTIC_ANNOUNCEMENT, "thsottiaux")
            self.assertEqual(result, {"verdict": "hit", "reason": "明确补满额度"})
            user = chat.call_args.args[3]
            self.assertIn(SEMANTIC_ANNOUNCEMENT, user)
            self.assertNotIn("命中规则", user)


class FeishuCardNotificationTests(unittest.IsolatedAsyncioTestCase):
    def _webhook_cfg(self, *, secret: str = ""):
        token = "hook_" + secrets.token_hex(10)
        webhook = f"https://open.feishu.cn/open-apis/bot/v2/hook/{token}"
        if secret:
            return SimpleNamespace(webhook=webhook, feishu_secret=secret), token
        return FeishuConfig(webhook=webhook), token

    @staticmethod
    def _ok_resp(payload=None):
        resp = Mock(status_code=200)
        resp.json.return_value = payload if payload is not None else {"code": 0}
        return resp

    @staticmethod
    def _expected_sign(timestamp: str, secret: str) -> str:
        digest = hmac.new(f"{timestamp}\n{secret}".encode(), digestmod=hashlib.sha256).digest()
        return base64.b64encode(digest).decode()

    async def test_single_interactive_card_schema_templates_extra_and_safe_url(self):
        cfg, _ = self._webhook_cfg()
        client = SimpleNamespace(post=AsyncMock(return_value=self._ok_resp()))
        url = "https://x.com/thsottiaux/status/2026123100000000001"

        ok, err = await feishu.send(
            client,
            cfg,
            {
                "title": "🚨 Codex 重置监控命中",
                "body": "正文内容含 <at id=all>所有人</at> 标记",
                "extra": "**🌐 译文**：\n全部额度已恢复。",
                "url": url,
                "kind": "hit",
                "button_text": "查看原帖",
            },
        )
        self.assertTrue(ok)
        self.assertIsNone(err)
        client.post.assert_awaited_once()
        payload = client.post.call_args.kwargs["json"]
        self.assertEqual(payload["msg_type"], "interactive")
        self.assertNotIn("timestamp", payload)
        self.assertNotIn("sign", payload)

        card = payload["card"]
        self.assertEqual(card["config"], {"wide_screen_mode": True, "enable_forward": True})
        self.assertEqual(card["header"]["title"], {"tag": "plain_text", "content": "🚨 Codex 重置监控命中"})
        self.assertEqual(card["header"]["template"], "blue")

        elements = card["elements"]
        self.assertEqual(elements[0]["tag"], "markdown")
        self.assertIn("&lt;at id=all>", elements[0]["content"])
        self.assertNotIn("<at id=all>", elements[0]["content"])
        self.assertEqual(elements[1], {"tag": "hr"})
        self.assertEqual(elements[2], {"tag": "markdown", "content": "**🌐 译文**：\n全部额度已恢复。"})
        self.assertEqual(
            elements[3],
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "查看原帖"},
                        "type": "primary",
                        "url": url,
                    }
                ],
            },
        )

    def test_semantic_header_templates_and_unsafe_url_omission(self):
        cases = [
            ({"title": "告警", "body": "x", "kind": "alert"}, "red"),
            ({"title": "警告", "body": "x", "kind": "warning"}, "orange"),
            ({"title": "恢复", "body": "x", "kind": "recover"}, "green"),
            ({"title": "测试", "body": "x", "kind": "test"}, "green"),
            ({"title": "命中", "body": "x", "kind": "hit"}, "blue"),
            ({"title": "⚠️ 数据源异常", "body": "x"}, "red"),
            ({"title": "✅ 数据源恢复", "body": "x"}, "green"),
            ({"title": "普通消息", "body": "x"}, "blue"),
        ]
        for msg, expected_template in cases:
            with self.subTest(msg=msg):
                cards = feishu.build_cards(msg)
                self.assertEqual(len(cards), 1)
                self.assertEqual(cards[0]["card"]["header"]["template"], expected_template)

        for unsafe_url in (
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "ftp://example.com/reset",
            "https://example.com/has space",
            "not-a-url",
            "",
        ):
            with self.subTest(unsafe_url=unsafe_url):
                cards = feishu.build_cards({"title": "测试", "body": "正文", "url": unsafe_url})
                actions = [el for el in cards[0]["card"]["elements"] if el.get("tag") == "action"]
                self.assertEqual(actions, [])

    async def test_hmac_sha256_signing_on_single_and_split_cards(self):
        secret = "sec_" + secrets.token_hex(12)
        cfg, _ = self._webhook_cfg(secret=secret)
        client = SimpleNamespace(post=AsyncMock(return_value=self._ok_resp()))

        with patch.object(feishu.time, "time", return_value=1735689600):
            ok, err = await feishu.send(client, cfg, {"title": "测试卡片", "body": "短消息"})
        self.assertTrue(ok)
        self.assertIsNone(err)
        single_payload = client.post.call_args.kwargs["json"]
        self.assertEqual(single_payload["timestamp"], "1735689600")
        self.assertEqual(single_payload["sign"], self._expected_sign("1735689600", secret))

        # 2-part split: verify fresh timestamp & valid HMAC-SHA256 signature on BOTH requests
        client.post.reset_mock()
        long_body = ("全球额度已重置，请重启客户端刷新可用配额。\n" * 80).strip()
        self.assertGreater(len(long_body.encode("utf-8")), feishu.MAX_CARD_CONTENT_BYTES)
        with patch.object(feishu.time, "time", side_effect=[1735689610, 1735689611]):
            ok, err = await feishu.send(
                client,
                cfg,
                {"title": "超长公告", "body": long_body, "url": "https://x.com/thsottiaux/status/99"},
            )
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(client.post.await_count, 2)
        for call, expected_ts in zip(client.post.call_args_list, ("1735689610", "1735689611")):
            sent = call.kwargs["json"]
            self.assertEqual(sent["timestamp"], expected_ts)
            self.assertEqual(sent["sign"], self._expected_sign(expected_ts, secret))

    async def test_two_part_split_preserves_multibyte_chinese_and_action_button(self):
        cfg, _ = self._webhook_cfg()
        client = SimpleNamespace(post=AsyncMock(return_value=self._ok_resp()))
        url = "https://x.com/thsottiaux/status/2026123100000000002"

        # 连续多字节中文无空格无换行：验证按字符边界拆分不乱码、不丢字
        continuous_zh = "".join(f"第{i:03d}段额度已全量恢复生效" for i in range(160))
        self.assertGreater(len(continuous_zh.encode("utf-8")), feishu.MAX_CARD_CONTENT_BYTES)

        ok, err = await feishu.send(client, cfg, {"title": "连续中文公告", "body": continuous_zh, "url": url})
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(client.post.await_count, 2)

        p1 = client.post.call_args_list[0].kwargs["json"]
        p2 = client.post.call_args_list[1].kwargs["json"]
        self.assertEqual(p1["card"]["header"]["title"]["content"], "连续中文公告（1/2）")
        self.assertEqual(p2["card"]["header"]["title"]["content"], "连续中文公告（2/2）")

        part1_text = p1["card"]["elements"][0]["content"]
        part2_text = p2["card"]["elements"][0]["content"]
        self.assertTrue(part1_text)
        self.assertTrue(part2_text)
        self.assertEqual(part1_text + part2_text, continuous_zh)
        # 确保合法 UTF-8 往返无乱码
        self.assertEqual(part1_text.encode("utf-8").decode("utf-8"), part1_text)
        self.assertEqual(part2_text.encode("utf-8").decode("utf-8"), part2_text)
        # 按钮仅在第二张卡保留
        self.assertFalse(any(el.get("tag") == "action" for el in p1["card"]["elements"]))
        p2_actions = [el for el in p2["card"]["elements"] if el.get("tag") == "action"]
        self.assertEqual(len(p2_actions), 1)
        self.assertEqual(p2_actions[0]["actions"][0]["url"], url)

        # 同时具备正文与译文附加块且总长度超阈值：正文进卡 1，译文+按钮进卡 2
        client.post.reset_mock()
        orig = "English announcement paragraph. " * 70
        trans = "中文译文内容段落，说明所有付费账号的额度已经重置。" * 50
        ok, err = await feishu.send(
            client,
            cfg,
            {"title": "双语公告", "body": orig, "extra": trans, "url": url},
        )
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(client.post.await_count, 2)
        b1 = client.post.call_args_list[0].kwargs["json"]
        b2 = client.post.call_args_list[1].kwargs["json"]
        self.assertEqual(b1["card"]["header"]["title"]["content"], "双语公告（1/2）")
        self.assertEqual(b2["card"]["header"]["title"]["content"], "双语公告（2/2）")
        self.assertEqual(b1["card"]["elements"][0]["content"], orig.strip())
        self.assertEqual(b2["card"]["elements"][0]["content"], trans.strip())
        self.assertEqual(
            next(el for el in b2["card"]["elements"] if el.get("tag") == "action")["actions"][0]["url"],
            url,
        )

    async def test_extreme_oversize_hard_cap_clips_under_28kb_json_with_signature(self):
        secret = "sec_" + secrets.token_hex(12)
        cfg, _ = self._webhook_cfg(secret=secret)
        client = SimpleNamespace(post=AsyncMock(return_value=self._ok_resp()))
        url = "https://x.com/thsottiaux/status/2026123100000000003"
        huge_body = "超长中文重置公告正文内容，测试极限硬上限截断逻辑。\n" * 1200  # > 90 KB UTF-8
        huge_extra = "超长中文译文附加块，确保双卡都安全收敛在飞书硬上限内。\n" * 1200

        ok, err = await feishu.send(
            client,
            cfg,
            {"title": "极限超长测试", "body": huge_body, "extra": huge_extra, "url": url},
        )
        self.assertTrue(ok)
        self.assertIsNone(err)
        self.assertEqual(client.post.await_count, 2)

        for idx, call in enumerate(client.post.call_args_list, start=1):
            sent = call.kwargs["json"]
            raw_json = json.dumps(sent, ensure_ascii=False).encode("utf-8")
            self.assertLessEqual(len(raw_json), feishu.HARD_CARD_JSON_BYTES)
            self.assertEqual(sent["card"]["header"]["title"]["content"], f"极限超长测试（{idx}/2）")
            md = sent["card"]["elements"][0]["content"]
            self.assertTrue(md.endswith("…"))
            self.assertEqual(md.encode("utf-8").decode("utf-8"), md)

        p2_actions = [
            el for el in client.post.call_args_list[1].kwargs["json"]["card"]["elements"] if el.get("tag") == "action"
        ]
        self.assertEqual(len(p2_actions), 1)
        self.assertEqual(p2_actions[0]["actions"][0]["url"], url)

    async def test_hit_message_keeps_full_text_for_feishu_and_clipped_body_for_other_channels(self):
        long_tweet = ("Global Codex reset announcement with detailed rollout notes. " * 45).strip()
        long_translation = ("全球 Codex 重置公告完整译文与详细分批推送说明。" * 45).strip()
        msg = notifiers._hit_message(
            {
                "account": "thsottiaux",
                "created_at": "2026-12-31T08:00:00Z",
                "text": long_tweet,
                "url": "https://x.com/thsottiaux/status/2026123100000000004",
            },
            {"rule": "AI 判定", "terms": ["reset"]},
            notifiers.NOTIFY_TEXTS["zh"],
            extra={
                "author_name": "Tibo",
                "ai_verdict": "hit",
                "ai_reason": "明确宣布全局额度重置",
                "translation": long_translation,
            },
        )
        # 传统渠道 body 仍按 400 字截断保持兼容
        self.assertIn("…（内容过长已截断）", msg["body"])
        # 飞书卡片保留完整全文与译文，并自动拆分为两张卡
        cards = feishu.build_cards(msg)
        self.assertEqual(len(cards), 2)
        self.assertIn(long_tweet, cards[0]["card"]["elements"][0]["content"])
        self.assertIn(long_translation, cards[1]["card"]["elements"][0]["content"])

    async def test_split_error_handling_aborts_on_part1_and_hides_credentials_on_part2(self):
        secret = "sec_" + secrets.token_hex(10)
        cfg, hook_token = self._webhook_cfg(secret=secret)
        long_body = ("飞书双卡错误处理测试正文内容。\n" * 120).strip()
        msg = {"title": "错误回退测试", "body": long_body, "url": "https://x.com/thsottiaux/status/5"}

        # Part 1 返回非零 code：立即中止，绝不发 Part 2
        fail_p1 = self._ok_resp({"code": 19021, "msg": "sign match fail"})
        client_p1 = SimpleNamespace(post=AsyncMock(return_value=fail_p1))
        ok, err = await feishu.send(client_p1, cfg, msg)
        self.assertFalse(ok)
        self.assertIsNotNone(err)
        self.assertIn("part 1/2 failed", err)
        self.assertNotIn(hook_token, err)
        self.assertNotIn(secret, err)
        self.assertEqual(client_p1.post.await_count, 1)

        # Part 1 成功、Part 2 返回非零 StatusCode：清晰报错且不泄露 webhook 凭证
        ok_p1 = self._ok_resp({"code": 0})
        fail_p2 = self._ok_resp({"StatusCode": 11232, "StatusMessage": "rate limited"})
        client_p2 = SimpleNamespace(post=AsyncMock(side_effect=[ok_p1, fail_p2]))
        ok, err = await feishu.send(client_p2, cfg, msg)
        self.assertFalse(ok)
        self.assertIsNotNone(err)
        self.assertIn("part 2/2 failed", err)
        self.assertNotIn(hook_token, err)
        self.assertNotIn(secret, err)
        self.assertEqual(client_p2.post.await_count, 2)

        # Part 2 HTTP 500：不调用 raise_for_status，错误文本仅包含状态码而不泄露 webhook URL
        http_500 = Mock(status_code=500)
        http_500.json.side_effect = ValueError("not json")
        client_http = SimpleNamespace(post=AsyncMock(side_effect=[ok_p1, http_500]))
        ok, err = await feishu.send(client_http, cfg, msg)
        self.assertFalse(ok)
        self.assertEqual(err, "part 2/2 failed: HTTP 500")
        self.assertNotIn(hook_token, err)
        self.assertNotIn(secret, err)


if __name__ == "__main__":
    unittest.main()
