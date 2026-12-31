"""Bark（iOS）推送。server_url 形如 https://api.day.app/你的Key，采用 JSON POST 避免标题/正文中的斜杠拆裂路径。"""

from app.core.config import BarkConfig


def is_configured(cfg: BarkConfig) -> bool:
    return bool(cfg.server_url.strip())


async def send(client, cfg: BarkConfig, msg):
    from . import post_json

    server = (cfg.server_url or "").strip().rstrip("/")
    payload = {
        "title": msg["title"],
        "body": (msg.get("body") or "")[:1000],
        "group": "codex-reset",
    }
    url = (msg.get("url") or "").strip()
    if url:
        payload["url"] = url
    data, err = await post_json(client, server, payload)
    if err is not None or data is None:
        return False, err
    code = int(data.get("code", 200) or 0)
    ok = code == 200
    return ok, None if ok else str(data.get("message") or data)[:200]
