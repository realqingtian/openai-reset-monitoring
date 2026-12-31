"""标准文档下载位于 /api 之外，保持业务 JSON 包体契约。"""

from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from app.schemas.event import EventKind
from app.services import events, exports

router = APIRouter()


@router.get("/calendar.ics")
async def calendar_file(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    kind: Annotated[Optional[EventKind], Query()] = None,
    lang: Literal["zh", "en"] = "en",
):
    rows = await events.all_events(request.app.state.cfg)
    selected = [event for event in rows if kind is None or event.kind == kind][:limit]
    return Response(
        exports.calendar(selected, lang),
        media_type="text/calendar",
        headers={
            "Content-Disposition": 'attachment; filename="reset-announcements.ics"',
            "Cache-Control": "public, max-age=60",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/feed.atom")
@router.get("/feed.rss")
async def syndication(
    request: Request,
    limit: int = Query(50, ge=1, le=100),
    kind: Annotated[Optional[EventKind], Query()] = None,
    lang: Literal["zh", "en"] = "en",
):
    cfg = request.app.state.cfg
    rows = await events.all_events(cfg)
    selected = [event for event in rows if kind is None or event.kind == kind][:limit]
    fmt = "atom" if request.url.path.endswith(".atom") else "rss"
    # 优先用配置的公开基地址生成 Atom/RSS id 与 link；回退到请求 Host 时改用 private 缓存，防止 Host 头投毒污染公共缓存
    configured_base = cfg.preferred_public_base_url()
    base_url = configured_base or str(request.base_url).rstrip("/")
    cache_control = "public, max-age=60" if configured_base else "private, max-age=60"
    return Response(
        exports.feed(selected, base_url, fmt, lang),
        media_type=f"application/{fmt}+xml",
        headers={"Cache-Control": cache_control, "X-Content-Type-Options": "nosniff"},
    )
