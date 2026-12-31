"""钉钉群机器人 Webhook。消息带固定前缀，便于配合机器人的"自定义关键词"安全设置。"""

from app.core.config import DingtalkConfig

PREFIX = "【Codex重置监控】"


def is_configured(cfg: DingtalkConfig) -> bool:
    return bool(cfg.webhook.strip())


async def send(client, cfg: DingtalkConfig, msg):
    from . import post_json

    data, err = await post_json(
        client,
        cfg.webhook,
        {
            "msgtype": "text",
            "text": {"content": f"{PREFIX}{msg['title']}\n{msg['body']}"},
        },
    )
    if err is not None or data is None:
        return False, err
    ok = data.get("errcode") == 0
    return ok, None if ok else str(data)[:200]
