from __future__ import annotations

from collections import deque
from typing import Iterable, Sequence

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor

from .log_entry import (
    ALL_LEVELS,
    DEFAULT_TIME_FORMAT,
    LEVEL_COLORS,
    LogEntry,
    format_timestamp,
    is_continuation,
    is_crash_start,
    parse_crash_process,
)
from .query import LogQuery

HEADERS = ("时间", "级别", "进程", "标签", "内容")
COL_TIME, COL_LEVEL, COL_PROCESS, COL_TAG, COL_MESSAGE = range(len(HEADERS))

# 进程列的两种显示方式
PROCESS_FORMAT_PACKAGE_PID = "package_pid"
PROCESS_FORMAT_PACKAGE = "package"
PROCESS_FORMAT_OPTIONS = (
    (PROCESS_FORMAT_PACKAGE_PID, "包名（进程ID）"),
    (PROCESS_FORMAT_PACKAGE, "包名"),
)

_MUTED_BRUSH = QColor("#6B7280")
_PROCESS_BRUSH = QColor("#4B5563")
_LEVEL_BRUSHES = {level: QColor(color) for level, color in LEVEL_COLORS.items()}
_ALIGN_LEFT = int(Qt.AlignLeft | Qt.AlignVCenter)

# Qt 传入的 role 是普通整数；与 Qt 枚举比较每次约 1.3µs，一帧上千次调用会明显拖慢绘制，
# 这里统一换成整数常量（PySide6 的枚举比较走的是慢路径）。
_ROLE_DISPLAY = int(Qt.DisplayRole)
_ROLE_FOREGROUND = int(Qt.ForegroundRole)
_ROLE_TOOLTIP = int(Qt.ToolTipRole)
_ROLE_ALIGNMENT = int(Qt.TextAlignmentRole)


