"""飞书群机器人 Webhook（交互式卡片 v1.0 + 超长自动双卡拆分 + 可选 HMAC-SHA256 签名）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from bisect import bisect_left
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from app.core.config import FeishuConfig

# 单卡正文（含附加块）UTF-8 字节阈值：常规公告+译文（~2 KB）单卡展示，超长正文自动拆成两张卡
MAX_CARD_CONTENT_BYTES = 3600
# 单卡 JSON 序列化触发拆分的阈值（飞书 Webhook 卡片上限约 30 KB，预留签名与结构开销）
MAX_CARD_JSON_BYTES = 24_000
# 单张卡片（含拆分后的单半张与签名字段）的 JSON 硬上限：超出时按 UTF-8 字符边界截断并补省略号
HARD_CARD_JSON_BYTES = 28_000
# 为顶层 timestamp + sign 签名字段预留的字节开销（实际约 85 字节，留足余量）
SIGN_OVERHEAD_BYTES = 160
# 卡片标题最大 UTF-8 字节数（留足（1/2）/（2/2）后缀空间）
MAX_TITLE_BYTES = 240
# 允许渲染为跳转按钮的最大 URL 字节长度，避免极端超长链接挤爆卡片预算
MAX_BUTTON_URL_BYTES = 4096

DEFAULT_BUTTON_TEXT = "查看原帖"

_KIND_TEMPLATES: dict[str, str] = {
    "alert": "red",
    "error": "red",
    "outage": "red",
    "down": "red",
    "warning": "orange",
    "warn": "orange",
    "recover": "green",
    "recovered": "green",
    "recovery": "green",
    "test": "green",
    "ok": "green",
    "hit": "blue",
    "reset": "blue",
    "announcement": "blue",
}

_ALERT_TITLE_MARKERS = ("⚠️", "异常", "故障", "失败", "Source Down", "Alert", "Error")
_POSITIVE_TITLE_MARKERS = ("✅", "恢复", "Recovered", "🔔", "测试", "Test")
# 中和第三方正文里意外出现的飞书 <at ...> 提及标签，避免误触发 @所有人
_FEISHU_AT_TAG_RE = re.compile(r"(?i)<(\s*/?\s*at\b)")


def is_configured(cfg: FeishuConfig) -> bool:
    return bool(cfg.webhook.strip())


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _json_bytes(payload: Mapping[str, Any]) -> int:
    """按实际 UTF-8 JSON 字节数测算卡片大小（httpx 使用 ensure_ascii=False 发送）。"""
    return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _sanitize_markdown(text: str) -> str:
    """规范化换行并中和 <at ...> 提及标签，保留原有 Markdown 排版。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return ""
    return _FEISHU_AT_TAG_RE.sub(r"&lt;\1", normalized)


def _extract_extra(raw: Any) -> str:
    """提取附加块文本（支持字符串或含译文/字段的字典）。"""
    if isinstance(raw, str):
        return _sanitize_markdown(raw)
    if isinstance(raw, Mapping):
        parts: list[str] = []
        for value in raw.values():
            if isinstance(value, str) and value.strip():
                parts.append(_sanitize_markdown(value))
        return "\n\n".join(parts)
    return ""


def _safe_http_url(raw: Any) -> str:
    """仅放行合法的 http/https URL，拦截 javascript:/data: 等不安全协议。"""
    if not isinstance(raw, str):
        return ""
    url = raw.strip()
    if not url or any(ch.isspace() for ch in url):
        return ""
    if _utf8_len(url) > MAX_BUTTON_URL_BYTES:
        return ""
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    return url


def _clip_utf8_bytes(text: str, limit: int, suffix: str = "…") -> str:
    """按 UTF-8 字节预算安全截断字符串，绝不在多字节字符中间断开。"""
    if _utf8_len(text) <= limit:
        return text
    suffix_bytes = _utf8_len(suffix)
    if limit <= suffix_bytes:
        return suffix[:limit] if _utf8_len(suffix) <= limit else ""
    raw = text.encode("utf-8")[: limit - suffix_bytes]
    clipped = raw.decode("utf-8", errors="ignore").rstrip()
    return f"{clipped}{suffix}" if clipped else suffix


def _resolve_template(msg: Mapping[str, Any]) -> str:
    """根据消息语义（kind 优先，其次标题关键字）选择飞书卡片顶栏主题色。"""
    kind = str(msg.get("kind") or "").strip().lower()
    if kind in _KIND_TEMPLATES:
        return _KIND_TEMPLATES[kind]
    title = str(msg.get("title") or "")
    if any(marker in title for marker in _ALERT_TITLE_MARKERS):
        return "red"
    if any(marker in title for marker in _POSITIVE_TITLE_MARKERS):
        return "green"
    return "blue"


