"""文本归一化、引文剥离、相似度判定与内容指纹。"""

from __future__ import annotations

import hashlib
import re

# 帖子末尾附带的引用作者标记（用于把新帖正文与历史引文切开，避免旧公告误触发完成/预告判定）
QUOTE_AUTHOR_RE = re.compile(r"(?:Tibo|Thibault Sottiaux):")


def strip_quoted_author(text: str | None) -> str:
    """剥离引用作者标记后的历史引文，只保留当前帖正文。"""
    return QUOTE_AUTHOR_RE.split(text or "", maxsplit=1)[0]


def normalize_text(text):
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


def texts_similar(a, b, threshold=0.8):
    """判断两段归一化文本是否高度相似（同一公告被发布/转发多条的场景）。

    用重叠系数 M/min(len_a, len_b)：对"一条是另一条的子集/转发修正版"更稳健。
    autojunk 必须关闭，否则长文本里的高频字符会被当作垃圾导致相似度失真。
    """
    from difflib import SequenceMatcher

    if not a or not b:
        return False
    sm = SequenceMatcher(None, a, b, autojunk=False)
    matched = sum(block.size for block in sm.get_matching_blocks())
    overlap = matched / min(len(a), len(b))
    return overlap >= threshold


def content_hash(text):
    """推文内容指纹：归一化空白与大小写后取哈希，用于"同内容不同推文"的去重。"""
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def looks_like_lang(text: str, lang: str) -> bool:
    """粗判文本是否已属目标语言（与前端同一套启发式）：zh 看是否含 CJK，en 看是否纯拉丁字符。

    只用于「是否免翻」的省钱判断，误判代价是少一次/多一次翻译，不影响正确性。
    """
    text = (text or "").strip()
    if not text:
        return True
    if lang == "zh":
        return any("\u4e00" <= ch <= "\u9fff" for ch in text)
    return all(ord(ch) <= 0xFF for ch in text)
