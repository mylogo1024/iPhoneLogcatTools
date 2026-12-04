"""搜索框的查询表达式解析。

支持 logcat 常见的多条件写法，解析结果是一个可复用的匹配器，
每条日志只走一次，不再逐条解释文本：

- 空格分隔的多个条件之间是「与」：``crash Nexus``
- ``|`` 或 ``OR`` 分隔的是「或」：``crash | ANR``、``timeout OR refused``
- 引号包裹完整短语（可含空格）：``"connection refused"``
- ``/正则/`` 或 ``re:正则`` 走正则匹配，默认忽略大小写：``/timeout \\d+ms/``
- 前缀 ``-`` 或 ``!`` 表示排除：``-tag:Test``
- 字段限定：``tag:``、``msg:``（``message``/``content``/``text``）、
  ``app:``（``pkg``/``package``/``proc``）、``pid:``、``level:``（``lvl``）、``time:``
- 级别支持列表与比较：``level:E,F``、``level:>=W``
- ``pid:`` 支持列表与比较：``pid:1234,5678``、``pid:>=10000``
"""

from __future__ import annotations

import re
from typing import Iterable

from .log_entry import LogEntry

# 引号与正则在 token 里用不可见前缀标记，避免值里的 ":"、"-"、空格被误拆
_QUOTED = "\x01"
_REGEX = "\x02"

_FIELD_ALIASES = {
    "tag": "tag",
    "t": "tag",
    "msg": "message",
    "m": "message",
    "message": "message",
    "content": "message",
    "text": "message",
    "app": "app",
    "pkg": "app",
    "package": "app",
    "proc": "app",
    "process": "app",
    "pid": "pid",
    "level": "level",
    "lvl": "level",
    "time": "time",
    "ts": "time",
}

_LEVEL_ORDER = {"-": 0, "V": 1, "D": 2, "I": 3, "W": 4, "E": 5, "A": 6, "F": 6}


def _compare(value: int, op: str, target: int) -> bool:
    if op == ">=":
        return value >= target
    if op == ">":
        return value > target
    if op == "<=":
        return value <= target
    if op == "<":
        return value < target
    return value == target


class _Term:
    """单个匹配条件：字段可为空（任意字段）、纯文本或正则、可选取反。"""

    __slots__ = ("field", "needle", "pattern", "negate", "levels", "op", "number")

    def __init__(
        self,
        field: str | None,
        needle: str = "",
        pattern: re.Pattern[str] | None = None,
        negate: bool = False,
        levels: frozenset[str] | None = None,
        op: str = "",
        number: int = 0,
    ) -> None:
        self.field = field
        self.needle = needle
        self.pattern = pattern
        self.negate = negate
        self.levels = levels
        self.op = op
        self.number = number

    def hit(self, entry: LogEntry, app: str, haystack: str) -> bool:
        field = self.field
        if field is None:
            ok = self._text_hit(haystack)
        elif field == "level":
            ok = self._level_hit(entry.level)
        elif field == "pid":
            ok = self._pid_hit(entry.pid)
        elif field == "tag":
            ok = self._text_hit(entry.tag.lower())
        elif field == "app":
            ok = self._text_hit(app.lower())
        elif field == "time":
            ok = self._text_hit(entry.display_time.lower())
        else:
            ok = self._text_hit(entry.full_message().lower())
        return ok != self.negate

    def _text_hit(self, value: str) -> bool:
        if self.pattern is not None:
            return self.pattern.search(value) is not None
        return self.needle in value

    def _level_hit(self, level: str) -> bool:
        if self.pattern is not None:
            return self.pattern.search(level) is not None
        if self.op:
            target = next(iter(self.levels or ()), "I")
            return _compare(_LEVEL_ORDER.get(level, 0), self.op, _LEVEL_ORDER.get(target, 0))
        return self.levels is not None and level in self.levels

    def _pid_hit(self, pid: int) -> bool:
        if self.pattern is not None:
            return self.pattern.search(str(pid)) is not None
        if self.op:
            return _compare(pid, self.op, self.number)
        return pid == self.number


