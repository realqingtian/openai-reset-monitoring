"""翻译查询路由。"""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from app.core.security import require_login
from app.schemas import TranslateOut, UnifiedResponse, ok
from app.services import translate as translate_service

router = APIRouter()


@router.get("/api/translate", response_model=UnifiedResponse[TranslateOut], dependencies=[Depends(require_login)])
async def api_translate(
    request: Request,
    id: str = Query(..., min_length=1, max_length=128),
    to: Literal["zh", "en"] = Query("zh"),
):
    """按需翻译推文内容。推文不可变，译文以 (tweet_id, lang) 缓存后永久复用；AI 优先，失败回退免费通道。"""
    return ok(await translate_service.translate_tweet(request.app.state.cfg, request.app.state.client, id, to))
