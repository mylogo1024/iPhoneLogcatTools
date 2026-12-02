from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re

THREADTIME_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2}|\d{2}-\d{2})\s+"
    r"(?P<time>\d{2}:\d{2}:\d{2}\.\d+)\s+"
    r"(?P<pid>\d+)\s+(?P<tid>\d+)\s+"
    r"(?P<level>[VDIWEAF-])\s+"
    r"(?P<tag>.*?)\s*:\s?(?P<message>.*)$"
)

# iDevice syslog: "Nov 27 17:38:03.453733 Process(Subsystem)[PID] <Error>: message"
IOS_SYSLOG_RE = re.compile(
    r"^(?P<date>[A-Z][a-z]{2}\s+\d{1,2})\s+"
    r"(?P<time>\d{2}:\d{2}:\d{2}\.\d+)\s+"
    r"(?P<process>[^\s()\[\]]+)"
    r"(?:\((?P<subsystem>[^)]*)\))?"
    r"(?:\[(?P<pid>\d+)\])?\s+"
    r"<(?P<level>[A-Za-z]+)>:\s?(?P<message>.*)$"
)

# Apple Unified Logging format: "2026-11-27 17:38:03.453733+0800 App[123:456] <Notice>: msg"
IOS_UNIFIED_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})\s+"
    r"(?P<time>\d{2}:\d{2}:\d{2}\.\d+)"
    r"(?P<tz>[+-]\d{4})?\s+"
    r"(?P<process>\S+?)\[(?P<pid>\d+)(?::(?P<tid>\d+))?\]\s+"
    r"<(?P<level>[A-Za-z]+)>:\s?(?P<message>.*)$"
)

IOS_LEVEL_MAP = {
    "DEBUG": "D",
    "INFO": "I",
    "NOTICE": "I",
    "DEFAULT": "I",
    "ERROR": "E",
    "FAULT": "F",
    "CRITICAL": "F",
    "WARNING": "W",
    "WARN": "W",
}

# Android Studio 浅色主题 Logcat 的默认配色
# （Preferences → Editor → Color Scheme → Android Logcat）
LEVEL_COLORS = {
    "V": "#4A4A4A",
    "D": "#00286E",
    "I": "#335A18",
    "W": "#5D5D1D",
    "E": "#850005",
    "F": "#670006",
    "A": "#670006",
    "-": "#6B7280",
}

ALL_LEVELS = ("V", "D", "I", "W", "E", "F", "-")


@dataclass(slots=True)
class LogEntry:
    seq: int
    timestamp: str
    pid: int
    tid: int
    level: str
    tag: str
    message: str
    package: str = ""
    visible: bool = False
    # 续行的原始内容（已保留缩进），为空表示单行日志
    extra_lines: list[str] | None = None
    # 预先归一好的显示时间，避免每帧绘制时重复格式化
    display_time: str = ""
    # 估算写入 .log 的字节数（由 LogModel 维护；续行计入所属首行）
    disk_size: int = 0

    def __post_init__(self) -> None:
        if not self.display_time:
            self.display_time = short_timestamp(self.timestamp)

    @property
    def is_multiline(self) -> bool:
        return bool(self.extra_lines)

    def full_message(self) -> str:
        if not self.extra_lines:
            return self.message
        return "\n".join([self.message, *self.extra_lines])

    def searchable_text(self) -> str:
        return (
            f"{self.timestamp} {self.pid} {self.tid} {self.level} "
            f"{self.tag} {self.package} {self.full_message()}"
        )

    def format_line(self) -> str:
        package = f" [{self.package}]" if self.package else ""
        head = (
            f"{self.timestamp}  {self.pid:>6} {self.tid:>6} {self.level} "
            f"{self.tag}: {self.message}{package}"
        )
        if not self.extra_lines:
            return head
        return "\n".join([head, *self.extra_lines])