class LogQuery:
    """查询表达式的匹配器；空表达式匹配全部日志。"""

    __slots__ = ("text", "error", "_groups", "_uses_text", "_uses_time")

    def __init__(self, text: str = "") -> None:
        self.text = text
        self.error = ""
        # 顶层是「或」，每个分组内部是「与」
        self._groups: list[list[_Term]] = []
        self._uses_text = False
        self._uses_time = False
        if text.strip():
            self._parse(text)

    @classmethod
    def from_literals(cls, values: Iterable[str]) -> "LogQuery":
        """旧接口：多个关键字之间是「或」，不解析语法。"""
        query = cls()
        groups = []
        for value in values:
            text = value.strip()
            if not text:
                continue
            groups.append([_Term(None, needle=text.lower())])
        if groups:
            query._groups = groups
            query._uses_text = True
        return query

    @property
    def is_empty(self) -> bool:
        return not self._groups

    @property
    def uses_package(self) -> bool:
        """查询是否依赖包名/进程名；不依赖时 PID 映射刷新无需重新筛选。"""
        if self._uses_text:
            return True
        return any(term.field == "app" for group in self._groups for term in group)

    @property
    def uses_time(self) -> bool:
        """查询是否依赖显示时间；切换时间格式后需要重新筛选。"""
        return self._uses_time

    def match(self, entry: LogEntry, app: str) -> bool:
        groups = self._groups
        if not groups:
            return True
        haystack = ""
        if self._uses_text:
            haystack = f"{entry.tag} {app} {entry.full_message()}".lower()
        for group in groups:
            for term in group:
                if not term.hit(entry, app, haystack):
                    break
            else:
                return True
        return False

    def _parse(self, text: str) -> None:
        tokens = _tokenize(text)
        group: list[_Term] = []
        for token in tokens:
            if token in ("|", "or", "OR"):
                # 独立的 | 始终是运算符；前导或重复的 | 不能变成字面搜索词
                if group:
                    self._groups.append(group)
                    group = []
                continue
            if token in ("and", "AND"):
                continue
            negate = False
            if len(token) > 1 and token[0] in "-!":
                negate = True
                token = token[1:]
            if not token:
                continue
            if token[:3].lower() == "re:":
                field = None
                term, error = _regex_term(None, token[3:], negate)
            else:
                field, raw = _split_field(token)
                term, error = _build_term(field, raw, negate)
            if error:
                self.error = error
                continue
            if term is None:
                continue
            if field is None:
                self._uses_text = True
            elif field == "time":
                self._uses_time = True
            group.append(term)
        if group:
            self._groups.append(group)


def _value_start(buf: list[str]) -> bool:
    """判断引号/正则是否出现在「值」的起点（token 开头、取反符之后或字段名之后）。"""
    if not buf:
        return True
    text = "".join(buf)
    if text in ("-", "!"):
        return True
    if not text.endswith(":"):
        return False
    name = text[:-1]
    if name[:1] in "-!":
        name = name[1:]
    return name.lower() in _FIELD_ALIASES


def _tokenize(text: str) -> list[str]:
    """按空格切分，但保留引号/正则内部的空格，并给它们打上类型标记。"""
    tokens: list[str] = []
    buf: list[str] = []
    i = 0
    size = len(text)
    while i < size:
        ch = text[i]
        if ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
            i += 1
        elif ch == "|":
            if buf:
                tokens.append("".join(buf))
                buf = []
            tokens.append("|")
            i += 1
        elif ch in "\"'" and _value_start(buf):
            # 只有出现在值起点时才当作引号，避免 don't、http:// 这类正文被误拆
            quote = ch
            i += 1
            start = i
            while i < size and text[i] != quote:
                i += 2 if text[i] == "\\" and i + 1 < size else 1
            buf.append(_QUOTED)
            buf.append(text[start:i].replace("\\" + quote, quote))
            i += 1
        elif ch == "/" and _value_start(buf):
            # 正则字面量：允许中间有空格，用 \/ 转义斜杠
            i += 1
            start = i
            while i < size and text[i] != "/":
                i += 2 if text[i] == "\\" and i + 1 < size else 1
            buf.append(_REGEX)
            buf.append(text[start:i])
            i += 1
        else:
            buf.append(ch)
            i += 1
    if buf:
        tokens.append("".join(buf))
    return tokens


