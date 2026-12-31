"""访客订阅使用独立确认与管理能力，不需要也不授予管理员权限。"""

import time
from collections import OrderedDict, deque
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.errors import BizError
from app.schemas.common import ok
from app.services import subscriptions

router = APIRouter()
_MAX_RATE_KEYS = 1000
_requests: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()


def _normalize_origin(raw: str, *, origin_only: bool = False) -> str:
    parsed = urlsplit((raw or "").strip().rstrip("/"))
    scheme = parsed.scheme.lower()
    if (
        scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return ""
    if origin_only and (parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    host = parsed.hostname.lower()
    host_part = f"[{host}]" if ":" in host else host
    default_port = 80 if scheme == "http" else 443
    return f"{scheme}://{host_part}" if port is None or port == default_port else f"{scheme}://{host_part}:{port}"


def _rate_limit_rule(path: str) -> tuple[int, int]:
    return (3600, 5) if path.endswith("/email") else (60, 30)


def protect(request: Request):
    origin = request.headers.get("origin")
    if origin:
        normalized = _normalize_origin(origin, origin_only=True)
        allowed = set(request.app.state.cfg.public_origins())
        base_origin = _normalize_origin(str(request.base_url))
        if base_origin:
            allowed.add(base_origin)
        if not normalized or normalized not in allowed:
            raise BizError(403, "不允许跨站订阅请求")
    now = time.monotonic()
    key = (request.client.host if request.client else "unknown", request.url.path)
    window, maximum = _rate_limit_rule(request.url.path)
    # 先按各自路由窗口清理已过期桶，仍超上限时按 LRU 淘汰最久未活跃桶，避免满桶全局 429 误伤正常访客
    if key not in _requests and len(_requests) >= _MAX_RATE_KEYS:
        for previous in list(_requests):
            prev_window, _ = _rate_limit_rule(previous[1])
            prev_queue = _requests[previous]
            if not prev_queue or prev_queue[-1] < now - prev_window:
                del _requests[previous]
        while len(_requests) >= _MAX_RATE_KEYS:
            _requests.popitem(last=False)
    queue = _requests.get(key)
    if queue is None:
        queue = deque()
        _requests[key] = queue
    else:
        _requests.move_to_end(key)
    while queue and queue[0] < now - window:
        queue.popleft()
    if len(queue) >= maximum:
        raise BizError(429, "请求过于频繁，请稍后重试")
    queue.append(now)


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kinds: list[Literal["quota", "card"]] = Field(min_length=1, max_length=2)
    phases: list[Literal["completed", "scheduled"]] = Field(min_length=1, max_length=2)
    lang: Literal["zh", "en"] = "zh"

    @field_validator("kinds", "phases", mode="after")
    @classmethod
    def _dedupe(cls, value: list[Any]) -> list[Any]:
        return list(dict.fromkeys(value))


class EmailInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(
        min_length=3,
        max_length=254,
        pattern=r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}$",
    )
    preferences: Preferences
    consent: Literal[True]


class PushKeys(BaseModel):
    model_config = ConfigDict(extra="forbid")
    p256dh: str = Field(min_length=80, max_length=100)
    auth: str = Field(min_length=20, max_length=30)


class PushData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: str = Field(min_length=10, max_length=4096)
    keys: PushKeys


class PushInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subscription: PushData
    preferences: Preferences
    consent: Literal[True]


class TokenInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=40, max_length=300, pattern=r"^[A-Za-z0-9_.-]+$")


class PreferencesInput(TokenInput):
    model_config = ConfigDict(extra="forbid")
    preferences: Preferences


@router.get("/api/subscriptions/options")
async def options(request: Request):
    return ok(subscriptions.readiness(request.app.state.cfg))


@router.post("/api/subscriptions/email", dependencies=[Depends(protect)])
async def subscribe_email(request: Request, body: EmailInput):
    return ok(
        await subscriptions.subscribe(request.app.state.cfg, "email", body.email.lower(), body.preferences.model_dump())
    )


@router.post("/api/subscriptions/webpush", dependencies=[Depends(protect)])
async def subscribe_push(request: Request, body: PushInput):
    import json

    destination = json.dumps(subscriptions.valid_push(body.subscription.model_dump()), sort_keys=True)
    return ok(
        await subscriptions.subscribe(request.app.state.cfg, "webpush", destination, body.preferences.model_dump())
    )


@router.post("/api/subscriptions/confirm", dependencies=[Depends(protect)])
async def confirm(request: Request, body: TokenInput):
    return ok(await subscriptions.confirm(request.app.state.cfg, body.token))


@router.post("/api/subscriptions/manage", dependencies=[Depends(protect)])
async def manage(request: Request, body: TokenInput):
    return ok(await subscriptions.manage(request.app.state.cfg, body.token))


@router.post("/api/subscriptions/preferences", dependencies=[Depends(protect)])
async def preferences(request: Request, body: PreferencesInput):
    return ok(await subscriptions.manage(request.app.state.cfg, body.token, body.preferences.model_dump()))


@router.post("/api/subscriptions/unsubscribe", dependencies=[Depends(protect)])
async def unsubscribe(request: Request, body: TokenInput):
    return ok(await subscriptions.manage(request.app.state.cfg, body.token, unsubscribe=True))