class LogModel(QAbstractTableModel):
    def __init__(self, parent=None, capacity: int = 200_000) -> None:
        super().__init__(parent)
        self._capacity = max(1, int(capacity))
        self._all: deque[LogEntry] = deque()
        # 合并后的首行（续行也留在 _all 里受容量限制，但只有首行参与过滤/显示）
        self._heads: deque[LogEntry] = deque()
        self._merges_current = True
        self._visible: list[LogEntry] = []
        self._offset = 0
        self._levels: set[str] = set(ALL_LEVELS)
        self._query = LogQuery()
        self._apps: list[str] = []
        self._app_set: set[str] = set()
        self._pid_map: dict[int, str] = {}
        # 历史 PID 映射：进程退出后仍保留，崩溃日志和崩溃前的日志才不会失去归属
        self._pid_history: dict[int, str] = {}
        self._merge_multiline = True
        self._time_format = DEFAULT_TIME_FORMAT
        self._process_format = PROCESS_FORMAT_PACKAGE_PID
        # 估算保存为 .log 的字节数，增量维护，避免每次刷新时遍历全表
        self._est_bytes = 0
        # 合并模式下最后一条记录引用，用于接纳后续续行
        self._tail: LogEntry | None = None

    def rowCount(self, parent=QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return max(0, len(self._visible) - self._offset)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(HEADERS)

    def data(self, index: QModelIndex, role: int = 0):
        # 一次重绘会为每个单元格查询 7 个角色，先挡掉用不到的角色再碰索引对象
        if role != _ROLE_DISPLAY and role != _ROLE_FOREGROUND and role != _ROLE_TOOLTIP and role != _ROLE_ALIGNMENT:
            return None
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._visible) - self._offset:
            return None
        entry = self._visible[self._offset + row]
        column = index.column()

        if role == _ROLE_DISPLAY:
            if column == COL_TIME:
                return entry.display_time
            if column == COL_LEVEL:
                return entry.level
            if column == COL_PROCESS:
                return self._process_for(entry)
            if column == COL_TAG:
                return entry.tag
            return entry.full_message() if self._merge_multiline else entry.message
        if role == _ROLE_FOREGROUND:
            # 整行按级别着色（Android Studio 风格）；时间、进程保留灰阶做结构区分
            if column == COL_TIME:
                return _MUTED_BRUSH
            if column == COL_PROCESS:
                return _PROCESS_BRUSH
            return _LEVEL_BRUSHES.get(entry.level, _LEVEL_BRUSHES["-"])
        if role == _ROLE_TOOLTIP:
            return entry.format_line()
        if role == _ROLE_ALIGNMENT:
            if column in (COL_TIME, COL_PROCESS, COL_LEVEL):
                return _ALIGN_LEFT
            return None
        return None

    def headerData(self, section: int, orientation: int, role: int = Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal and 0 <= section < len(HEADERS):
            return HEADERS[section]
        if orientation == Qt.Vertical:
            return section + 1
        return None

    def capacity(self) -> int:
        return self._capacity

    def pid_map(self) -> dict[int, str]:
        return dict(self._pid_map)

    def knows_pid(self, pid: int) -> bool:
        """该 PID 是否已经通过 ps 或崩溃块识别过（含已退出的进程）。"""
        return pid in self._pid_history

    def total_count(self) -> int:
        return len(self._all)

    def estimated_bytes(self) -> int:
        """当前日志保存为 .log 的大致字节数（UTF-8，含换行）。"""
        return max(0, self._est_bytes)

    def visible_count(self) -> int:
        return self.rowCount()

    def entry_at(self, row: int) -> LogEntry | None:
        if 0 <= row < self.rowCount():
            return self._visible[self._offset + row]
        return None

    def all_entries(self) -> list[LogEntry]:
        return list(self._all)

    def visible_entries(self) -> list[LogEntry]:
        return list(self._visible[self._offset:])

    def append_entries(self, entries: Sequence[LogEntry]) -> None:
        if not entries:
            return

        added: list[LogEntry] = []
        learned = False
        for entry in entries:
            learned = self._learn_crash_process(entry) or learned
            if not entry.package:
                entry.package = self._pid_history.get(entry.pid, "")
            # 选了应用后只留下该应用的日志，容量上限自然只按这个应用计算
            if self._app_set and entry.package and not self._app_matches(entry):
                continue

            entry.extra_lines = None
            entry.display_time = format_timestamp(entry.timestamp, self._time_format)
            merged = self._merge_multiline and self._absorb(entry)

            self._all.append(entry)
            if merged:
                # 首行的 extra_lines 里会多出一段续行文本；而保存「全部日志」时这条续行本身也会写到文件里
                extra = len(entry.message.encode("utf-8")) + 1
                entry.disk_size = len(entry.format_line().encode("utf-8")) + 1
                tail = self._tail
                if tail is not None:
                    tail.disk_size += extra
                self._est_bytes += extra + entry.disk_size
                # 关键字可能只出现在续行里，合并后重新判定首行是否可见
                entry.visible = False
                if tail is not None and not tail.visible and self._matches(tail):
                    tail.visible = True
                    added.append(tail)
                continue

            entry.disk_size = len(entry.format_line().encode("utf-8")) + 1
            self._est_bytes += entry.disk_size
            self._heads.append(entry)
            self._tail = entry
            matched = self._matches(entry)
            entry.visible = matched
            if matched:
                added.append(entry)

        # 续行也占容量：整批写入后统一淘汰最旧的物理行，避免长堆栈把上限撑破
        evicted: list[LogEntry] = []
        while len(self._all) > self._capacity:
            old = self._all.popleft()
            evicted.append(old)
            self._est_bytes -= old.disk_size
            if self._heads and self._heads[0] is old:
                self._heads.popleft()
            if old is self._tail:
                self._tail = None

        if evicted:
            gone = {id(entry) for entry in evicted}
            added = [entry for entry in added if id(entry) not in gone]
            # 只有仍在视图里的那部分才需要通知 Qt；_offset 之前的行早已移除
            removed = 0
            while (
                self._offset + removed < len(self._visible)
                and id(self._visible[self._offset + removed]) in gone
            ):
                self._visible[self._offset + removed].visible = False
                removed += 1
            if removed:
                self.beginRemoveRows(QModelIndex(), 0, removed - 1)
                self._offset += removed
                self.endRemoveRows()

        if added:
            start = self.rowCount()
            self.beginInsertRows(QModelIndex(), start, start + len(added) - 1)
            self._visible.extend(added)
            self.endInsertRows()

        if learned:
            # 崩溃块补全了包名，之前判为不可见的记录可能重新命中应用筛选
            self.rebuild_filter()
        else:
            self._compact_if_needed()

    def _learn_crash_process(self, entry: LogEntry) -> bool:
        """从 AndroidRuntime 崩溃块学习 PID -> 包名；返回是否需要重建筛选。"""
        if entry.tag != "AndroidRuntime":
            return False
        found = parse_crash_process(entry.message)
        if found is None:
            return False
        package, pid = found
        changed = False
        if self._pid_history.get(pid) != package:
            self._pid_history[pid] = package
            # 崩溃前同一 PID 的日志可能还没拿到包名，一并补上
            for entry in self._all:
                if entry.pid == pid and not entry.package:
                    entry.package = package
                    self._merges_current = False
            changed = True
        # 崩溃首行（FATAL EXCEPTION）先到，先补上包名，整段崩溃日志才会被当成同一应用
        tail = self._tail
        if tail is not None and tail.pid == pid and not tail.package:
            tail.package = package
            # 包名会出现在保存行里，强制重建以刷新字节数统计
            self._merges_current = False
            changed = True
        return changed

    def _absorb(self, entry: LogEntry, notify: bool = True) -> bool:
        """把续行并入上一条记录；返回 True 表示已合并。"""
        tail = self._tail
        if tail is None or is_crash_start(entry):
            return False
        if not is_continuation(entry):
            return False
        if (entry.pid, entry.tid, entry.tag) != (tail.pid, tail.tid, tail.tag):
            return False

        if tail.extra_lines is None:
            tail.extra_lines = []
        tail.extra_lines.append(entry.message)
        if not entry.package:
            entry.package = tail.package
        # 尾部记录通常是可见列表的最后一行，直接刷新避免线性查找
        if notify and self._visible and self._visible[-1] is tail:
            idx = self.index(self.rowCount() - 1, len(HEADERS) - 1)
            self.dataChanged.emit(idx, idx)
        return True

    def set_merge_multiline(self, enabled: bool) -> None:
        if enabled == self._merge_multiline:
            return
        self._merge_multiline = enabled
        self._merges_current = False
        self.rebuild_filter()

    def merge_multiline(self) -> bool:
        return self._merge_multiline

    def set_time_format(self, pattern: str) -> None:
        """切换时间显示格式；只影响显示，不改动条目里的原始时间戳。"""
        pattern = (pattern or "").strip() or DEFAULT_TIME_FORMAT
        if pattern == self._time_format:
            return
        self._time_format = pattern
        for entry in self._all:
            entry.display_time = format_timestamp(entry.timestamp, pattern)
        if self._query.uses_time:
            # time: 按显示时间匹配，格式变了必须重新判定可见性
            self.rebuild_filter()
            return
        if self.rowCount():
            self.dataChanged.emit(
                self.index(0, COL_TIME), self.index(self.rowCount() - 1, COL_TIME), []
            )

    def time_format(self) -> str:
        return self._time_format

    def set_process_format(self, fmt: str) -> None:
        if fmt not in (PROCESS_FORMAT_PACKAGE, PROCESS_FORMAT_PACKAGE_PID):
            fmt = PROCESS_FORMAT_PACKAGE_PID
        if fmt == self._process_format:
            return
        self._process_format = fmt
        if self.rowCount():
            self.dataChanged.emit(
                self.index(0, COL_PROCESS), self.index(self.rowCount() - 1, COL_PROCESS), []
            )

    def process_format(self) -> str:
        return self._process_format

    def clear(self) -> None:
        self.beginResetModel()
        self._all.clear()
        self._heads.clear()
        self._merges_current = True
        self._visible.clear()
        self._offset = 0
        self._tail = None
        self._est_bytes = 0
        self.endResetModel()

    def set_capacity(self, capacity: int) -> None:
        self._capacity = max(1, int(capacity))
        while len(self._all) > self._capacity:
            old = self._all.popleft()
            self._est_bytes -= old.disk_size
            if self._heads and self._heads[0] is old:
                self._heads.popleft()
            if old is self._tail:
                self._tail = None
        # 直接裁剪 _all 后合并头可能失效，交给 rebuild_filter 重建
        self._merges_current = False
        self.rebuild_filter()

    def set_levels(self, levels: Iterable[str]) -> None:
        self._levels = {value.upper() for value in levels}
        self.rebuild_filter()

    def set_packages(self, packages: Iterable[str]) -> None:
        self.set_keywords(packages)

    def set_keywords(self, keywords: Iterable[str]) -> None:
        """旧接口：多个关键字之间是「或」，按字面匹配标签、进程/包名或内容。"""
        self._query = LogQuery.from_literals(keywords)
        self.rebuild_filter()

    def set_query(self, text: str) -> str:
        """设置查询表达式，返回解析错误（空串表示正常）。"""
        self._query = LogQuery(text)
        self.rebuild_filter()
        return self._query.error

    def set_apps(self, apps: Iterable[str]) -> None:
        """按应用精确过滤；选中 com.demo 时其 com.demo:push 子进程同样保留。"""
        normalized = [value.strip() for value in apps if value.strip()]
        if normalized == self._apps:
            return
        self._apps = normalized
        self._app_set = set(normalized)
        if self._app_set:
            # 切到某个应用后不再保留其他应用的日志，20 万条上限全部留给当前应用
            self._prune_for_apps()
        self.rebuild_filter()

    def apps(self) -> list[str]:
        return list(self._apps)

    def _app_matches(self, entry: LogEntry) -> bool:
        if not self._app_set:
            return True
        package = self._package_for(entry)
        return package in self._app_set or package.split(":", 1)[0] in self._app_set

    def _prune_for_apps(self) -> None:
        """补全包名并丢弃与当前应用筛选无关的日志。"""
        if not self._app_set:
            return
        kept: deque[LogEntry] = deque()
        changed = False
        for entry in self._all:
            if not entry.package:
                package = self._pid_history.get(entry.pid, "")
                if package:
                    entry.package = package
                    changed = True
            if entry.package and not self._app_matches(entry):
                changed = True
                continue
            kept.append(entry)
        if changed:
            self._all = kept
            self._merges_current = False

    def set_pid_map(self, pid_map: dict[int, str]) -> None:
        self._pid_map = dict(pid_map)
        # 只增不减：应用崩溃后 PID 会从 ps 里消失，历史映射能保住它的日志
        self._pid_history.update(self._pid_map)
        if self._app_set:
            self._prune_for_apps()
            self.rebuild_filter()
            return
        if not self._merges_current or self._query.uses_package:
            # 查询命中包名，或合并结构变化时需要重新筛选
            self.rebuild_filter()
            return
        # 未按应用筛选、查询也不看包名时，包名只改变进程列显示；
        # 整表 reset 会丢掉滚动位置和选中状态，这里只刷新该列
        self._sync_packages_from_history()
        self._refresh_process_column()

    def _sync_packages_from_history(self) -> None:
        """把新学到的包名补回旧日志：搜索和导出都读 entry.package。"""
        if not self._pid_history:
            return
        for entry in self._all:
            if entry.package:
                continue
            name = self._pid_history.get(entry.pid)
            if not name:
                continue
            entry.package = name
            # 保存行里多了 " [包名]"，估算字节数要同步
            delta = len(f" [{name}]".encode("utf-8"))
            entry.disk_size += delta
            self._est_bytes += delta

    def _refresh_process_column(self) -> None:
        if self.rowCount():
            self.dataChanged.emit(
                self.index(0, COL_PROCESS),
                self.index(self.rowCount() - 1, COL_PROCESS),
                [],
            )

    def reset_pid_maps(self) -> None:
        """换设备/换平台时清空 PID 归属，避免新设备复用旧 PID 时张冠李戴。"""
        previous = self._pid_history
        for entry in self._all:
            # 日志自身携带的进程名（iOS）不受影响；只清由 PID 映射/崩溃块补上的归属
            if entry.package and previous.get(entry.pid) == entry.package:
                entry.package = ""
        self._pid_map = {}
        self._pid_history = {}
        # 包名变了，format_line 的字节数和合并结构都要重算
        self._merges_current = False
        if self._app_set or self._query.uses_package:
            self.rebuild_filter()
        else:
            self._rebuild_merges()
            self._refresh_process_column()

    def rebuild_filter(self) -> None:
        # 合并结构没变时直接复用首行列表；只有合并开关刚变化才需要重新合并
        if self._merges_current:
            heads: list[LogEntry] = list(self._heads)
        else:
            heads = self._rebuild_merges()

        visible: list[LogEntry] = []
        if self._query.is_empty and not self._app_set:
            # 只按级别过滤是最常见的情况，省去逐条函数调用
            levels = self._levels
            for entry in heads:
                matched = entry.level in levels
                entry.visible = matched
                if matched:
                    visible.append(entry)
        else:
            for entry in heads:
                matched = self._matches(entry)
                entry.visible = matched
                if matched:
                    visible.append(entry)

        self.beginResetModel()
        self._visible = visible
        self._offset = 0
        self.endResetModel()

    def _rebuild_merges(self) -> list[LogEntry]:
        """从 _all 重新合并续行，返回首行列表（合并开关切换或容量裁剪后调用）。"""
        heads: list[LogEntry] = []
        self._tail = None
        total = 0
        for entry in self._all:
            entry.extra_lines = None
            if self._merge_multiline and self._absorb(entry, notify=False):
                entry.visible = False
                extra = len(entry.message.encode("utf-8")) + 1
                entry.disk_size = len(entry.format_line().encode("utf-8")) + 1
                if self._tail is not None:
                    self._tail.disk_size += extra
                total += extra + entry.disk_size
                continue
            self._tail = entry
            entry.disk_size = len(entry.format_line().encode("utf-8")) + 1
            total += entry.disk_size
            heads.append(entry)
        self._est_bytes = total
        self._heads = deque(heads)
        self._merges_current = True
        return heads

    def find(
        self,
        keyword: str,
        start_row: int = -1,
        direction: int = 1,
        case_sensitive: bool = False,
    ) -> int:
        rows = self.rowCount()
        if rows <= 0 or not keyword:
            return -1

        needle = keyword if case_sensitive else keyword.lower()

        def matched(row: int) -> bool:
            entry = self._visible[self._offset + row]
            text = entry.searchable_text()
            if not case_sensitive:
                text = text.lower()
            return needle in text

        if direction >= 0:
            start = 0 if start_row < 0 else (start_row + 1) % rows
            for row in range(start, rows):
                if matched(row):
                    return row
            for row in range(0, start):
                if matched(row):
                    return row
            return -1

        start = rows - 1 if start_row < 0 else (start_row - 1) % rows
        for row in range(start, -1, -1):
            if matched(row):
                return row
        for row in range(rows - 1, start, -1):
            if matched(row):
                return row
        return -1

    def match_count(self, keyword: str, case_sensitive: bool = False) -> int:
        if not keyword or self.rowCount() <= 0:
            return 0
        needle = keyword if case_sensitive else keyword.lower()
        count = 0
        for row in range(self.rowCount()):
            text = self._visible[self._offset + row].searchable_text()
            if not case_sensitive:
                text = text.lower()
            if needle in text:
                count += 1
        return count

    def _package_for(self, entry: LogEntry) -> str:
        if entry.package:
            return entry.package
        return self._pid_history.get(entry.pid, "")

    def _process_for(self, entry: LogEntry) -> str:
        name = self._package_for(entry)
        if not name:
            return str(entry.pid) if entry.pid else ""
        if self._process_format == PROCESS_FORMAT_PACKAGE:
            return name
        return f"{name} ({entry.pid})" if entry.pid else name

    def _matches(self, entry: LogEntry) -> bool:
        if entry.level not in self._levels:
            return False

        # 精确匹配，避免选了 com.demo 却混入 com.demo.other；
        # 但同应用的子进程（com.demo:push）应当保留，选中子进程本身也要保留
        if not self._app_matches(entry):
            return False

        if self._query.is_empty:
            return True
        return self._query.match(entry, self._package_for(entry))

    def _compact_if_needed(self) -> None:
        threshold = max(5_000, self._capacity // 10)
        if self._offset > threshold:
            del self._visible[: self._offset]
            self._offset = 0