def _split_field(token: str) -> tuple[str | None, str]:
    colon = token.find(":")
    if colon <= 0:
        return None, token
    field = _FIELD_ALIASES.get(token[:colon].lower())
    if field is None:
        return None, token
    return field, token[colon + 1 :]


def _build_term(field: str | None, raw: str, negate: bool) -> tuple[_Term | None, str]:
    """把字段值编译成条件；返回 (条件, 错误信息)。"""
    if _REGEX in raw:
        return _regex_term(field, raw.split(_REGEX, 1)[1], negate)
    if _QUOTED in raw:
        return _plain_term(field, raw.replace(_QUOTED, ""), negate)
    if len(raw) >= 2 and raw.startswith("/") and raw.endswith("/"):
        return _regex_term(field, raw[1:-1], negate)
    if not raw:
        return None, ""
    if field == "level":
        return _level_term(raw, negate)
    if field == "pid":
        return _pid_term(raw, negate)
    return _plain_term(field, raw, negate)


def _plain_term(field: str | None, value: str, negate: bool) -> tuple[_Term | None, str]:
    text = value.strip()
    if not text:
        return None, ""
    if field == "level":
        return _level_term(text, negate)
    if field == "pid":
        return _pid_term(text, negate)
    return _Term(field, needle=text.lower(), negate=negate), ""


def _regex_term(field: str | None, source: str, negate: bool) -> tuple[_Term | None, str]:
    pattern_text = source.strip()
    if not pattern_text:
        return None, ""
    try:
        pattern = re.compile(pattern_text, re.IGNORECASE)
    except re.error as exc:
        return None, f"正则无效：{pattern_text}（{exc.msg}）"
    return _Term(field, pattern=pattern, negate=negate), ""


def _level_term(raw: str, negate: bool) -> tuple[_Term | None, str]:
    value = raw.strip().upper()
    if not value:
        return None, ""
    for op in (">=", ">", "<=", "<", "="):
        if not value.startswith(op):
            continue
        level = value[len(op) :].strip()
        if level not in _LEVEL_ORDER:
            return None, f"级别无法识别：{raw}"
        if op == "=":
            return _Term("level", levels=frozenset({level}), negate=negate), ""
        return _Term("level", levels=frozenset({level}), op=op, negate=negate), ""
    levels = frozenset(part.strip() for part in value.replace("|", ",").split(",") if part.strip())
    unknown = sorted(part for part in levels if part not in _LEVEL_ORDER)
    if unknown:
        return None, f"级别无法识别：{', '.join(unknown)}"
    return _Term("level", levels=levels, negate=negate), ""


class _PidListTerm(_Term):
    """多个 pid 之间是「或」关系，单独用集合判断。"""

    __slots__ = ("_pids",)

    def __init__(self, pids: set[int], negate: bool) -> None:
        super().__init__("pid", negate=negate)
        self._pids = pids

    def _pid_hit(self, pid: int) -> bool:
        return pid in self._pids


def _pid_term(raw: str, negate: bool) -> tuple[_Term | None, str]:
    value = raw.strip()
    if not value:
        return None, ""
    for op in (">=", ">", "<=", "<", "="):
        if not value.startswith(op):
            continue
        text = value[len(op) :].strip()
        if not text.isdigit():
            return None, f"进程号无法识别：{raw}"
        if op == "=":
            return _Term("pid", number=int(text), negate=negate), ""
        return _Term("pid", op=op, number=int(text), negate=negate), ""
    numbers = [part.strip() for part in value.replace("|", ",").split(",") if part.strip()]
    if not all(part.isdigit() for part in numbers):
        return None, f"进程号无法识别：{raw}"
    if len(numbers) == 1:
        return _Term("pid", number=int(numbers[0]), negate=negate), ""
    return _PidListTerm({int(part) for part in numbers}, negate), ""
