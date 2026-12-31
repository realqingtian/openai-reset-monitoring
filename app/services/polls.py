"""轮询日志查询：面板检查日志列表。"""

from __future__ import annotations

from app.core.config import Settings
from app.core.security import collect_secrets, safe_error
from app.repositories import polls as poll_repo
from app.schemas import PollOut


async def list_polls(limit: int, cfg: Settings | None = None) -> list[PollOut]:
    """最近 N 条检查日志（按时间倒序），供 /api/polls 展示；公开接口统一脱敏上游错误。"""
    rows = await poll_repo.recent_polls(limit)
    secrets = collect_secrets(cfg) if cfg is not None else ()
    for row in rows:
        if row.get("error"):
            row["error"] = safe_error(row["error"], secrets=secrets)
    return [PollOut.model_validate(r) for r in rows]