def parse_logcat_line(raw: str, seq: int) -> LogEntry:
    line = raw.rstrip("\r\n")
    match = THREADTIME_RE.match(line)
    if match:
        return LogEntry(
            seq=seq,
            timestamp=f"{match.group('date')} {match.group('time')}",
            pid=int(match.group("pid")),
            tid=int(match.group("tid")),
            level=normalize_level(match.group("level")),
            tag=match.group("tag").strip(),
            message=match.group("message"),
        )
    return LogEntry(
        seq=seq,
        timestamp="",
        pid=0,
        tid=0,
        level="-",
        tag="logcat",
        message=line,
    )


# logcat 会给同一条日志的每个物理行补上完整头，续行具有以下特征
LOG_CONTINUATION_RE = re.compile(r"^\s+at\s|^\s*\.\.\.\s+\d+\s+more\s*$")
# AndroidRuntime 崩溃报告中属于同一条记录的结构化行
CRASH_HEAD_RE = re.compile(
    r"^(Caused by:|Suppressed:|FATAL EXCEPTION:"
    r"|Process:|[A-Za-z_$][\w$]*(\.[\w$]+)+(Exception|Error)\b)"
)
# 崩库首行由异常全限定名开始，如 "com.heytap...KeystoreNotFoundKeyInfoError: xxx"
CRASH_EXCEPTION_RE = re.compile(r"^[A-Za-z_$][\w$]*(\.[\w$]+)+:\s")
# 崩溃块里的进程信息："Process: com.demo.app, PID: 1234"
CRASH_PROCESS_RE = re.compile(
    r"^Process:\s*(?P<package>[A-Za-z0-9_.:]+)\s*,\s*PID:\s*(?P<pid>\d+)"
)


def parse_crash_process(message: str) -> tuple[str, int] | None:
    """从 AndroidRuntime 崩溃块中取 ``Process`` 行里的包名和 PID。

    应用闪退后进程会立刻消失，等下一轮 ``ps`` 已经查不到它，
    仅靠 PID 映射会把整段崩溃日志判成别的应用。崩溃块自带的这一行可以兜底。
    """
    match = CRASH_PROCESS_RE.match((message or "").strip())
    if not match:
        return None
    return match.group("package"), int(match.group("pid"))


def is_continuation(entry: LogEntry) -> bool:
    """判断是否为上一条日志的续行（堆栈等）；调用方还需校验进程、线程与标签一致。"""
    message = entry.message
    if LOG_CONTINUATION_RE.match(message):
        return True
    if entry.tag != "AndroidRuntime":
        return False
    return bool(CRASH_HEAD_RE.match(message) or CRASH_EXCEPTION_RE.match(message))


def is_crash_start(entry: LogEntry) -> bool:
    """AndroidRuntime 崩溃记录的第一行，作为新合并单元的起点。"""
    return entry.tag == "AndroidRuntime" and entry.message.startswith("FATAL EXCEPTION")


_MONTH_NUMBERS = {
    "Jan": "01",
    "Feb": "02",
    "Mar": "03",
    "Apr": "04",
    "May": "05",
    "Jun": "06",
    "Jul": "07",
    "Aug": "08",
    "Sep": "09",
    "Oct": "10",
    "Nov": "11",
    "Dec": "12",
}


DEFAULT_TIME_FORMAT = "MM-DD HH:mm:ss.SSSS"

# 菜单里的常用时间格式，顺序即展示顺序
TIME_FORMAT_PRESETS = (
    (DEFAULT_TIME_FORMAT, "月-日 时:分:秒.毫秒"),
    ("HH:mm:ss.SSSS", "时:分:秒.毫秒"),
    ("MM-DD HH:mm:ss", "月-日 时:分:秒"),
    ("HH:mm:ss", "时:分:秒"),
)

# 自定义格式可用的标记：年 月 日 时 分 秒 毫秒（4 位）
_TIME_TOKEN_RE = re.compile(r"YYYY|MM|DD|HH|mm|ss|SSSS")


