"""常用（命名）查询的编解码与增删。

不依赖 Qt，便于单测；存储格式是 ``名称<TAB>查询`` 的字符串列表，
直接塞进 ``QSettings`` 的 `saved_queries`。
"""

from __future__ import annotations

from typing import Iterable, Sequence

MAX_SAVED_QUERIES = 20
_SEP = "\t"


def decode(items: Iterable[object] | str | None) -> list[tuple[str, str]]:
    """把 QSettings 读出的字符串列表还原成 (名称, 查询)；坏数据直接跳过。"""
    if isinstance(items, str):
        items = [items]
    saved: list[tuple[str, str]] = []
    for item in items or []:
        name, sep, query = str(item).partition(_SEP)
        name = name.strip()
        query = query.strip() if sep else ""
        if not name or not query:
            continue
        saved.append((name, query))
        if len(saved) >= MAX_SAVED_QUERIES:
            break
    return saved


def encode(pairs: Sequence[tuple[str, str]]) -> list[str]:
    return [f"{name}{_SEP}{query}" for name, query in pairs]


def upsert(
    pairs: Sequence[tuple[str, str]], name: str, query: str
) -> list[tuple[str, str]]:
    """同名（忽略大小写）覆盖并提到最前，最多 MAX_SAVED_QUERIES 条。"""
    name = name.strip()
    query = query.strip()
    if not name or not query:
        return list(pairs)
    lowered = name.lower()
    rest = [(item, value) for item, value in pairs if item.lower() != lowered]
    return ([(name, query)] + rest)[:MAX_SAVED_QUERIES]


def remove(pairs: Sequence[tuple[str, str]], name: str) -> list[tuple[str, str]]:
    lowered = name.strip().lower()
    return [(item, value) for item, value in pairs if item.lower() != lowered]