def _split_text_in_two(text: str) -> tuple[str, str]:
    """将超长文本按 UTF-8 字节中点附近拆成两段非空文本，优先在段落 / 换行 / 标点 / 空白处切分。"""
    stripped = text.strip()
    if len(stripped) <= 1:
        return stripped, ""

    # 预计算每个 Unicode 字符边界的累计 UTF-8 字节数，天然保证绝不切碎多字节字符
    prefix_bytes: list[int] = [0]
    total = 0
    for ch in stripped:
        total += len(ch.encode("utf-8"))
        prefix_bytes.append(total)

    target = total // 2
    low = int(total * 0.25)
    high = int(total * 0.75)

    for sep, keep_left in (
        ("\n\n", 0),
        ("\n", 0),
        ("。", 1),
        ("！", 1),
        ("？", 1),
        (". ", 1),
        ("! ", 1),
        ("? ", 1),
        (" ", 0),
    ):
        best_idx: int | None = None
        best_dist = total + 1
        start = 0
        while True:
            pos = stripped.find(sep, start)
            if pos == -1:
                break
            split_at = pos + keep_left
            left_bytes = prefix_bytes[split_at]
            if low <= left_bytes <= high:
                dist = abs(left_bytes - target)
                if dist < best_dist:
                    left_cand = stripped[:split_at].rstrip()
                    right_cand = stripped[pos + len(sep) :].lstrip()
                    if left_cand and right_cand:
                        best_dist = dist
                        best_idx = pos
            start = pos + len(sep)
        if best_idx is not None:
            left = stripped[: best_idx + keep_left].rstrip()
            right = stripped[best_idx + len(sep) :].lstrip()
            if left and right:
                return left, right

    idx = bisect_left(prefix_bytes, target)
    idx = max(1, min(idx, len(stripped) - 1))
    left = stripped[:idx].rstrip()
    right = stripped[idx:].lstrip()
    if not left or not right:
        return stripped[:idx], stripped[idx:]
    return left, right


def _clip_text_to_fit(text: str, fits: Callable[[str], bool], suffix: str = "…") -> str:
    """二分查找满足 fits() 的最长前缀并追加省略号，尽量在换行或空白处收口。"""
    if fits(text):
        return text
    if not fits(suffix):
        fits("")
        return ""

    lo, hi = 0, len(text)
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = text[:mid].rstrip() + suffix
        if fits(candidate):
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1

    if best > 1:
        window_start = max(1, best - 64)
        for sep in ("\n", " "):
            pos = text.rfind(sep, window_start, best)
            if pos > window_start:
                cand = text[:pos].rstrip() + suffix
                if cand != suffix and fits(cand):
                    return cand

    result = text[:best].rstrip() + suffix
    fits(result)
    return result


def _enforce_hard_limit(
    payload: dict[str, Any],
    max_bytes: int = HARD_CARD_JSON_BYTES - SIGN_OVERHEAD_BYTES,
) -> dict[str, Any]:
    """硬上限兜底：保证序列化后的单卡 JSON（预留签名开销后）不超过飞书硬限制。"""
    if _json_bytes(payload) <= max_bytes:
        return payload

    elements: list[dict[str, Any]] = payload["card"]["elements"]
    md_indices = [i for i, el in enumerate(elements) if el.get("tag") == "markdown"]
    if not md_indices:
        return payload

    for idx in sorted(md_indices, key=lambda i: len(str(elements[i].get("content") or "")), reverse=True):
        if _json_bytes(payload) <= max_bytes:
            break
        original = str(elements[idx].get("content") or "")
        if not original:
            continue

        def _fits(candidate: str, *, _idx: int = idx) -> bool:
            elements[_idx]["content"] = candidate
            return _json_bytes(payload) <= max_bytes

        elements[idx]["content"] = _clip_text_to_fit(original, _fits)
    return payload


def _build_card_payload(
    title: str,
    template: str,
    sections: list[str],
    *,
    url: str = "",
    button_text: str = DEFAULT_BUTTON_TEXT,
    enforce_limit: bool = True,
) -> dict[str, Any]:
    """组装单张飞书交互式卡片 v1.0 请求体。"""
    clean_sections = [s for s in sections if s]
    elements: list[dict[str, Any]] = []
    for i, section in enumerate(clean_sections):
        if i > 0:
            elements.append({"tag": "hr"})
        elements.append({"tag": "markdown", "content": section})
    if not elements:
        elements.append({"tag": "markdown", "content": title or " "})

    if url:
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": button_text},
                        "type": "primary",
                        "url": url,
                    }
                ],
            }
        )

    payload: dict[str, Any] = {
        "msg_type": "interactive",
        "card": {
            "config": {
                "wide_screen_mode": True,
                "enable_forward": True,
            },
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": template,
            },
            "elements": elements,
        },
    }
    if enforce_limit:
        return _enforce_hard_limit(payload)
    return payload


