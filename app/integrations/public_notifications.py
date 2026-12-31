"""标准 SMTP 与可选 pywebpush；失败只返回类型/HTTP 状态，不输出目的地址或凭证。"""

import asyncio
import json
import smtplib
import ssl
from email.message import EmailMessage
from typing import Optional

from app.core.config import Settings


def _mail(cfg: Settings, recipient: str, subject: str, body: str) -> None:
    message = EmailMessage()
    message["From"] = cfg.monitor_smtp_from
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    connection = (
        smtplib.SMTP_SSL(cfg.monitor_smtp_host, cfg.monitor_smtp_port, timeout=12, context=ssl.create_default_context())
        if cfg.monitor_smtp_ssl
        else smtplib.SMTP(cfg.monitor_smtp_host, cfg.monitor_smtp_port, timeout=12)
    )
    with connection as smtp:
        if cfg.monitor_smtp_starttls and not cfg.monitor_smtp_ssl:
            smtp.starttls(context=ssl.create_default_context())
        if cfg.monitor_smtp_user:
            smtp.login(cfg.monitor_smtp_user, cfg.monitor_smtp_password)
        smtp.send_message(message)


MAX_PUSH_PAYLOAD_BYTES = 3900
_THREAD_TIMEOUT_SECONDS = 20.0


def _clip_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _normalize_vapid_key(key: str) -> str:
    # .env 或容器环境变量常把多行 PEM 私钥写成字面量 \n，这里还原为真实换行
    return (key or "").strip().replace("\\n", "\n")


def _encode_push_payload(payload: dict, max_bytes: int = MAX_PUSH_PAYLOAD_BYTES) -> str:
    """将 WebPush 负载序列化为严格小于 max_bytes UTF-8 字节的 JSON，防止超出 4KB 加密上限。"""
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) < max_bytes:
        return encoded
    slim = dict(payload)
    if isinstance(slim.get("body"), str):
        body = slim["body"]
        while body:
            slim["body"] = body
            encoded = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
            excess = len(encoded.encode("utf-8")) - (max_bytes - 1)
            if excess <= 0:
                return encoded
            body_bytes = len(body.encode("utf-8"))
            if body_bytes <= excess + 3:
                body = ""
                break
            body = _clip_utf8(body, body_bytes - excess - 3).rstrip() + "…"
        slim["body"] = ""
        encoded = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) < max_bytes:
            return encoded
    slim.pop("source_ids", None)
    encoded = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) < max_bytes:
        return encoded
    fallback = {k: v for k, v in slim.items() if k in ("title", "url", "tag", "kind", "phase") and isinstance(v, str)}
    if "title" in fallback:
        fallback["title"] = _clip_utf8(fallback["title"], 200)
    encoded = json.dumps(fallback, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) < max_bytes:
        return encoded
    return json.dumps({"title": _clip_utf8(str(payload.get("title") or ""), 200)}, ensure_ascii=False)


async def send_email(cfg: Settings, recipient: str, subject: str, body: str) -> tuple[bool, Optional[str]]:
    try:
        await asyncio.wait_for(asyncio.to_thread(_mail, cfg, recipient, subject, body), timeout=_THREAD_TIMEOUT_SECONDS)
        return True, None
    except asyncio.TimeoutError:
        return False, "TimeoutError"
    except Exception as error:
        return False, type(error).__name__


def _push(cfg: Settings, subscription: dict, payload: dict) -> tuple[bool, bool, Optional[str]]:
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        return False, False, "dependency_unavailable"
    try:
        webpush(
            subscription_info=subscription,
            data=_encode_push_payload(payload),
            vapid_private_key=_normalize_vapid_key(cfg.monitor_vapid_private_key),
            vapid_claims={"sub": cfg.monitor_vapid_subject},
            ttl=3600,
            timeout=12,
        )
        return True, False, None
    except WebPushException as error:
        code = error.response.status_code if error.response is not None else 0
        return False, code in {404, 410}, f"webpush_http_{code}"
    except Exception as error:
        return False, False, type(error).__name__


async def send_push(cfg: Settings, subscription: dict, payload: dict) -> tuple[bool, bool, Optional[str]]:
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_push, cfg, subscription, payload), timeout=_THREAD_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        return False, False, "TimeoutError"
