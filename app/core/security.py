"""JWT 登录鉴权、登录防爆破限流与上游错误凭据脱敏。

口径与项目「填了即启用，留空即停用」的约定一致：MONITOR_ADMIN_PASSWORD 未配置时
鉴权整体关闭，一切匿名放行；配置后读接口保持公开（面板匿名可看），写操作需登录。
decode 显式锁定 HS256 算法白名单，杜绝 alg 混淆类攻击；密钥未显式配置时从管理员
口令派生（重启不掉 token，改口令即全量失效）。
"""

from __future__ import annotations

import re
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, quote, urlsplit

import jwt
from fastapi import Header, Request

from app.core.errors import BizError
from app.core.timeutil import iso_utc

if TYPE_CHECKING:
    from app.core.config import Settings

_ALGO = "HS256"

# 登录失败滑动窗口限流：单 IP 与全局双阈值，防止并发绕过单次 sleep 爆破。
LOGIN_WINDOW_SECONDS = 300.0
LOGIN_MAX_IP_FAILURES = 5
LOGIN_MAX_GLOBAL_FAILURES = 30
LOGIN_MAX_TRACKED_IPS = 1024

_login_ip_failures: OrderedDict[str, deque[float]] = OrderedDict()
_login_global_failures: deque[float] = deque()

_SECRET_FIELD_MARKERS = ("key", "token", "password", "secret", "webhook", "bark_url")
_SECRET_QUERY_KEYS = frozenset({"access_token", "api_key", "apikey", "key", "token", "secret", "sign", "password"})
_GENERIC_PATH_SEGMENTS = frozenset({"send", "push", "hook", "hooks", "webhook", "webhooks", "bot", "v1", "v2"})

_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+\S+")
_QUERY_SECRET_RE = re.compile(
    r"(?i)((?:[?&]|\b)(?:access_token|api_?key|key|token|secret|sign|password)=)[^&\s\"'<>`]+"
)
_TELEGRAM_BOT_RE = re.compile(r"/bot[0-9A-Za-z:_-]+(?=/|\s|$|[\"'<>`])")
_WEBHOOK_PATH_RE = re.compile(r"(?i)(/(?:hook|hooks|webhook|webhooks)/)[^/?#\s\"'<>`]+")
_BARK_PATH_RE = re.compile(r"(?i)(day\.app/)[^/?#\s\"'<>`]+")
_URL_RE = re.compile(r"https?://[^\s<>'\"`)]+")


def _normalize_ip(ip: str | None) -> str:
    return (ip or "").strip() or "unknown"


def _prune_deque(bucket: deque[float], cutoff: float) -> None:
    while bucket and bucket[0] < cutoff:
        bucket.popleft()


def _prune_login_buckets(now: float) -> None:
    cutoff = now - LOGIN_WINDOW_SECONDS
    _prune_deque(_login_global_failures, cutoff)
    expired = [key for key, bucket in _login_ip_failures.items() if not bucket or bucket[-1] < cutoff]
    for key in expired:
        del _login_ip_failures[key]


def check_login_rate_limit(ip: str) -> None:
    """检查登录限流：单 IP 或全局滑动窗口达到上限时抛出 429 BizError。"""
    now = time.monotonic()
    cutoff = now - LOGIN_WINDOW_SECONDS
    _prune_deque(_login_global_failures, cutoff)
    if len(_login_global_failures) >= LOGIN_MAX_GLOBAL_FAILURES:
        raise BizError(429, "登录失败次数过多，请稍后重试")
    norm_ip = _normalize_ip(ip)
    bucket = _login_ip_failures.get(norm_ip)
    if bucket is not None:
        _prune_deque(bucket, cutoff)
        if not bucket:
            del _login_ip_failures[norm_ip]
        elif len(bucket) >= LOGIN_MAX_IP_FAILURES:
            raise BizError(429, "登录失败次数过多，请稍后重试")


def record_login_failure(ip: str) -> None:
    """记录一次失败登录；按过期优先 + LRU 淘汰控制内存上界。"""
    now = time.monotonic()
    cutoff = now - LOGIN_WINDOW_SECONDS
    _prune_deque(_login_global_failures, cutoff)
    _login_global_failures.append(now)

    norm_ip = _normalize_ip(ip)
    bucket = _login_ip_failures.get(norm_ip)
    if bucket is None:
        if len(_login_ip_failures) >= LOGIN_MAX_TRACKED_IPS:
            _prune_login_buckets(now)
        while len(_login_ip_failures) >= LOGIN_MAX_TRACKED_IPS:
            _login_ip_failures.popitem(last=False)
        bucket = deque()
        _login_ip_failures[norm_ip] = bucket
    else:
        _prune_deque(bucket, cutoff)
        _login_ip_failures.move_to_end(norm_ip)
    bucket.append(now)


def clear_login_failures(ip: str) -> None:
    """登录成功后清空该 IP 的失败计数。"""
    _login_ip_failures.pop(_normalize_ip(ip), None)