def build_cards(msg: Mapping[str, Any]) -> list[dict[str, Any]]:
    """构造 1 张或 2 张飞书交互式卡片请求体；内容超阈值时自动拆为（1/2）与（2/2）。"""
    raw_title = str(msg.get("title") or "").strip() or "Codex Reset Monitor"
    base_title = _clip_utf8_bytes(raw_title, MAX_TITLE_BYTES)
    template = _resolve_template(msg)
    safe_url = _safe_http_url(msg.get("url"))
    button_text = str(msg.get("button_text") or "").strip() or DEFAULT_BUTTON_TEXT

    # 优先使用卡片专用正文（保留未截断全文与加粗排版），直接调用时回退 msg["body"]
    raw_body = msg.get("card_body") if msg.get("card_body") is not None else msg.get("body")
    body = _sanitize_markdown(str(raw_body or ""))
    extra = _extract_extra(msg.get("extra"))

    single_sections = [s for s in (body, extra) if s]
    single_card = _build_card_payload(
        base_title,
        template,
        single_sections,
        url=safe_url,
        button_text=button_text,
        enforce_limit=False,
    )

    content_bytes = _utf8_len(body) + _utf8_len(extra)
    single_limit = MAX_CARD_JSON_BYTES - SIGN_OVERHEAD_BYTES
    if content_bytes <= MAX_CARD_CONTENT_BYTES and _json_bytes(single_card) <= single_limit:
        return [single_card]

    # 需要拆分两张卡：根据 body / extra 分布选择最自然的语义边界，尽量避免无谓截断
    title_1 = f"{base_title}（1/2）"
    title_2 = f"{base_title}（2/2）"
    hard_budget = HARD_CARD_JSON_BYTES - SIGN_OVERHEAD_BYTES

    part1_sections: list[str]
    part2_sections: list[str]

    if body and extra:
        probe_1 = _build_card_payload(title_1, template, [body], enforce_limit=False)
        probe_2 = _build_card_payload(
            title_2,
            template,
            [extra],
            url=safe_url,
            button_text=button_text,
            enforce_limit=False,
        )
        body_fits = _json_bytes(probe_1) <= hard_budget
        extra_fits = _json_bytes(probe_2) <= hard_budget
        if body_fits and extra_fits:
            # 两段均未超单卡硬上限：原文进卡 1，译文/附加块进卡 2，语义边界最清晰
            part1_sections = [body]
            part2_sections = [extra]
        elif not body_fits and extra_fits and _utf8_len(extra) <= hard_budget // 2:
            # 仅正文超硬上限：拆分正文，后半段与附加块同放卡 2，避免卡 1 过早截断
            b1, b2 = _split_text_in_two(body)
            part1_sections = [b1]
            part2_sections = [s for s in (b2, extra) if s]
        elif body_fits and not extra_fits and _utf8_len(body) <= hard_budget // 2:
            # 仅附加块超硬上限：拆分附加块，前半段跟正文放卡 1，后半段放卡 2
            e1, e2 = _split_text_in_two(extra)
            part1_sections = [s for s in (body, e1) if s]
            part2_sections = [e2] if e2 else [extra]
        else:
            # 两侧均超大：各自独占一卡并分别按硬上限安全收口
            part1_sections = [body]
            part2_sections = [extra]
    else:
        combined = body or extra
        p1, p2 = _split_text_in_two(combined)
        if not p2:
            # 极端不可拆分的单字符情形：保持单卡，绝不发送空白第二张卡
            return [_enforce_hard_limit(single_card)]
        part1_sections = [p1]
        part2_sections = [p2]

    card_1 = _build_card_payload(title_1, template, part1_sections)
    card_2 = _build_card_payload(
        title_2,
        template,
        part2_sections,
        url=safe_url,
        button_text=button_text,
    )
    return [card_1, card_2]


def _generate_sign(timestamp: str, secret: str) -> str:
    """飞书自定义机器人签名：Base64(HMAC-SHA256(key=f'{timestamp}\\n{secret}', msg=b''))。"""
    key = f"{timestamp}\n{secret}".encode()
    digest = hmac.new(key, digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def _get_secret(cfg: Any) -> str:
    return str(getattr(cfg, "feishu_secret", None) or getattr(cfg, "secret", None) or "").strip()


def _attach_signature(payload: dict[str, Any], secret: str) -> dict[str, Any]:
    if not secret:
        return payload
    timestamp = str(int(time.time()))
    signed = dict(payload)
    signed["timestamp"] = timestamp
    signed["sign"] = _generate_sign(timestamp, secret)
    return signed


def _check_response(data: dict[str, Any] | None, err: str | None) -> tuple[bool, str | None]:
    if err is not None or data is None:
        return False, err or "empty response"
    raw_code = data.get("code")
    if raw_code is None:
        raw_code = data.get("StatusCode", 0)
    try:
        code = int(raw_code or 0)
    except (TypeError, ValueError):
        return False, str(data)[:200]
    if code == 0:
        return True, None
    return False, str(data)[:200]


async def send(client: Any, cfg: FeishuConfig, msg: Mapping[str, Any]) -> tuple[bool, str | None]:
    from . import post_json

    payloads = build_cards(msg)
    secret = _get_secret(cfg)
    total = len(payloads)

    for idx, card_payload in enumerate(payloads, start=1):
        signed_payload = _attach_signature(card_payload, secret)
        data, err = await post_json(client, cfg.webhook, signed_payload)
        ok, check_err = _check_response(data, err)
        if not ok:
            if total > 1:
                return False, f"part {idx}/{total} failed: {check_err}"
            return False, check_err

    return True, None
