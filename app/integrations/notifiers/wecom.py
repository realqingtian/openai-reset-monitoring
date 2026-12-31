"""企业微信群机器人 Webhook（text 消息上限约 2048 字节，按字节截断并保底直达链接）。"""

from app.core.config import WecomConfig

# 留出余量的字节上限：正文按 UTF-8 字节截断（中文 3 字节/字，比按字符数截更稳）
MAX_BYTES = 1900


def is_configured(cfg: WecomConfig) -> bool:
    return bool(cfg.webhook.strip())


def _clip_bytes(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    # 忽略尾部可能的半截多字节字符
    return raw[:limit].decode("utf-8", errors="ignore").rstrip()


def _build_content(msg) -> str:
    full = f"{msg['title']}\n{msg['body']}"
    content = _clip_bytes(full, MAX_BYTES)
    url = (msg.get("url") or "").strip()
    # 富文本模板下链接行在尾部最容易被截掉：先预留直达链接后缀字节预算再截正文，保证链接完整保底
    if url and url not in content:
        suffix = f" …\n{url}"
        suffix_bytes = len(suffix.encode("utf-8"))
        if suffix_bytes >= MAX_BYTES:
            return _clip_bytes(url, MAX_BYTES)
        prefix = _clip_bytes(full, MAX_BYTES - suffix_bytes)
        content = f"{prefix}{suffix}" if prefix else url
    return content


async def send(client, cfg: WecomConfig, msg):
    from . import post_json

    content = _build_content(msg)
    data, err = await post_json(
        client,
        cfg.webhook,
        {
            "msgtype": "text",
            "text": {"content": content},
        },
    )
    if err is not None or data is None:
        return False, err
    ok = data.get("errcode") == 0
    return ok, None if ok else str(data)[:200]