def short_timestamp(stamp: str, pattern: str = DEFAULT_TIME_FORMAT) -> str:
    """把各平台时间戳归一成统一格式，便于等宽列对齐。

    - Android logcat：``11-27 16:58:51.485`` → ``11-27 16:58:51.4850``
    - iOS syslog：``Nov 27 17:38:03.453733`` → ``11-27 17:38:03.4537``
    - iOS unified：``2026-11-30 17:38:03.453733`` → ``11-30 17:38:03.4537``
    """
    return format_timestamp(stamp, pattern)


def has_time_tokens(pattern: str) -> bool:
    return bool(_TIME_TOKEN_RE.search(pattern or ""))


def format_timestamp(stamp: str, pattern: str = DEFAULT_TIME_FORMAT) -> str:
    """按 ``YYYY MM DD HH mm ss SSSS`` 标记格式化时间戳。"""
    year, month, day, hour, minute, second, millis = _timestamp_parts(stamp)
    if not any((year, month, day, hour, minute, second)):
        return ""
    values = {
        # Android logcat 不带年份，实时采集时按当前年份补全，避免自定义格式出现 "-12-02"
        "YYYY": year or str(datetime.now().year),
        "MM": month,
        "DD": day,
        "HH": hour,
        "mm": minute,
        "ss": second,
        "SSSS": millis,
    }
    return _TIME_TOKEN_RE.sub(lambda match: values[match.group(0)], pattern)


def _timestamp_parts(stamp: str) -> tuple[str, str, str, str, str, str, str]:
    """拆出年、月、日、时、分、秒、毫秒（毫秒统一补/截成 4 位）。"""
    text = (stamp or "").strip()
    if not text:
        return ("", "", "", "", "", "", "")

    parts = text.split()
    date = ""
    clock = ""
    if len(parts) == 3 and parts[0][:3] in _MONTH_NUMBERS:
        date = f"{_MONTH_NUMBERS[parts[0][:3]]}-{int(parts[1]):02d}"
        clock = parts[2]
    elif len(parts) >= 2:
        date = parts[0]
        clock = parts[1]
    else:
        clock = text

    year = month = day = ""
    if len(date) >= 10 and date[4] == "-":
        year, month, day = date[:4], date[5:7], date[8:10]
    elif len(date) == 5 and date[2] == "-":
        month, day = date[:2], date[3:]

    base, _, fraction = clock.partition(".")
    hour = minute = second = ""
    hms = base.split(":")
    if len(hms) == 3:
        hour, minute, second = hms
    else:
        hour = base
    return (year, month, day, hour, minute, second, (fraction + "0000")[:4])


def parse_ios_line(raw: str, seq: int) -> LogEntry:
    line = raw.rstrip("\r\n")

    if line.startswith("[connected:") or line.startswith("[disconnected:"):
        return LogEntry(
            seq=seq,
            timestamp="",
            pid=0,
            tid=0,
            level="I",
            tag="idevice",
            message=line.strip("[]"),
        )

    match = IOS_SYSLOG_RE.match(line) or IOS_UNIFIED_RE.match(line)
    if match:
        level_name = (match.group("level") or "").strip().upper()
        tag = match.group("process") or "ios"
        subsystem = match.groupdict().get("subsystem")
        if subsystem:
            tag = f"{tag}({subsystem})"
        pid = int(match.group("pid") or 0)
        tid = int(match.group("tid") or 0) if "tid" in match.groupdict() else 0
        date = match.group("date")
        time_text = match.group("time")
        return LogEntry(
            seq=seq,
            timestamp=f"{date} {time_text}",
            pid=pid,
            tid=tid,
            level=IOS_LEVEL_MAP.get(level_name, "I"),
            tag=tag,
            message=match.group("message"),
            package=tag.split("(", 1)[0],
        )

    return LogEntry(
        seq=seq,
        timestamp="",
        pid=0,
        tid=0,
        level="-",
        tag="syslog",
        message=line,
    )


def normalize_level(level: str) -> str:
    value = (level or "").strip().upper()
    return "F" if value == "A" else value