def reset_login_limiter() -> None:
    """清空登录限流状态（仅供自动化测试复位使用）。"""
    _login_ip_failures.clear()
    _login_global_failures.clear()


def collect_secrets(cfg: Settings | None) -> tuple[str, ...]:
    """从配置提取需脱敏的凭证字面量（含 webhook/Bark URL 中的尾段或查询令牌），按长度降序去重。"""
    if cfg is None:
        return ()
    found: set[str] = set()
    for key, val in cfg.model_dump().items():
        if not isinstance(val, str):
            continue
        raw = val.strip()
        if not raw or not any(marker in key for marker in _SECRET_FIELD_MARKERS):
            continue
        found.add(raw)
        encoded = quote(raw, safe="")
        if encoded != raw:
            found.add(encoded)
        # webhook / bark_url 常把密钥放在查询参数或末尾路径段，一并提取防止仅回显片段时泄露
        if "webhook" in key or "bark_url" in key:
            parsed = urlsplit(raw)
            for qk, qv in parse_qsl(parsed.query, keep_blank_values=False):
                if qk.lower() in _SECRET_QUERY_KEYS and qv:
                    found.add(qv)
            segments = [seg for seg in parsed.path.split("/") if seg]
            if segments:
                tail = segments[-1]
                if len(tail) >= 6 and tail.lower() not in _GENERIC_PATH_SEGMENTS:
                    found.add(tail)
    return tuple(sorted(found, key=len, reverse=True))


def safe_error(
    text: str | None,
    cfg: Settings | None = None,
    *,
    secrets: Sequence[str] | None = None,
) -> str:
    """对上游异常与日志中的凭据、令牌、Webhook/Bark/Telegram 路径及 URL 统一脱敏并截断。"""
    if not text:
        return ""
    value = str(text)
    secret_list: Sequence[str]
    if secrets is not None:
        secret_list = tuple(sorted({s for s in secrets if s}, key=len, reverse=True))
    elif cfg is not None:
        secret_list = collect_secrets(cfg)
    else:
        secret_list = ()
    for secret in secret_list:
        value = value.replace(secret, "[redacted]")
    # 即使未传 cfg 或上游回显了相对路径/重定向目标，仍通过模式匹配兜底剥离敏感参数与 URL
    value = _BEARER_RE.sub(r"\1 [redacted]", value)
    value = _QUERY_SECRET_RE.sub(r"\1[redacted]", value)
    value = _TELEGRAM_BOT_RE.sub("/bot[redacted]", value)
    value = _WEBHOOK_PATH_RE.sub(r"\1[redacted]", value)
    value = _BARK_PATH_RE.sub(r"\1[redacted]", value)
    value = _URL_RE.sub("[upstream URL]", value)
    return value[:500]


def create_access_token(cfg: Settings, username: str) -> tuple[str, str]:
    """签发 JWT，返回 (token, 过期时间 ISO 字符串)。"""
    now = datetime.now(timezone.utc)
    expire = now + timedelta(hours=cfg.monitor_token_expire_hours)
    payload = {"sub": username, "iat": now, "exp": expire}
    return jwt.encode(payload, cfg.jwt_secret, algorithm=_ALGO), iso_utc(expire)


def bearer_identity(cfg: Settings, authorization: str | None) -> str | None:
    """校验 Authorization: Bearer 头。合法返回用户名；未配置鉴权/头缺失/token 非法或过期返回 None。"""
    if not cfg.auth_enabled or not authorization or not authorization.lower().startswith("bearer "):
        return None
    token = authorization[7:].strip()
    if not token:
        return None
    try:
        payload = jwt.decode(token, cfg.jwt_secret, algorithms=[_ALGO])
    except jwt.PyJWTError:
        return None
    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        return None
    expected_user = (cfg.monitor_admin_user or "").strip()
    if expected_user and not secrets.compare_digest(sub.strip(), expected_user):
        return None
    return sub


def check_credentials(cfg: Settings, username: str | None, password: str | None) -> bool:
    """账密校验：常量时间比较，避免时序侧信道。"""
    if not cfg.auth_enabled:
        return False
    ok_user = secrets.compare_digest((username or "").strip(), cfg.monitor_admin_user.strip())
    ok_pass = secrets.compare_digest(password or "", cfg.monitor_admin_password)
    return ok_user and ok_pass


def require_login(request: Request, authorization: str | None = Header(default=None)) -> str:
    """口令留空时按配置放行操作；启用鉴权后仍严格校验 JWT。"""
    cfg = request.app.state.cfg
    if not cfg.auth_enabled:
        return cfg.monitor_admin_user
    user = bearer_identity(cfg, authorization)
    if not user:
        raise BizError(401, "需要登录（Authorization: Bearer <token>，经 POST /api/login 获取）")
    return user


def optional_login(request: Request, authorization: str | None = Header(default=None)) -> str | None:
    """宽松依赖：返回登录用户名或 None，供「匿名降级」的读接口（如 24h 窗口钳制）使用。"""
    return bearer_identity(request.app.state.cfg, authorization)
