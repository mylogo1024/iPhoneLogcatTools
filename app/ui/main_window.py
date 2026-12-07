from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import sys
import time

from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QPoint,
    QPointF,
    QSettings,
    QSignalBlocker,
    QStringListModel,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QPainter,
    QPalette,
    QPixmap,
    QPolygonF,
    QShortcut,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QCompleter,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStatusBar,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core.adb import find_adb
from ..core.ios import IOSDevice, IOSTools, find_ios_tools
from ..core.ios_worker import IOSLogWorker
from ..core.log_entry import (
    ALL_LEVELS,
    DEFAULT_TIME_FORMAT,
    LogEntry,
    TIME_FORMAT_PRESETS,
    format_timestamp,
    has_time_tokens,
)
from ..core.log_model import (
    COL_LEVEL,
    COL_MESSAGE,
    COL_PROCESS,
    COL_TAG,
    HEADERS,
    PROCESS_FORMAT_OPTIONS,
    PROCESS_FORMAT_PACKAGE_PID,
    LogModel,
)
from ..core.environment import EnvironmentManager
from ..core.logcat_worker import LogcatSignals, LogcatWorker
from ..core.saved_queries import decode as decode_saved
from ..core.saved_queries import encode as encode_saved
from ..core.saved_queries import remove as remove_saved
from ..core.saved_queries import upsert as upsert_saved
from ..core.tasks import (
    AdbDownloadSignals,
    AdbDownloadWorker,
    AppListSignals,
    AppListWorker,
    DeviceListSignals,
    DeviceListWorker,
    PackageResolver,
    PackageSignals,
    SaveSignals,
    SaveWorker,
)

LEVEL_TITLES = {
    "V": "Verbose",
    "D": "Debug",
    "I": "Info",
    "W": "Warning",
    "E": "Error",
    "F": "Fatal",
    "-": "未知级别",
}

PLATFORM_ANDROID = "Android"
PLATFORM_IOS = "iOS"

ROW_HEIGHT = 22
CONTROL_HEIGHT = 30
SEARCH_HISTORY_LIMIT = 15
FONT_SIZES = (10, 11, 12, 13, 14, 16, 18)
# 应用列表文字色写死，避免跟随系统深色模式变成白字
_APP_TEXT_BRUSH = QColor("#1F2937")
_APP_SELECTED_BRUSH = QColor("#1D4ED8")
_ROLE_DISPLAY = int(Qt.DisplayRole)

_SETTINGS_ORG = "iPhoneLogcatTools"
_SETTINGS_APP = "iPhoneLogcatTools"
# 旧版应用名下的配置；改名后首次运行会迁移一次，避免用户丢掉路径/容量/搜索历史
_LEGACY_SETTINGS_ORG = "MaciPhoneLogcat"

# 应用真正使用的配置键。迁移时只认这些，避免把 macOS 全局偏好一起复制过来
_APP_SETTING_KEYS = (
    "geometry",
    "adb_path",
    "ios_tool_path",
    "capacity",
    "capacity_explicit",
    "wrap",
    "merge_multiline",
    "auto_scroll",
    "time_format",
    "process_format",
    "font_size",
    "hidden_columns",
    "column_widths",
    "levels",
    "platform",
    "device",
    "search_history",
    "search_last",
    "saved_queries",
    "packages",
    "case_sensitive",
)

_SEARCH_TIP = (
    "查询语法\n"
    "· 空格分隔的条件需同时满足：crash Nexus\n"
    "· | 或 OR 表示满足其一：crash | ANR\n"
    '· 引号锁定完整短语："connection refused"\n'
    "· /正则/ 或 re: 走正则（忽略大小写）：/timeout \\d+ms/\n"
    "· - 或 ! 取反：-tag:Test\n"
    "· 字段：tag:  msg:  app:  pid:  level:  time:\n"
    "· 级别列表 / 比较：level:E,F    level:>=W\n"
    "· 进程号列表 / 比较：pid:1234,5678    pid:>=10000"
)


def _open_settings() -> QSettings:
    """打开配置；首次以新名称启动时从旧版 MaciPhoneLogcat 迁移一次。"""
    settings = QSettings(_SETTINGS_ORG, _SETTINGS_APP)
    # macOS 原生 QSettings 的 allKeys() 会混入系统全局偏好，不能用来判断是否首次运行；
    # 只检查应用自己的键，并且只迁移白名单内的键，避免把系统设置写进应用配置。
    if any(settings.contains(key) for key in _APP_SETTING_KEYS):
        return settings
    legacy = QSettings(_LEGACY_SETTINGS_ORG, _LEGACY_SETTINGS_ORG)
    migrated = False
    for key in _APP_SETTING_KEYS:
        if legacy.contains(key):
            settings.setValue(key, legacy.value(key))
            migrated = True
    if migrated:
        settings.sync()
    return settings


def _history_icon() -> QIcon:
    """搜索框左侧的下拉三角：按 2 倍分辨率绘制，Retina 屏上不发虚。"""
    size = 16
    ratio = 2
    pixmap = QPixmap(size * ratio, size * ratio)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.scale(ratio, ratio)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#5B6472"))
    painter.drawPolygon(QPolygonF([QPointF(4.5, 6.0), QPointF(11.5, 6.0), QPointF(8.0, 10.0)]))
    painter.end()
    pixmap.setDevicePixelRatio(ratio)
    return QIcon(pixmap)


def _format_size(size: int) -> str:
    """把字节数显示成 ``12MB345KB``；不足 1MB 时只显示 KB。"""
    size = max(0, int(size))
    if size < 1024 * 1024:
        kb = 0 if size <= 0 else max(1, int(round(size / 1024)))
        return f"{kb}KB"
    mb, rest = divmod(size, 1024 * 1024)
    return f"{mb}MB{rest // 1024}KB"


def _mono_font() -> QFont:
    if sys.platform == "darwin":
        family = "Menlo"
    elif sys.platform.startswith("win"):
        family = "Consolas"
    else:
        family = "DejaVu Sans Mono"
    font = QFont(family, 11)
    font.setStyleHint(QFont.Monospace)
    return font


class LogTableView(QTableView):
    """空列表时给出提示，避免一大片空白让人以为界面坏了。"""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        model = self.model()
        if model is None or model.rowCount() > 0:
            return
        painter = QPainter(self.viewport())
        painter.setPen(QColor("#9AA3B2"))
        if model.total_count():
            text = "当前过滤条件下没有日志，试试调整应用 / 级别 / 查询条件"
        else:
            text = "暂无日志：连接设备后点击右上角「开始采集」"
        painter.drawText(self.viewport().rect(), Qt.AlignCenter, text)


def _stack_line(paragraph: str) -> str:
    """把 Java 栈行的 “at” 与后面的长标识符粘连，避免换行时 “at” 独占一行。"""
    stripped = paragraph.lstrip()
    if not stripped.startswith("at ") or " " in stripped[3:]:
        return paragraph
    indent = paragraph[: len(paragraph) - len(stripped)]
    return f"{indent}at\u00a0{stripped[3:]}"


class _LogDelegate(QStyledItemDelegate):
    """自动换行只作用于内容列；时间、级别、进程、标签保持单行省略。

    默认的 WordWrap 遇到 ``android.view.ViewRootImpl.draw(...)`` 这种没有空格的
    长串会直接省略成「…」，栈信息就丢了。这里改为按任意字符断行，并把制表符
    展开成 4 个空格，栈行缩进也更整齐。
    """

    MESSAGE_COLUMN = 4
    PAD_X = 8
    PAD_Y = 2
    # 排版结果按（文本, 宽度, 字体）缓存：滚动时只对新出现的行排版一次
    CACHE_LIMIT = 512

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.base_height = ROW_HEIGHT
        self._cache: dict[tuple[str, int, str], tuple[list[tuple[QTextLayout, float]], float]] = {}

    def initStyleOption(self, option: QStyleOptionViewItem, index) -> None:
        super().initStyleOption(option, index)
        if index.column() == COL_LEVEL:
            # 直接改字体比模型每次返回 FontRole 便宜
            option.font.setBold(True)
        elif index.column() != self.MESSAGE_COLUMN:
            option.features &= ~QStyleOptionViewItem.WrapText
            option.textElideMode = Qt.ElideRight

    def _wrapped(self, option: QStyleOptionViewItem) -> bool:
        widget = option.widget
        if widget is None:
            return False
        word_wrap = getattr(widget, "wordWrap", None)
        return bool(word_wrap is not None and word_wrap())

    def _text_width(self, option: QStyleOptionViewItem, index) -> int:
        widget = option.widget
        width = widget.columnWidth(index.column()) if widget is not None else option.rect.width()
        return max(60, width - 2 * self.PAD_X)

    def _layouts(
        self, text: str, width: int, font: QFont
    ) -> tuple[list[tuple[QTextLayout, float]], float]:
        """按换行符分段排版，每段内部按任意字符断行（QTextLayout 不认 \\n）。"""
        layouts: list[tuple[QTextLayout, float]] = []
        top = 0.0
        empty_line = float(QFontMetrics(font).lineSpacing())
        for paragraph in text.split("\n"):
            layout = QTextLayout(_stack_line(paragraph.replace("\t", "    ")), font)
            text_option = QTextOption()
            text_option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            layout.setTextOption(text_option)
            layout.beginLayout()
            height = 0.0
            while True:
                line = layout.createLine()
                if not line.isValid():
                    break
                line.setLineWidth(width)
                line.setPosition(QPointF(0.0, height))
                height += line.height()
            layout.endLayout()
            layouts.append((layout, top))
            top += height if height > 0 else empty_line
        return layouts, top

    def layouts_for(
        self, text: str, width: int, font: QFont
    ) -> tuple[list[tuple[QTextLayout, float]], float]:
        key = (text, width, font.key())
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        result = self._layouts(text, width, font)
        if len(self._cache) >= self.CACHE_LIMIT:
            self._cache.clear()
        self._cache[key] = result
        return result

    def height_for(self, text: str, width: int, font: QFont) -> int:
        _, height = self.layouts_for(text, width, font)
        return int(height + 0.999) + 2 * self.PAD_Y

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        if index.column() != self.MESSAGE_COLUMN or not self._wrapped(option):
            return super().sizeHint(option, index)
        width = self._text_width(option, index)
        text = str(index.data(Qt.DisplayRole) or "")
        return QSize(width, max(self.base_height, self.height_for(text, width, option.font)))

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        if index.column() != self.MESSAGE_COLUMN or not self._wrapped(option):
            super().paint(painter, option, index)
            return

        # 背景、选中态、焦点框交给样式绘制，文字自己按任意字符换行
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)

        text = str(index.data(Qt.DisplayRole) or "")
        layouts, _ = self.layouts_for(text, self._text_width(option, index), option.font)
        selected = bool(opt.state & QStyle.State_Selected)
        color = opt.palette.color(QPalette.HighlightedText if selected else QPalette.Text)
        painter.save()
        painter.setClipRect(option.rect)
        painter.setPen(color)
        origin = QPointF(option.rect.x() + self.PAD_X, option.rect.y() + self.PAD_Y)
        for layout, top in layouts:
            layout.draw(painter, QPointF(origin.x(), origin.y() + top))
        painter.restore()


class _AppListWidget(QListWidget):
    """应用列表整行可点击。

    默认只有左侧那一小块勾选框能切换，点应用名完全没反应；这里改成点整行就切换，
    并吞掉事件，避免勾选框区域被委托再切换一次。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._skip_release = False

    def mousePressEvent(self, event) -> None:
        # 新的一次按下意味着上一次双击序列已经结束
        self._skip_release = False
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        # 双击第一下已经切换过，第二下不再切换
        self._skip_release = True
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._skip_release:
            self._skip_release = False
            return
        if event.button() != Qt.LeftButton:
            super().mouseReleaseEvent(event)
            return

        item = self.itemAt(event.position().toPoint())
        if item is None or not (item.flags() & Qt.ItemIsUserCheckable):
            super().mouseReleaseEvent(event)
            return

        item.setCheckState(Qt.Checked if item.checkState() != Qt.Checked else Qt.Unchecked)


class AppFilterButton(QPushButton):
    """应用筛选：弹出可搜索、可多选的进程/包名列表，不勾选即显示全部。"""

    changed = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("应用：全部 ▾", parent)
        self.setObjectName("AppFilterButton")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumWidth(150)
        self.setMaximumWidth(250)
        self.setToolTip("按应用/进程过滤，可多选；不勾选即显示全部")
        self._apps: list[str] = []
        self._selected: set[str] = set()

        self._popup = QFrame(self, Qt.Popup)
        self._popup.setObjectName("AppFilterPopup")
        layout = QVBoxLayout(self._popup)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        self._search = QLineEdit(self._popup)
        self._search.setPlaceholderText("搜索应用 / 进程")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._apply_text_filter)
        layout.addWidget(self._search)

        self._list = _AppListWidget(self._popup)
        self._list.setObjectName("AppFilterList")
        self._list.setSelectionMode(QAbstractItemView.NoSelection)
        self._list.setUniformItemSizes(True)
        self._list.setMinimumWidth(390)
        self._list.setMaximumHeight(360)
        self._list.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._list)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        self._summary = QLabel("未选择时显示全部", self._popup)
        self._summary.setStyleSheet("color: #6B7280;")
        self._clear = QPushButton("显示全部", self._popup)
        self._clear.setToolTip("清除所有勾选，恢复显示全部进程")
        self._clear.clicked.connect(self._clear_and_close)
        footer.addWidget(self._summary, 1)
        footer.addWidget(self._clear)
        layout.addLayout(footer)

        self.clicked.connect(self._open_popup)
        escape = QShortcut(QKeySequence(Qt.Key_Escape), self._popup)
        escape.activated.connect(self._popup.hide)

    def selection(self) -> list[str]:
        return sorted(self._selected)

    def set_apps(self, apps) -> None:
        unique = sorted({str(app) for app in apps if app})
        if unique == self._apps:
            return
        self._apps = unique
        self._update_summary()
        if self._popup.isVisible():
            self._rebuild()

    def clear_selection(self) -> None:
        if not self._selected:
            return
        self._selected.clear()
        self._update_text()
        self._update_summary()
        if self._popup.isVisible():
            self._rebuild()
        self.changed.emit([])

    def _clear_and_close(self) -> None:
        """底部按钮：清空勾选并收起弹窗，给出明确反馈。"""
        self.clear_selection()
        self._popup.hide()

    def _open_popup(self) -> None:
        self._rebuild()
        self._popup.setFixedWidth(max(420, self.width()))
        self._popup.move(self.mapToGlobal(QPoint(0, self.height() + 2)))
        self._popup.show()
        self._search.setFocus()
        self._search.selectAll()

    def _rebuild(self) -> None:
        blocker = QSignalBlocker(self._list)
        self._list.clear()
        # 已选但暂时不在列表里的项也保留，避免设备刷新后筛选条件悄悄失效
        for name in sorted(set(self._apps) | self._selected):
            item = QListWidgetItem(name, self._list)
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if name in self._selected else Qt.Unchecked)
            self._mark_item(item)
        del blocker
        self._apply_text_filter(self._search.text())

    @staticmethod
    def _mark_item(item: QListWidgetItem) -> None:
        """已勾选的行用蓝色文字标示；未勾选也写死深色，避免深色模式下变成白字。"""
        if item.checkState() == Qt.Checked:
            item.setForeground(_APP_SELECTED_BRUSH)
        else:
            item.setForeground(_APP_TEXT_BRUSH)

    def _apply_text_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for index in range(self._list.count()):
            item = self._list.item(index)
            item.setHidden(bool(needle) and needle not in item.text().lower())
        self._fit_popup()

    def _fit_popup(self) -> None:
        visible = sum(1 for index in range(self._list.count()) if not self._list.item(index).isHidden())
        row = self._list.sizeHintForRow(0) if self._list.count() else 24
        self._list.setFixedHeight(max(row * 3 + 8, min(360, row * max(visible, 1) + 8)))
        self._popup.adjustSize()

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        name = item.text()
        if item.checkState() == Qt.Checked:
            self._selected.add(name)
        else:
            self._selected.discard(name)
        self._mark_item(item)
        self._update_text()
        self._update_summary()
        self.changed.emit(sorted(self._selected))

    def _update_text(self) -> None:
        if not self._selected:
            self.setText("应用：全部 ▾")
            return
        names = sorted(self._selected)
        first = names[0] if len(names[0]) <= 18 else names[0][:18] + "…"
        suffix = f" +{len(names) - 1}" if len(names) > 1 else ""
        self.setText(f"应用：{first}{suffix} ▾")

    def _update_summary(self) -> None:
        count = len(self._selected)
        if count:
            self._summary.setText(f"已选 {count} 个应用")
        else:
            self._summary.setText(f"共 {len(self._apps)} 个应用，未选择时显示全部")



class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("安卓、苹果手机日志采集工具")
        self.setMinimumSize(1180, 720)
        self.resize(1680, 960)

        self.settings = _open_settings()
        self._capacity = 200_000
        # 用户是否在「日志上限…」里手动改过；没改过才把旧的 15 万默认值迁到 20 万
        self._capacity_explicit = False
        self._time_format = DEFAULT_TIME_FORMAT
        self._process_format = PROCESS_FORMAT_PACKAGE_PID
        self._font_size = 11
        self._row_height = ROW_HEIGHT
        self.model = LogModel(capacity=self._capacity)
        self.worker: LogcatWorker | IOSLogWorker | None = None
        self.thread_pool = QThreadPool(self)
        self.thread_pool.setMaxThreadCount(4)
        self.paused = False
        self.capturing = False
        # 区分「用户主动停止」与「采集进程自己退出」，决定结束时状态栏怎么显示
        self._stop_requested = False
        self._last_error = ""
        # 程序内主动选中行（跳首行/跳最新/右键选中）时，不要触发「暂停自动滚动」
        self._selection_guard = False
        # 信号对象统一以本窗口为父对象，保证始终在主线程析构
        self._signals = LogcatSignals(self)
        self.received_count = 0
        self.rate_count = 0
        self.rate_started = time.monotonic()
        self.platform = PLATFORM_ANDROID
        self.ios_tools: IOSTools = find_ios_tools()
        self.ios_devices: list[IOSDevice] = []
        # 各平台最近一次选择的工具路径，切换平台时互不覆盖
        self._tool_paths = {PLATFORM_ANDROID: "", PLATFORM_IOS: ""}
        self._device_worker: DeviceListWorker | None = None
        self._device_signals = DeviceListSignals(self)
        self._device_signals.listed.connect(self.on_devices_listed)
        self._device_silent = True
        self._device_pending: bool | None = None
        self._resolver_worker: PackageResolver | None = None
        self._resolver_signals = PackageSignals(self)
        self._resolver_signals.resolved.connect(self.on_packages_resolved)
        self._app_worker: AppListWorker | None = None
        self._app_signals = AppListSignals(self)
        self._app_signals.listed.connect(self.on_apps_listed)
        self._known_apps: set[str] = set()
        self._apps_device = ""
        # 设备/平台切换时递增，使在途的后台结果自动失效
        self._app_token = 0
        self._resolve_token = 0
        self._adb_download_worker: AdbDownloadWorker | None = None
        # 不挂到窗口：下载可能在退出时仍在跑，不能随窗口一起被销毁
        app_instance = QApplication.instance()
        self._adb_download_signals = AdbDownloadSignals(app_instance)
        self._adb_download_signals.progress.connect(self.on_adb_download_progress)
        self._adb_download_signals.succeeded.connect(self.on_adb_download_succeeded)
        self._adb_download_signals.failed.connect(self.on_adb_download_failed)
        self._adb_download_warned = False
        self._adb_download_failed = False
        self._env_check_shown = False
        self._save_worker: SaveWorker | None = None
        self._save_signals = SaveSignals(self)
        self._save_signals.succeeded.connect(self.on_save_succeeded)
        self._save_signals.failed.connect(self.on_save_failed)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(350)
        self._search_timer.timeout.connect(self.apply_filters)
        self._query_error = ""
        # 最近查询（最新的在前，最多 SEARCH_HISTORY_LIMIT 条）
        self._search_history: list[str] = []
        # 命名保存的常用查询：[(名称, 查询表达式)]
        self._saved_queries: list[tuple[str, str]] = []

        self._rate_timer = QTimer(self)
        self._rate_timer.setInterval(1000)
        self._rate_timer.timeout.connect(self.update_rate)

        self._device_timer = QTimer(self)
        self._device_timer.setInterval(15_000)
        self._device_timer.timeout.connect(lambda: self.refresh_devices(silent=True))

        self._pid_timer = QTimer(self)
        self._pid_timer.setInterval(10_000)
        self._pid_timer.timeout.connect(self.resolve_packages)
        # 选中的应用重启后会出现新 PID，等 10 秒轮询太久；按需补一次解析并做节流
        self._last_resolve = 0.0

        # 高吞吐时先攒批，再按固定频率一次性写入模型，避免界面被逐批刷新拖死
        self._pending_entries: list[LogEntry] = []
        self._stick_to_bottom = True
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(50)
        self._flush_timer.timeout.connect(self.flush_pending)

        # 自动换行时只为可视行计算高度，避免每批插入触发全表重算
        self._row_timer = QTimer(self)
        self._row_timer.setSingleShot(True)
        self._row_timer.setInterval(120)
        self._row_timer.timeout.connect(self.adjust_visible_rows)

        self._build_ui()
        self._connect_signals()
        self._load_settings()
        self.apply_filters()
        # ⌘Q / app.quit() 不会触发 closeEvent，这里兜底保存设置与搜索历史
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._on_about_to_quit)
        self.refresh_devices(silent=True)
        self._rate_timer.start()
        self._device_timer.start()
        self._pid_timer.start()
        self.update_status()
        self._check_environment()

    def _build_ui(self) -> None:
        central = QWidget(self)
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        self.setCentralWidget(central)

        header = QWidget(central)
        header.setObjectName("Header")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(14, 10, 14, 10)
        header_layout.setSpacing(8)

        # 第一行：平台 / 设备 / 工具路径 / 采集控制
        session = QHBoxLayout()
        session.setSpacing(8)

        self.platform_buttons: dict[str, QPushButton] = {}
        platform_group = QButtonGroup(self)
        platform_group.setExclusive(True)
        for index, name in enumerate((PLATFORM_ANDROID, PLATFORM_IOS)):
            button = QPushButton(name)
            button.setObjectName("PlatformLeft" if index == 0 else "PlatformRight")
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setFixedHeight(CONTROL_HEIGHT)
            button.setMinimumWidth(86)
            platform_group.addButton(button)
            self.platform_buttons[name] = button
            session.addWidget(button)

        session.addWidget(self._divider())
        device_label = QLabel("设备")
        device_label.setObjectName("FieldLabel")
        session.addWidget(device_label)
        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(210)
        self.device_combo.setPlaceholderText("未检测到设备")
        self.device_combo.setFixedHeight(CONTROL_HEIGHT)
        session.addWidget(self.device_combo)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setFixedHeight(CONTROL_HEIGHT)
        session.addWidget(self.refresh_button)

        session.addWidget(self._divider())
        self.tool_label = QLabel("adb")
        self.tool_label.setObjectName("FieldLabel")
        session.addWidget(self.tool_label)
        self.adb_edit = QLineEdit()
        self.adb_edit.setPlaceholderText("自动检测，未找到时可手动指定")
        self.adb_edit.setMinimumWidth(200)
        self.adb_edit.setMaximumWidth(320)
        self.adb_edit.setFixedHeight(CONTROL_HEIGHT)
        session.addWidget(self.adb_edit)
        self.adb_browse = QPushButton("选择")
        self.adb_browse.setFixedHeight(CONTROL_HEIGHT)
        session.addWidget(self.adb_browse)
        self.ios_hint = QLabel("")
        self.ios_hint.setObjectName("WarnLabel")
        session.addWidget(self.ios_hint)

        session.addStretch(1)

        self.clear_button = QPushButton("清空")
        self.start_button = QPushButton("开始采集")
        self.start_button.setObjectName("PrimaryButton")
        self.pause_button = QPushButton("暂停")
        self.stop_button = QPushButton("停止")
        for button in (self.clear_button, self.start_button, self.pause_button, self.stop_button):
            button.setFixedHeight(CONTROL_HEIGHT)
            session.addWidget(button)
        self.pause_button.setEnabled(False)
        self.stop_button.setEnabled(False)

        # 第二行：应用 / 级别 / 查询 / 保存 / 视图
        filters = QHBoxLayout()
        filters.setSpacing(8)

        self.app_button = AppFilterButton(self)
        self.app_button.setFixedHeight(CONTROL_HEIGHT)
        filters.addWidget(self.app_button)

        # 有筛选时出现的「✕」：不打开弹窗也能一键清除应用筛选
        self.clear_app_button = QToolButton()
        self.clear_app_button.setObjectName("ClearAppButton")
        self.clear_app_button.setText("✕")
        self.clear_app_button.setFixedSize(CONTROL_HEIGHT, CONTROL_HEIGHT)
        self.clear_app_button.setCursor(Qt.PointingHandCursor)
        self.clear_app_button.setToolTip("清除应用筛选（显示全部进程）")
        self.clear_app_button.hide()
        filters.addWidget(self.clear_app_button)

        self.level_button = QToolButton()
        self.level_button.setFixedHeight(CONTROL_HEIGHT)
        self.level_button.setPopupMode(QToolButton.InstantPopup)
        self.level_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.level_menu = QMenu(self.level_button)
        self.level_actions: dict[str, QAction] = {}
        self.level_menu.addAction("全选").triggered.connect(lambda: self._set_all_levels(True))
        self.level_menu.addAction("反选").triggered.connect(self._invert_levels)
        self.level_menu.addAction("取消全选").triggered.connect(lambda: self._set_all_levels(False))
        self.level_menu.addSeparator()
        for level in ALL_LEVELS:
            action = self.level_menu.addAction(f"{level}    {LEVEL_TITLES.get(level, level)}")
            action.setCheckable(True)
            action.setChecked(True)
            action.triggered.connect(lambda *_: self.apply_levels())
            self.level_actions[level] = action
        self.level_button.setMenu(self.level_menu)
        filters.addWidget(self.level_button)

        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("SearchEdit")
        self.search_edit.setPlaceholderText('多条件搜索：空格=与，| =或，/正则/，-排除，tag: app: level:')
        self.search_edit.setToolTip(_SEARCH_TIP)
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedHeight(CONTROL_HEIGHT)
        self.search_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        filters.addWidget(self.search_edit, 1)

        # 历史菜单挂在搜索框最前面的小三角上，避免额外占一行按钮
        self.history_menu = QMenu(self)
        self.history_menu.aboutToShow.connect(self._fill_history_menu)
        self._history_action = self.search_edit.addAction(
            _history_icon(), QLineEdit.LeadingPosition
        )
        self._history_action.setToolTip(
            f"最近查询（最多 {SEARCH_HISTORY_LIMIT} 条）\n"
            "回车、开始采集或关闭窗口时自动记录"
        )
        self._history_action.triggered.connect(self._show_history_menu)

        self._history_model = QStringListModel(self)
        self._search_completer = QCompleter(self._history_model, self)
        self._search_completer.setCaseSensitivity(Qt.CaseInsensitive)
        self._search_completer.setFilterMode(Qt.MatchContains)
        self._search_completer.setCompletionMode(QCompleter.PopupCompletion)
        self._search_completer.setMaxVisibleItems(SEARCH_HISTORY_LIMIT)
        self._search_completer.activated.connect(self._apply_history)
        self.search_edit.setCompleter(self._search_completer)
        self.search_edit.installEventFilter(self)

        self.save_button = QPushButton("保存")
        self.save_button.setFixedHeight(CONTROL_HEIGHT)
        filters.addWidget(self.save_button)

        # 跳到首行 / 自动滚动直接放在界面上，不再藏在「视图」菜单里
        self.top_action = QAction("跳到首行", self)
        self.top_action.setShortcut("Ctrl+Home")
        self.top_action.setToolTip("跳到首行（Ctrl+Home）")
        self.auto_scroll_action = QAction("自动滚动", self)
        self.auto_scroll_action.setCheckable(True)
        self.auto_scroll_action.setChecked(True)
        self.auto_scroll_action.setToolTip(
            "始终显示最新日志；点击日志行或选中日志时自动暂停跟随，点此恢复"
        )
        self.top_button = QToolButton()
        self.top_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.top_button.setFixedHeight(CONTROL_HEIGHT)
        self.top_button.setDefaultAction(self.top_action)
        filters.addWidget(self.top_button)
        self.auto_scroll_button = QToolButton()
        self.auto_scroll_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.auto_scroll_button.setFixedHeight(CONTROL_HEIGHT)
        self.auto_scroll_button.setDefaultAction(self.auto_scroll_action)
        filters.addWidget(self.auto_scroll_button)

        self.view_button = QToolButton()
        self.view_button.setText("视图 ▾")
        self.view_button.setFixedHeight(CONTROL_HEIGHT)
        self.view_button.setPopupMode(QToolButton.InstantPopup)
        self.view_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.view_menu = QMenu(self.view_button)
        self.wrap_action = self.view_menu.addAction("自动换行（仅内容列）")
        self.wrap_action.setCheckable(True)
        self.merge_action = self.view_menu.addAction("合并多行（堆栈折叠）")
        self.merge_action.setCheckable(True)
        self.merge_action.setChecked(True)
        self.view_menu.addSeparator()

        self.columns_menu = self.view_menu.addMenu("显示列")
        self.column_actions: dict[int, QAction] = {}
        for column in (COL_LEVEL, COL_PROCESS, COL_TAG, COL_MESSAGE):
            action = self.columns_menu.addAction(HEADERS[column])
            action.setCheckable(True)
            action.setChecked(True)
            action.toggled.connect(
                lambda checked, col=column: self.set_column_visible(col, checked)
            )
            self.column_actions[column] = action

        self.time_menu = self.view_menu.addMenu("时间格式")
        self.time_format_actions: dict[str, QAction] = {}
        time_group = QActionGroup(self)
        time_group.setExclusive(True)
        for pattern, label in TIME_FORMAT_PRESETS:
            action = self.time_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(pattern == DEFAULT_TIME_FORMAT)
            action.triggered.connect(lambda _checked=False, p=pattern: self.set_time_format(p))
            time_group.addAction(action)
            self.time_format_actions[pattern] = action
        self.time_menu.addSeparator()
        custom_time_action = self.time_menu.addAction("自定义…")
        custom_time_action.triggered.connect(self._edit_time_format)

        self.process_menu = self.view_menu.addMenu("进程显示")
        self.process_format_actions: dict[str, QAction] = {}
        process_group = QActionGroup(self)
        process_group.setExclusive(True)
        for process_format, label in PROCESS_FORMAT_OPTIONS:
            action = self.process_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(process_format == PROCESS_FORMAT_PACKAGE_PID)
            action.triggered.connect(
                lambda _checked=False, fmt=process_format: self.set_process_format(fmt)
            )
            process_group.addAction(action)
            self.process_format_actions[process_format] = action

        self.font_menu = self.view_menu.addMenu("字体大小")
        self.font_actions: dict[int, QAction] = {}
        font_group = QActionGroup(self)
        font_group.setExclusive(True)
        for size in FONT_SIZES:
            action = self.font_menu.addAction(f"{size} pt")
            action.setCheckable(True)
            action.setChecked(size == 11)
            action.triggered.connect(lambda _checked=False, value=size: self.set_font_size(value))
            font_group.addAction(action)
            self.font_actions[size] = action

        self.view_menu.addSeparator()
        self.capacity_action = self.view_menu.addAction("日志上限…")
        self.capacity_action.triggered.connect(self.edit_capacity)
        self.view_button.setMenu(self.view_menu)
        filters.addWidget(self.view_button)

        header_layout.addLayout(session)
        header_layout.addLayout(filters)
        central_layout.addWidget(header)

        # 日志表
        body = QWidget(central)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(12, 10, 12, 10)
        body_layout.setSpacing(0)
        self.table = LogTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setWordWrap(False)
        self.table.setFont(_mono_font())
        self.table.setItemDelegate(_LogDelegate(self.table))
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.verticalHeader().setDefaultSectionSize(self._row_height)
        self.table.verticalHeader().setMinimumSectionSize(18)
        table_header = self.table.horizontalHeader()
        table_header.setHighlightSections(False)
        table_header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        table_header.setFixedHeight(32)
        # 列宽固定，避免 ResizeToContents 在每次插入时扫描全表
        for column in range(len(HEADERS)):
            table_header.setSectionResizeMode(column, QHeaderView.Interactive)
        table_header.setSectionResizeMode(len(HEADERS) - 1, QHeaderView.Stretch)
        metrics = QFontMetrics(self.table.font())
        self.table.setColumnWidth(0, metrics.horizontalAdvance("11-27 16:58:51.4850") + 30)
        self.table.setColumnWidth(1, 54)
        self.table.setColumnWidth(2, 320)
        self.table.setColumnWidth(3, 180)
        body_layout.addWidget(self.table, 1)
        central_layout.addWidget(body, 1)

        # 状态栏
        self.status_bar = QStatusBar()
        self.status_bar.setSizeGripEnabled(False)
        self.setStatusBar(self.status_bar)
        self.status_state = QLabel("● 未开始")
        self.status_state.setObjectName("StateLabel")
        self.status_total = QLabel("总行数 0")
        self.status_visible = QLabel("显示 0")
        self.status_rate = QLabel("速率 0 条/秒")
        self.status_size = QLabel("约 0KB")
        self.status_size.setToolTip("按当前日志内容估算保存为 .log 的文件大小")
        # 状态居左，统计固定在右侧：临时消息出现时不会把统计挤掉
        self.status_bar.addWidget(self.status_state)
        for label in (self.status_total, self.status_visible, self.status_rate, self.status_size):
            self.status_bar.addPermanentWidget(label)

        self.setStyleSheet(self._stylesheet())

    def _divider(self) -> QFrame:
        line = QFrame()
        line.setObjectName("VDivider")
        line.setFrameShape(QFrame.VLine)
        line.setFixedSize(1, 20)
        return line

    def _stylesheet(self) -> str:
        return """
            QMainWindow { background: #F4F5F7; }
            #Header { background: #FFFFFF; border-bottom: 1px solid #E4E7EC; }
            #VDivider { background: #E4E7EC; border: none; }
            #FieldLabel { color: #8A94A6; font-size: 12px; }
            #WarnLabel { color: #B45309; font-size: 12px; }
            QLabel { color: #374151; }
            QLineEdit, QComboBox {
                padding: 0 8px;
                border: 1px solid #DCE1E7;
                border-radius: 5px;
                background: #FFFFFF;
                color: #1F2937;
                selection-background-color: #BFDBFE;
            }
            QLineEdit:focus, QComboBox:focus { border-color: #2F6FEB; }
            QLineEdit#SearchEdit[invalid="true"] {
                border-color: #DC2626;
                background: #FFF7F7;
            }
            QComboBox::drop-down { border: none; width: 18px; }
            QPushButton {
                padding: 0 14px;
                border: 1px solid #DCE1E7;
                border-radius: 5px;
                background: #FFFFFF;
                color: #1F2937;
            }
            QPushButton:hover { background: #F5F6F8; }
            QPushButton:pressed { background: #EDEFF2; }
            QPushButton:disabled { color: #A9B1BE; background: #FAFBFC; border-color: #E9ECF0; }
            QPushButton#PrimaryButton { background: #2F6FEB; border-color: #2F6FEB; color: #FFFFFF; font-weight: 600; }
            QPushButton#PrimaryButton:hover { background: #2560D4; }
            QPushButton#PrimaryButton:pressed { background: #1F52B8; }
            QPushButton#PrimaryButton:disabled { background: #A9C4F5; border-color: #A9C4F5; color: #F7FAFF; }
            QPushButton#PlatformLeft, QPushButton#PlatformRight { color: #4B5563; }
            QPushButton#PlatformLeft {
                border-top-left-radius: 5px; border-bottom-left-radius: 5px;
                border-top-right-radius: 0; border-bottom-right-radius: 0;
            }
            QPushButton#PlatformRight {
                border-top-right-radius: 5px; border-bottom-right-radius: 5px;
                border-top-left-radius: 0; border-bottom-left-radius: 0;
                border-left: none;
            }
            QPushButton#PlatformLeft:checked, QPushButton#PlatformRight:checked {
                background: #EAF1FE;
                border-color: #2F6FEB;
                color: #1D4ED8;
                font-weight: 600;
            }
            QToolButton {
                padding: 0 12px;
                border: 1px solid #DCE1E7;
                border-radius: 5px;
                background: #FFFFFF;
                color: #1F2937;
            }
            QToolButton:hover { background: #F5F6F8; }
            QToolButton:checked {
                background: #EAF1FE;
                border-color: #2F6FEB;
                color: #1D4ED8;
                font-weight: 600;
            }
            QToolButton::menu-indicator { image: none; width: 0; }
            QTableView {
                border: 1px solid #E4E7EC;
                border-radius: 6px;
                background: #FFFFFF;
                color: #1F2937;
                alternate-background-color: #FAFBFC;
                gridline-color: transparent;
                selection-background-color: #DCE9FF;
                selection-color: #111827;
            }
            QTableView::item { padding: 0 8px; border: none; }
            QTableView::item:selected { background: #DCE9FF; color: #111827; }
            QHeaderView::section {
                background: #FFFFFF;
                color: #7C8798;
                padding: 0 10px;
                border: none;
                border-bottom: 1px solid #E4E7EC;
                font-size: 12px;
                font-weight: 600;
            }
            QHeaderView::section:hover { color: #374151; }
            QStatusBar { background: #FFFFFF; border-top: 1px solid #E4E7EC; }
            QStatusBar::item { border: none; }
            QStatusBar QLabel { color: #6B7280; font-size: 12px; padding: 0 8px; }
            QStatusBar QLabel#StateLabel { font-weight: 600; }
            QMenu {
                background: #FFFFFF;
                color: #1F2937;
                border: 1px solid #DCE1E7;
                border-radius: 6px;
                padding: 5px;
            }
            QMenu::item { padding: 6px 26px; border-radius: 4px; color: #1F2937; }
            QMenu::item:selected { background: #EAF1FE; color: #1F2937; }
            QMenu::item:disabled { color: #A9B1BE; }
            QMenu::separator { height: 1px; background: #E9ECF0; margin: 5px 8px; }
            QDialog, QMessageBox, QInputDialog { background: #FFFFFF; color: #1F2937; }
            QDialog QLabel, QMessageBox QLabel, QInputDialog QLabel { color: #374151; }
            QToolTip {
                background: #FFFFFF;
                color: #1F2937;
                border: 1px solid #DCE1E7;
                padding: 4px 6px;
            }
            #AppFilterPopup { background: #FFFFFF; color: #1F2937; border: 1px solid #DCE1E7; border-radius: 8px; }
            #AppFilterList { border: 1px solid #E4E7EC; border-radius: 6px; background: #FFFFFF; color: #1F2937; }
            #AppFilterList::item { padding: 3px 6px; border-radius: 4px; color: #1F2937; }
            #AppFilterList::item:hover { background: #F3F6FA; }
            #AppFilterList::indicator { width: 15px; height: 15px; }
            QToolButton#ClearAppButton {
                padding: 0;
                border: 1px solid #F1C4C4;
                background: #FDF2F2;
                color: #B91C1C;
                font-weight: 600;
            }
            QToolButton#ClearAppButton:hover { background: #FCE5E5; border-color: #E7A9A9; }
        """

    def _connect_signals(self) -> None:
        self.refresh_button.clicked.connect(lambda: self.refresh_devices(silent=False))
        self.adb_browse.clicked.connect(self.choose_tool)
        for name, button in self.platform_buttons.items():
            button.clicked.connect(lambda _checked=False, value=name: self.on_platform_changed(value))
        self.device_combo.currentTextChanged.connect(lambda *_: self.refresh_apps())
        self.start_button.clicked.connect(self.start_capture)
        self.pause_button.clicked.connect(self.toggle_pause)
        self.stop_button.clicked.connect(self.stop_capture)
        self.clear_button.clicked.connect(self.clear_logs)
        self.app_button.changed.connect(self.on_apps_changed)
        self.clear_app_button.clicked.connect(self.clear_app_filter)
        self.wrap_action.toggled.connect(self.on_wrap_changed)
        self.merge_action.toggled.connect(self.on_merge_changed)
        self.auto_scroll_action.toggled.connect(self.on_auto_scroll_changed)
        self.top_action.triggered.connect(lambda: self.scroll_top(select=True))
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.search_edit.textChanged.connect(lambda *_: self._search_timer.start())
        self.search_edit.returnPressed.connect(self._commit_search)
        self.save_button.clicked.connect(self.save_logs)
        self.table.verticalScrollBar().valueChanged.connect(self.on_table_scrolled)
        self.table.horizontalHeader().sectionResized.connect(lambda *_: self._schedule_row_adjust())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_menu)
        self.copy_shortcut = QShortcut(QKeySequence.Copy, self.table)
        self.copy_shortcut.activated.connect(self.copy_selection)
        self.find_shortcut = QShortcut(QKeySequence.Find, self)
        self.find_shortcut.activated.connect(self._focus_search)

    def _load_settings(self) -> None:
        geometry = self.settings.value("geometry")
        if isinstance(geometry, QByteArray) and not geometry.isEmpty():
            self.restoreGeometry(geometry)

        # 先恢复上次手工指定的工具路径，失效时再退回自动探测
        saved_adb = self.settings.value("adb_path", "", str).strip()
        self._tool_paths[PLATFORM_ANDROID] = (
            saved_adb if saved_adb and Path(saved_adb).is_file() else find_adb()
        )
        saved_ios = self.settings.value("ios_tool_path", "", str).strip()
        self._tool_paths[PLATFORM_IOS] = (
            saved_ios if saved_ios and Path(saved_ios).is_file() else self.ios_tools.idevicesyslog
        )
        self.adb_edit.setText(self._tool_paths[PLATFORM_ANDROID])
        self.adb_edit.setCursorPosition(0)
        try:
            value = int(self.settings.value("capacity", 200_000))
        except (TypeError, ValueError):
            value = 200_000
        # 配置被手工改坏时也要落在「日志上限…」允许的范围内
        self._capacity = max(1_000, min(2_000_000, value))
        # 旧版本默认是 15 万；没在「日志上限…」里手动改过的用户直接迁到 20 万
        self._capacity_explicit = self.settings.value("capacity_explicit", False, bool)
        if not self._capacity_explicit and self._capacity == 150_000:
            self._capacity = 200_000
        self.model.set_capacity(self._capacity)
        self._update_capacity_action()
        self.wrap_action.setChecked(self.settings.value("wrap", False, bool))
        self.merge_action.setChecked(self.settings.value("merge_multiline", True, bool))
        self.auto_scroll_action.setChecked(self.settings.value("auto_scroll", True, bool))

        time_format = self.settings.value("time_format", DEFAULT_TIME_FORMAT, str).strip()
        if not has_time_tokens(time_format):
            time_format = DEFAULT_TIME_FORMAT
        self.set_time_format(time_format)

        process_format = self.settings.value(
            "process_format", PROCESS_FORMAT_PACKAGE_PID, str
        )
        self.set_process_format(process_format)

        try:
            font_size = int(self.settings.value("font_size", 11))
        except (TypeError, ValueError):
            font_size = 11
        self.set_font_size(font_size)

        hidden_value = self.settings.value("hidden_columns", "", str)
        hidden_columns = {
            int(part) for part in str(hidden_value).split(",") if part.strip().isdigit()
        }
        for column, action in self.column_actions.items():
            visible = column not in hidden_columns
            action.setChecked(visible)
            self.table.setColumnHidden(column, not visible)
        self._update_stretch_column()

        widths = self.settings.value("column_widths", "", str)
        saved_widths = [int(part) for part in str(widths).split(",") if part.strip().isdigit()]
        if len(saved_widths) == 4:
            for column, width in enumerate(saved_widths):
                if width >= 20:
                    self.table.setColumnWidth(column, width)

        selected = self.settings.value("levels", ",".join(ALL_LEVELS), str).split(",")
        for level, action in self.level_actions.items():
            action.setChecked(level in selected)
        self.model.set_levels(
            level for level, action in self.level_actions.items() if action.isChecked()
        )
        self._update_level_button()
        all_levels_off = not any(action.isChecked() for action in self.level_actions.values())

        platform = self.settings.value("platform", PLATFORM_ANDROID, str)

        history = self.settings.value("search_history", [])
        if isinstance(history, str):
            history = [history]
        restored: list[str] = []
        for item in history or []:
            text = str(item).strip()
            if not text or any(text.lower() == seen.lower() for seen in restored):
                continue
            restored.append(text)
            if len(restored) >= SEARCH_HISTORY_LIMIT:
                break
        self._search_history = restored
        self._history_model.setStringList(restored)

        saved = self.settings.value("saved_queries", [])
        if isinstance(saved, str):
            saved = [saved]
        self._saved_queries = decode_saved(saved)

        device = self.settings.value("device", "", str)
        if device:
            self.device_combo.addItem(device)

        self.on_wrap_changed(self.wrap_action.isChecked())
        self.on_platform_changed(platform, persist=False, check_env=False)

        # 平台恢复会清空搜索框，所以上次查询放到最后再放回去
        last_query = self.settings.value("search_last", "", str).strip()
        if last_query:
            self.search_edit.setText(last_query)
            self._search_timer.stop()

        # 平台恢复时的状态栏消息会覆盖提示，所以放到最后再给
        if all_levels_off:
            self.status_bar.showMessage("上次取消了全部级别，可在「级别」菜单点「全选」恢复", 8000)

    def _save_settings(self) -> None:
        self._remember_query()
        self._persist_last_query()
        self._sync_tool_paths()
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("adb_path", self._tool_paths[PLATFORM_ANDROID])
        self.settings.setValue("capacity", self._capacity)
        self.settings.setValue("capacity_explicit", self._capacity_explicit)
        self.settings.setValue("wrap", self.wrap_action.isChecked())
        self.settings.setValue("merge_multiline", self.merge_action.isChecked())
        self.settings.setValue("auto_scroll", self.auto_scroll_action.isChecked())
        self.settings.setValue("time_format", self._time_format)
        self.settings.setValue("process_format", self._process_format)
        self.settings.setValue("font_size", self._font_size)
        self.settings.setValue(
            "hidden_columns",
            ",".join(
                str(column)
                for column in range(len(HEADERS))
                if self.table.isColumnHidden(column)
            ),
        )
        self.settings.setValue(
            "column_widths",
            ",".join(str(self.table.columnWidth(column)) for column in range(4)),
        )
        self.settings.setValue(
            "levels",
            ",".join(level for level, action in self.level_actions.items() if action.isChecked()),
        )
        self.settings.setValue("device", self.device_combo.currentText().strip())
        self.settings.setValue("platform", self.platform)
        self.settings.setValue("ios_tool_path", self._tool_paths[PLATFORM_IOS])
        self.settings.setValue("search_history", self._search_history)
        self.settings.setValue("saved_queries", encode_saved(self._saved_queries))
        self.settings.sync()

    def _shutdown(self) -> None:
        """closeEvent 与 ⌘Q 共用的收尾：先落最后一屏，再停线程，最后写配置。"""
        if getattr(self, "_shutting_down", False):
            return
        self._shutting_down = True
        if self._adb_download_worker is not None:
            # 下载最长几分钟，退出时可能还没结束；先断开到窗口的槽再销毁窗口
            for signal in (
                self._adb_download_signals.progress,
                self._adb_download_signals.succeeded,
                self._adb_download_signals.failed,
            ):
                try:
                    signal.disconnect()
                except RuntimeError:
                    pass
        self.flush_pending()
        self._rate_timer.stop()
        self._device_timer.stop()
        self._pid_timer.stop()
        self._flush_timer.stop()
        self._row_timer.stop()
        self.stop_capture()
        if not self.thread_pool.waitForDone(4000):
            self.status_bar.showMessage("采集进程响应缓慢，已在后台退出。")
        self._save_settings()

    def _on_about_to_quit(self) -> None:
        """⌘Q / app.quit() 不触发 closeEvent，这里补做同样的收尾。"""
        self._shutdown()

    def _sync_tool_paths(self) -> None:
        """把输入框内容记到当前平台；iOS 同时同步采集工具路径。"""
        current = self.adb_edit.text().strip()
        if self.platform == PLATFORM_IOS:
            self._tool_paths[PLATFORM_IOS] = current
            self.ios_tools = self.ios_tools._replace(idevicesyslog=current)
        else:
            self._tool_paths[PLATFORM_ANDROID] = current

    def on_platform_changed(
        self, text: str, persist: bool = True, check_env: bool = True
    ) -> None:
        if persist and text == self.platform:
            # 重复点击已选平台时不要清空筛选条件
            self.platform_buttons[self.platform].setChecked(True)
            return
        if persist and self.capturing:
            QMessageBox.information(self, "提示", "请先停止当前采集，再切换平台。")
            self.platform_buttons[self.platform].setChecked(True)
            return

        # 切换前记住当前平台的路径，切回来时恢复用户的选择
        self._tool_paths[self.platform] = self.adb_edit.text().strip()
        self.platform = text if text in (PLATFORM_ANDROID, PLATFORM_IOS) else PLATFORM_ANDROID
        is_ios = self.platform == PLATFORM_IOS
        self.platform_buttons[self.platform].setChecked(True)

        self.tool_label.setText("idevicesyslog" if is_ios else "adb")
        self.tool_label.setToolTip(
            "iOS 采集工具 idevicesyslog" if is_ios else "Android 调试工具 adb"
        )
        self._app_token += 1
        self._resolve_token += 1
        self._app_worker = None
        self._resolver_worker = None
        self.model.reset_pid_maps()
        self.model.set_apps([])
        self._remember_query()
        self.model.set_query("")
        self.search_edit.clear()
        self._known_apps.clear()
        self._apps_device = ""
        self.app_button.set_apps([])
        self.app_button.clear_selection()
        self.app_button.setToolTip(
            "iOS：采集开始后按日志中的进程名自动填充"
            if is_ios
            else "按应用/进程过滤，可多选；不勾选即显示全部"
        )

        if is_ios:
            if not self._tool_paths[PLATFORM_IOS]:
                self._tool_paths[PLATFORM_IOS] = self.ios_tools.idevicesyslog
            self.ios_tools = self.ios_tools._replace(idevicesyslog=self._tool_paths[PLATFORM_IOS])
            self.adb_edit.setText(self._tool_paths[PLATFORM_IOS])
        else:
            if not self._tool_paths[PLATFORM_ANDROID]:
                self._tool_paths[PLATFORM_ANDROID] = find_adb()
            self.adb_edit.setText(self._tool_paths[PLATFORM_ANDROID])
        self.adb_edit.setCursorPosition(0)

        self.refresh_devices(silent=True)
        self.status_bar.showMessage(
            "iOS 模式下大字段常显示为 <private>，属于系统隐私策略。" if is_ios else "",
            6000,
        )
        if check_env:
            self._check_environment()

    def choose_tool(self) -> None:
        if self.platform == PLATFORM_IOS:
            path, _ = QFileDialog.getOpenFileName(
                self, "选择 idevicesyslog", "", "idevicesyslog (idevicesyslog idevicesyslog.exe);;所有文件 (*)"
            )
        else:
            path, _ = QFileDialog.getOpenFileName(self, "选择 adb", "", "adb (adb adb.exe);;所有文件 (*)")

        if path:
            self.adb_edit.setText(path)
            self.adb_edit.setCursorPosition(0)
            self._sync_tool_paths()
            self.refresh_devices(silent=True)
            self.resolve_packages()
            self.refresh_apps(force=True)

    def refresh_devices(self, silent: bool = False) -> None:
        # 探测设备可能阻塞数秒（尤其 iOS 需调用 xcrun），放到线程池执行
        if self._device_worker is not None:
            # 已在探测：记下这次请求，结束后补一次，避免切换平台后列表长期为空
            self._device_pending = silent if self._device_pending is None else (
                self._device_pending and silent
            )
            return

        self._sync_tool_paths()
        if self.platform == PLATFORM_IOS:
            ready = self.ios_tools.ready()
            self.ios_hint.setText("" if ready else "未检测到 libimobiledevice")
        else:
            self.ios_hint.setText("")

        self._device_silent = silent
        self._device_worker = DeviceListWorker(
            self.platform,
            self._tool_paths[PLATFORM_ANDROID],
            self.ios_tools,
            self._device_signals,
        )
        self.thread_pool.start(self._device_worker)

    @Slot(str, object)
    def on_devices_listed(self, platform: str, devices: object) -> None:
        silent = self._device_silent
        self._device_worker = None
        if platform == self.platform:
            self._apply_devices(platform, devices, silent)

        pending = self._device_pending
        self._device_pending = None
        if pending is not None:
            self.refresh_devices(silent=pending)

    def _apply_devices(self, platform: str, devices: object, silent: bool) -> None:
        current = self.device_combo.currentText().strip()
        self.device_combo.clear()

        if platform == PLATFORM_IOS:
            self.ios_devices = list(devices)
            labels = [device.label() for device in self.ios_devices]
            self.device_combo.addItems(labels)
            if current and current in labels:
                self.device_combo.setCurrentText(current)
            if silent or self.ios_devices:
                return
            if not self.ios_tools.ready():
                QMessageBox.warning(
                    self,
                    "缺少 iOS 工具",
                    "未检测到 idevicesyslog。\n\n"
                    "macOS：brew install libimobiledevice\n"
                    "Windows：安装 libimobiledevice 并加入 PATH\n"
                    "Linux：apt install libimobiledevice-utils",
                )
            else:
                QMessageBox.information(
                    self, "设备", "未发现 iOS 设备，请通过 USB 连接并在手机上点击“信任此电脑”。"
                )
            return

        self.ios_devices = []
        names = [str(name) for name in devices]
        self.device_combo.addItems(names)
        if current and current in names:
            self.device_combo.setCurrentText(current)
        if not names and not silent:
            QMessageBox.information(self, "设备", "未发现可用设备。请检查 adb 路径、USB 连接与授权状态。")
        self.refresh_apps()

    def start_capture(self) -> None:
        if self.capturing:
            return
        self._stop_requested = False
        self._last_error = ""
        # 开始采集时用户意图最明确：先把待生效的查询应用并记入历史
        self._commit_search()
        is_ios = self.platform == PLATFORM_IOS
        tool_path = self.adb_edit.text().strip()
        if not tool_path or not Path(tool_path).is_file():
            QMessageBox.warning(
                self,
                "工具不可用",
                "请先设置正确的 idevicesyslog 路径。" if is_ios else "请先设置正确的 adb 可执行文件路径。",
            )
            return

        device_text = self.device_combo.currentText().strip()
        if is_ios:
            udid = next(
                (d.udid for d in self.ios_devices if d.label() == device_text),
                device_text.split("(")[-1].rstrip(")") if "(" in device_text else "",
            )
            self.worker = IOSLogWorker(tool_path, udid, self._signals)
        else:
            self.worker = LogcatWorker(tool_path, device_text, self._signals)

        self.worker.reset()
        self.worker.batch_ready_connect(self.on_batch_ready)
        self.worker.error_connect(self.on_worker_error)
        self.worker.finished_connect(self.on_worker_finished)
        self.thread_pool.start(self.worker)

        self.capturing = True
        self.start_button.setEnabled(False)
        self.pause_button.setEnabled(True)
        self.pause_button.setText("暂停")
        self.stop_button.setEnabled(True)
        for button in self.platform_buttons.values():
            button.setEnabled(False)
        self.paused = False
        self._pending_entries = []
        self._stick_to_bottom = True
        self.received_count = 0
        self.rate_count = 0
        self.rate_started = time.monotonic()
        self._set_state("采集中", "#15803D")
        self.resolve_packages()
        self.refresh_apps(force=True)

    def toggle_pause(self) -> None:
        if self.worker is None:
            return
        self.paused = not self.paused
        self.worker.request_pause(self.paused)
        self.pause_button.setText("恢复" if self.paused else "暂停")
        if self.paused:
            self._set_state("已暂停", "#B45309")
        else:
            self._set_state("采集中", "#15803D")

    def stop_capture(self) -> None:
        if self.worker is None:
            return
        self.worker.request_stop()
        self._stop_requested = True
        self.pause_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self._set_state("正在停止", "#6B7280")

    @Slot(list)
    def on_batch_ready(self, entries: list) -> None:
        if not entries:
            return
        before = len(self._pending_entries)
        self._pending_entries.extend(entries)

        # 待处理量超过容量上限时丢弃最旧数据，防止界面跟不上时无界占用内存
        limit = self.model.capacity() + 5_000
        overflow = len(self._pending_entries) - limit
        if overflow > 0:
            del self._pending_entries[:overflow]
        # 速率只统计真正留在队列里的条目
        kept = len(self._pending_entries) - before
        self.received_count += kept
        self.rate_count += kept

        if not self._flush_timer.isActive():
            self._flush_timer.start()

    @Slot()
    def flush_pending(self) -> None:
        """把攒下的日志一次性写入模型，避免高频插入把界面拖死。"""
        entries = self._pending_entries
        if not entries:
            return
        self._pending_entries = []

        stick = self.auto_scroll_action.isChecked() and self._stick_to_bottom
        self._note_live_apps(entries)
        self._resolve_unknown_pids(entries)
        self.model.append_entries(entries)
        if stick:
            self.scroll_bottom()
        if self.table.wordWrap():
            self._schedule_row_adjust()
        self.update_status()

    @Slot(int)
    def on_table_scrolled(self, value: int) -> None:
        bar = self.table.verticalScrollBar()
        self._stick_to_bottom = value >= bar.maximum() - 2
        # 滚动停下后按需修正可视行高（自动换行或刚关闭换行时）
        self._schedule_row_adjust()

    def _schedule_row_adjust(self) -> None:
        if not self._row_timer.isActive():
            self._row_timer.start()

    def adjust_visible_rows(self) -> None:
        header = self.table.verticalHeader()
        count = self.model.rowCount()
        if count <= 0:
            return
        wrap = self.table.wordWrap()
        stick = self._stick_to_bottom and self.auto_scroll_action.isChecked()
        viewport = self.table.viewport()
        first = self.table.rowAt(0)
        if first < 0:
            first = 0
        last = self.table.rowAt(max(0, viewport.height() - 1))
        if last < 0:
            last = min(count - 1, first + 40)
        changed = False
        delegate = self.table.itemDelegate()
        width = self.table.columnWidth(_LogDelegate.MESSAGE_COLUMN) - 2 * _LogDelegate.PAD_X
        width = max(60, width)
        font = self.table.font()
        for row in range(max(0, first - 2), min(count, last + 3)):
            if wrap and isinstance(delegate, _LogDelegate):
                text = self.model.data(
                    self.model.index(row, _LogDelegate.MESSAGE_COLUMN), _ROLE_DISPLAY
                )
                height = max(self._row_height, delegate.height_for(str(text or ""), width, font))
            else:
                height = self._row_height
            if header.sectionSize(row) != height:
                header.resizeSection(row, height)
                changed = True
        # 行高变化会改变滚动范围，保持贴底时不脱离最新日志
        if changed and stick:
            bar = self.table.verticalScrollBar()
            bar.setValue(bar.maximum())

    @Slot(str)
    def on_worker_error(self, message: str) -> None:
        self._last_error = message.strip()
        self._set_state("iOS 错误" if self.platform == PLATFORM_IOS else "adb 错误", "#B91C1C")
        self.status_bar.showMessage(message.strip(), 6000)

    @Slot()
    def on_worker_finished(self) -> None:
        # 先把缓冲区内的日志落盘，避免最后一批丢失
        self.flush_pending()
        self.start_button.setEnabled(True)
        self.pause_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self.pause_button.setText("暂停")
        for button in self.platform_buttons.values():
            button.setEnabled(True)
        self.capturing = False
        # 断开本次采集的连接，避免下一次采集时重复投递历史信号
        try:
            self._signals.batch_ready.disconnect()
            self._signals.error.disconnect()
            self._signals.finished.disconnect()
        except (RuntimeError, TypeError):
            pass
        # 在主线程释放任务对象，避免其被工作线程回收
        self.worker = None
        self.paused = False
        if self._stop_requested:
            # 用户主动停止后回到空闲态，状态栏不再一直停在「已停止」
            self._set_state("未开始", "#6B7280")
            self.status_bar.showMessage("已停止采集，可点「开始采集」重新开始", 4000)
        elif self._last_error:
            self._set_state("已停止", "#B91C1C")
            self.status_bar.showMessage(f"采集已停止：{self._last_error}", 10000)
        else:
            self._set_state("已停止", "#6B7280")
            self.status_bar.showMessage("采集进程已退出，点「开始采集」可重新开始", 8000)
        self._stop_requested = False
        self.update_status()

    def clear_logs(self) -> None:
        self._flush_timer.stop()
        self._pending_entries = []
        self._stick_to_bottom = True
        self.model.clear()
        self.received_count = 0
        self.rate_count = 0
        self.rate_started = time.monotonic()
        self.update_status()

    def on_capacity_changed(self, value: int) -> None:
        self.model.set_capacity(value)
        self.update_status()

    def _set_all_levels(self, checked: bool) -> None:
        """级别菜单的「全选 / 取消全选」。"""
        for action in self.level_actions.values():
            action.setChecked(checked)
        self.apply_levels()
        if not checked:
            self.status_bar.showMessage("已取消全部级别，当前不显示任何日志", 4000)

    def _invert_levels(self) -> None:
        """级别菜单的「反选」。"""
        for action in self.level_actions.values():
            action.setChecked(not action.isChecked())
        self.apply_levels()

    def apply_levels(self) -> None:
        self.model.set_levels(
            level for level, action in self.level_actions.items() if action.isChecked()
        )
        self._update_level_button()
        if self.auto_scroll_action.isChecked():
            self.scroll_bottom()
        self.update_status()

    def apply_filters(self) -> None:
        error = self.model.set_query(self.search_edit.text())
        self._set_query_error(error)
        if self.auto_scroll_action.isChecked():
            self.scroll_bottom()
        self.update_status()

    def _commit_search(self) -> None:
        """回车 / 搜索框失焦：立即应用并记入历史（语法有误时不记录）。"""
        self._search_timer.stop()
        self.apply_filters()
        self._persist_last_query()
        if not self._query_error:
            self._remember_query()

    def _apply_history(self, text: str) -> None:
        self.search_edit.setText(text)
        self._search_timer.stop()
        self.apply_filters()
        self._persist_last_query()
        self._remember_query(text)

    def _persist_last_query(self) -> None:
        """记住当前查询文本（包括已清空），重启后原样恢复。"""
        text = self.search_edit.text().strip()
        if self.settings.value("search_last", "", str) == text:
            return
        self.settings.setValue("search_last", text)
        self.settings.sync()

    def _remember_query(self, text: str | None = None) -> None:
        """把查询放到历史最前，去重后最多保留 SEARCH_HISTORY_LIMIT 条。"""
        value = (self.search_edit.text() if text is None else text).strip()
        if not value:
            return
        lowered = value.lower()
        history = [item for item in self._search_history if item.lower() != lowered]
        history.insert(0, value)
        history = history[:SEARCH_HISTORY_LIMIT]
        if history == self._search_history:
            return
        self._search_history = history
        self._history_model.setStringList(history)
        self.settings.setValue("search_history", history)
        # 进程被强杀时 QSettings 可能来不及落盘，这里立即同步
        self.settings.sync()

    def _show_history_menu(self) -> None:
        """点搜索框最前面的三角：在输入框下方弹出历史列表。"""
        pos = self.search_edit.mapToGlobal(QPoint(0, self.search_edit.height() + 2))
        self.history_menu.popup(pos)

    def _fill_history_menu(self) -> None:
        menu = self.history_menu
        menu.clear()

        save_action = menu.addAction("★ 保存当前查询…")
        save_action.setEnabled(bool(self.search_edit.text().strip()))
        save_action.triggered.connect(self._save_current_query)

        if self._saved_queries:
            menu.addSeparator()
            header = menu.addAction("常用查询")
            header.setEnabled(False)
            for name, query in self._saved_queries:
                label = name if len(name) <= 30 else name[:29] + "…"
                action = menu.addAction(f"★ {label}")
                action.setToolTip(f"{name}\n{query}")
                action.triggered.connect(lambda _checked=False, value=query: self._apply_history(value))
            manage = menu.addAction("管理常用查询…")
            manage.triggered.connect(self._manage_saved_queries)

        menu.addSeparator()
        if not self._search_history:
            empty = menu.addAction("暂无历史查询")
            empty.setEnabled(False)
            return
        for text in self._search_history:
            label = text if len(text) <= 42 else text[:41] + "…"
            action = menu.addAction(label)
            action.setToolTip(text)
            action.triggered.connect(lambda _checked=False, value=text: self._apply_history(value))
        menu.addSeparator()
        clear_action = menu.addAction("清空历史")
        clear_action.triggered.connect(self._clear_history)

    def _save_current_query(self) -> None:
        """把当前查询命名后存成常用查询；同名（忽略大小写）会覆盖。"""
        query = self.search_edit.text().strip()
        if not query:
            return
        default = query if len(query) <= 30 else query[:30]
        name, accepted = QInputDialog.getText(self, "保存常用查询", "名称", text=default)
        if not accepted:
            return
        name = name.strip()
        if not name:
            return
        self._saved_queries = upsert_saved(self._saved_queries, name, query)
        self._persist_saved_queries()
        self.status_bar.showMessage(f"已保存常用查询：{name}", 4000)

    def _manage_saved_queries(self) -> None:
        if not self._saved_queries:
            return
        labels = [f"{name}  —  {query}" for name, query in self._saved_queries]
        choice, accepted = QInputDialog.getItem(
            self, "常用查询", "选择要删除的查询：", labels, 0, False
        )
        if not accepted or choice not in labels:
            return
        name, query = self._saved_queries[labels.index(choice)]
        if QMessageBox.question(self, "删除常用查询", f"删除「{name}」？\n\n{query}") != QMessageBox.Yes:
            return
        self._saved_queries = remove_saved(self._saved_queries, name)
        self._persist_saved_queries()
        self.status_bar.showMessage(f"已删除常用查询：{name}", 4000)

    def _persist_saved_queries(self) -> None:
        self.settings.setValue("saved_queries", encode_saved(self._saved_queries))
        self.settings.sync()

    def _clear_history(self) -> None:
        if not self._search_history:
            return
        self._search_history = []
        self._history_model.setStringList([])
        self.settings.setValue("search_history", [])
        self.settings.sync()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.search_edit:
            if event.type() == QEvent.KeyPress:
                # 下箭头在单行输入框里没有用途，改成弹出历史列表直接选择
                if (
                    event.key() == Qt.Key_Down
                    and self._search_history
                    and not self._search_completer.popup().isVisible()
                ):
                    self._search_completer.setCompletionPrefix(self.search_edit.text())
                    self._search_completer.complete()
                    return True
            elif event.type() == QEvent.FocusOut:
                # 失焦只记住「上次查询」，不写历史：否则边打边停会攒下一堆 lev、leve 这类半截词
                if self._search_timer.isActive():
                    self._search_timer.stop()
                    self.apply_filters()
                self._persist_last_query()
        return super().eventFilter(watched, event)

    def _set_query_error(self, message: str) -> None:
        """查询有语法/正则错误时把搜索框标红，并提示具体原因。"""
        if message == self._query_error:
            return
        self._query_error = message
        invalid = bool(message)
        self.search_edit.setProperty("invalid", invalid)
        self.search_edit.setToolTip(f"{message}\n\n{_SEARCH_TIP}" if invalid else _SEARCH_TIP)
        self.search_edit.style().unpolish(self.search_edit)
        self.search_edit.style().polish(self.search_edit)
        if invalid:
            self.status_bar.showMessage(f"查询语法有误：{message}", 6000)

    def on_apps_changed(self, apps: list) -> None:
        self.model.set_apps([str(app) for app in apps])
        self.clear_app_button.setVisible(bool(apps))
        if self.auto_scroll_action.isChecked():
            self.scroll_bottom()
        self.update_status()

    def clear_app_filter(self) -> None:
        """「✕」按钮：不打开弹窗直接清除应用筛选。"""
        self.app_button.clear_selection()
        self.clear_app_button.hide()

    def _check_environment(self) -> None:
        """打开后先检测当前平台依赖，缺失时让用户选择自动下载或手动指定。"""
        if (
            self._env_check_shown
            or os.environ.get("ILOGCAT_SKIP_ADB_DOWNLOAD")
            or not self.settings.value("env_check_enabled", True, bool)
            or self._adb_download_worker is not None
        ):
            return
        manager = EnvironmentManager(
            self.platform, current_path=self._tool_paths.get(self.platform, "")
        )
        missing = manager.missing()
        if not missing:
            return
        self._env_check_shown = True

        names = "、".join(status.label for status in missing)
        hints = "\n".join(dict.fromkeys(status.hint for status in missing))
        box = QMessageBox(self)
        box.setWindowTitle("环境检测")
        box.setText(
            f"当前未检测到：{names}。\n\n{hints}\n\n"
            "可以选择让本软件下载可自动补齐的依赖，或自己指定已有的工具路径。"
        )
        auto_button = (
            box.addButton("自动下载并配置", QMessageBox.AcceptRole)
            if any(status.downloadable for status in missing)
            else None
        )
        if auto_button is not None and self._adb_download_failed:
            # 本次会话已经下载失败，再点也没有效果，禁用避免假按钮
            auto_button.setEnabled(False)
        manual_button = box.addButton("手动指定路径", QMessageBox.ActionRole)
        box.addButton("稍后再说", QMessageBox.RejectRole)
        no_ask = QCheckBox("以后不再提示", box)
        box.setCheckBox(no_ask)
        box.exec()
        if no_ask.isChecked():
            self.settings.setValue("env_check_enabled", False)
            self.settings.sync()
        clicked = box.clickedButton()
        if clicked is auto_button:
            self._maybe_auto_download_adb()
        elif clicked is manual_button:
            self.choose_tool()

    def _maybe_auto_download_adb(self) -> None:
        """用户确认后，后台下载官方 Platform-Tools。"""
        if (
            self.platform != PLATFORM_ANDROID
            or self.capturing
            or self._adb_download_worker is not None
            or self._adb_download_failed
            or os.environ.get("ILOGCAT_SKIP_ADB_DOWNLOAD")
        ):
            return
        # 下载好的副本被删掉时要能重新下载，不能只看一次性布尔标记
        downloaded = self.settings.value("adb_downloaded_path", "", str)
        if downloaded and Path(downloaded).is_file():
            return
        tool = self.adb_edit.text().strip()
        if tool and Path(tool).is_file():
            return
        self._adb_download_worker = AdbDownloadWorker(self._adb_download_signals)
        self.status_bar.showMessage("未检测到 adb，正在从 Google 官方源下载…")
        self.thread_pool.start(self._adb_download_worker)

    @Slot(int, int)
    def on_adb_download_progress(self, done: int, total: int) -> None:
        if total > 0:
            self.status_bar.showMessage(f"正在下载 adb：{done * 100 // total}%")
        else:
            self.status_bar.showMessage("正在从 Google 官方源下载 adb，请稍候…")

    @Slot(str)
    def on_adb_download_succeeded(self, path: str) -> None:
        self._adb_download_worker = None
        self._tool_paths[PLATFORM_ANDROID] = path
        self.settings.setValue("adb_path", path)
        self.settings.setValue("adb_downloaded_path", path)
        self.settings.sync()
        if self.platform != PLATFORM_ANDROID:
            # 下载期间切到了 iOS：只记住结果，不能覆盖 iOS 工具路径
            return
        current = self.adb_edit.text().strip()
        if self.capturing and current and Path(current).is_file():
            # 采集已用当前路径启动，不能在半途把输入框换成另一个 adb
            self.status_bar.showMessage(f"adb 已自动下载（当前采集中，暂不切换）：{path}", 8000)
            return
        self.adb_edit.setText(path)
        self.adb_edit.setCursorPosition(0)
        self.status_bar.showMessage(f"adb 已自动下载：{path}", 8000)
        self.refresh_devices(silent=True)
        self.resolve_packages()
        self.refresh_apps(force=True)

    @Slot(str)
    def on_adb_download_failed(self, message: str) -> None:
        self._adb_download_worker = None
        self._adb_download_failed = True
        if self._adb_download_warned:
            return
        self._adb_download_warned = True
        QMessageBox.warning(
            self,
            "adb 自动下载失败",
            f"{message}\n\n可以点工具栏 adb 输入框旁的「浏览」手动选择，"
            "下次启动会自动重试。",
        )

    def refresh_apps(self, force: bool = False) -> None:
        """后台拉取 Android 已安装应用（iOS 依赖日志中出现的进程名）。"""
        if self.platform != PLATFORM_ANDROID:
            return
        serial = self.device_combo.currentText().strip()
        if not serial:
            return
        if self._apps_device and serial != self._apps_device:
            # 换设备后旧的应用筛选与 PID 归属都不再适用；在途结果也要作废
            self._app_token += 1
            self._resolve_token += 1
            self._app_worker = None
            self._resolver_worker = None
            self._known_apps.clear()
            self.app_button.set_apps([])
            self.app_button.clear_selection()
            self.model.reset_pid_maps()
            self._apps_device = ""
        if self._app_worker is not None:
            return
        adb_path = self._tool_paths[PLATFORM_ANDROID]
        if not adb_path or not Path(adb_path).is_file():
            return
        if not force and serial == self._apps_device:
            return
        self._app_token += 1
        self._apps_device = serial
        self._app_worker = AppListWorker(
            adb_path, serial, self._app_signals, token=self._app_token
        )
        self.thread_pool.start(self._app_worker)

    @Slot(int, object)
    def on_apps_listed(self, token: int, names: object) -> None:
        if token != self._app_token or self.platform != PLATFORM_ANDROID:
            # 旧设备/旧平台的列表迟到了，不能用它污染当前设备
            return
        self._app_worker = None
        self._known_apps.update(str(name) for name in names if name)
        self.app_button.set_apps(sorted(self._known_apps))

    def _note_live_apps(self, entries: list) -> None:
        """采集过程中自动发现进程名，让应用列表随日志增长。"""
        fresh = {entry.package for entry in entries if entry.package and entry.package not in self._known_apps}
        if not fresh:
            return
        self._known_apps.update(fresh)
        self.app_button.set_apps(sorted(self._known_apps))

    def resolve_packages(self) -> None:
        # 即使未选择应用也要解析，否则进程列只能显示 PID
        if self.platform == PLATFORM_IOS or self._resolver_worker is not None:
            # iOS 日志自带进程名；Android 侧同一时间只保留一个解析任务
            return
        adb_path = self.adb_edit.text().strip()
        if not adb_path or not Path(adb_path).is_file():
            return
        self._last_resolve = time.monotonic()
        self._resolve_token += 1
        self._resolver_worker = PackageResolver(
            adb_path,
            self.device_combo.currentText().strip(),
            ["all"],
            self._resolver_signals,
            token=self._resolve_token,
        )
        self.thread_pool.start(self._resolver_worker)

    def _resolve_unknown_pids(self, entries: list) -> None:
        """选中的应用重启后 PID 会变，看到陌生 PID 时尽快补一次映射。"""
        if not self.model.apps() or self._resolver_worker is not None:
            return
        if time.monotonic() - self._last_resolve < 3.0:
            return
        if any(entry.pid and not self.model.knows_pid(entry.pid) for entry in entries):
            self.resolve_packages()

    @Slot(int, object)
    def on_packages_resolved(self, token: int, pid_map: dict) -> None:
        if token != self._resolve_token or self.platform != PLATFORM_ANDROID:
            return
        self._resolver_worker = None
        normalized = {int(pid): str(name) for pid, name in pid_map.items()}
        if normalized != self.model.pid_map():
            self.model.set_pid_map(normalized)
            self.update_status()

    def on_wrap_changed(self, checked: bool) -> None:
        self.table.setWordWrap(checked)
        header = self.table.verticalHeader()
        # 始终使用 Interactive：ResizeToContents 会在每次插入数据时重算全部行高
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setMinimumSectionSize(max(16, self._row_height - 4))
        header.setDefaultSectionSize(self._row_height)
        self._adjust_visible_rows_now()
        self.table.viewport().update()

    def set_time_format(self, pattern: str) -> None:
        pattern = (pattern or "").strip() or DEFAULT_TIME_FORMAT
        self._time_format = pattern
        self.model.set_time_format(pattern)
        for preset, action in self.time_format_actions.items():
            action.setChecked(preset == pattern)
        self._fit_time_column()

    def _edit_time_format(self) -> None:
        pattern, ok = QInputDialog.getText(
            self,
            "时间格式",
            "可用标记：YYYY 年、MM 月、DD 日、HH 时、mm 分、ss 秒、SSSS 毫秒（4 位）",
            text=self._time_format,
        )
        pattern = pattern.strip()
        if not ok or not pattern or pattern == self._time_format:
            return
        if not has_time_tokens(pattern):
            QMessageBox.warning(
                self, "时间格式", "格式里至少要包含一个时间标记，例如 HH:mm:ss.SSSS。"
            )
            return
        self.set_time_format(pattern)

    def set_process_format(self, fmt: str) -> None:
        self._process_format = fmt
        self.model.set_process_format(fmt)
        for preset, action in self.process_format_actions.items():
            action.setChecked(preset == fmt)

    def set_column_visible(self, column: int, visible: bool) -> None:
        self.table.setColumnHidden(column, not visible)
        action = self.column_actions.get(column)
        if action is not None and action.isChecked() != visible:
            action.setChecked(visible)
        self._update_stretch_column()

    def _update_stretch_column(self) -> None:
        header = self.table.horizontalHeader()
        visible = [column for column in range(len(HEADERS)) if not self.table.isColumnHidden(column)]
        for column in range(len(HEADERS)):
            header.setSectionResizeMode(column, QHeaderView.Interactive)
        if visible:
            header.setSectionResizeMode(visible[-1], QHeaderView.Stretch)

    def set_font_size(self, size: int) -> None:
        size = max(8, min(24, int(size)))
        self._font_size = size
        font = _mono_font()
        font.setPointSize(size)
        self.table.setFont(font)
        self._row_height = max(18, QFontMetrics(font).height() + 6)
        header = self.table.verticalHeader()
        header.setDefaultSectionSize(self._row_height)
        header.setMinimumSectionSize(max(16, self._row_height - 4))
        delegate = self.table.itemDelegate()
        if isinstance(delegate, _LogDelegate):
            delegate.base_height = self._row_height
        for preset, action in self.font_actions.items():
            action.setChecked(preset == size)
        self._adjust_visible_rows_now()
        self._fit_time_column()
        self.table.viewport().update()

    def _fit_time_column(self) -> None:
        sample = format_timestamp("12-02 10:00:00.123456", self._time_format)
        width = QFontMetrics(self.table.font()).horizontalAdvance(sample) + 30
        self.table.setColumnWidth(0, width)

    def _adjust_visible_rows_now(self) -> None:
        self._row_timer.stop()
        self.adjust_visible_rows()

    def on_merge_changed(self, checked: bool) -> None:
        self.model.set_merge_multiline(checked)
        if self.wrap_action.isChecked():
            self._schedule_row_adjust()
        if self.auto_scroll_action.isChecked():
            self.scroll_bottom()
        self.update_status()

    def on_auto_scroll_changed(self, checked: bool) -> None:
        if checked:
            self._stick_to_bottom = True
            self.scroll_bottom()

    def scroll_top(self, select: bool = False) -> None:
        self.table.verticalScrollBar().setValue(0)
        self._stick_to_bottom = False
        if self.auto_scroll_action.isChecked():
            # 跳到首行意味着要查看历史，自动跟随就没有意义了
            self.auto_scroll_action.setChecked(False)
        if select and self.model.rowCount() > 0:
            self._select_row_guarded(0)

    def scroll_bottom(self, select: bool = False) -> None:
        bar = self.table.verticalScrollBar()
        bar.setValue(bar.maximum())
        self._stick_to_bottom = True
        row = self.model.rowCount() - 1
        if select and row >= 0:
            self._select_row_guarded(row)

    def _select_row_guarded(self, row: int) -> None:
        """程序内部选中行时不要触发「暂停自动滚动」。"""
        self._selection_guard = True
        try:
            self.table.selectRow(row)
        finally:
            self._selection_guard = False

    def _on_selection_changed(self, *_args) -> None:
        """用户点选/框选日志时停掉自动滚动，避免新日志把选中行顶走。"""
        if self._selection_guard:
            return
        if not self.table.selectionModel().hasSelection():
            return
        if not self.auto_scroll_action.isChecked():
            return
        self.auto_scroll_action.setChecked(False)
        self._stick_to_bottom = False
        self.status_bar.showMessage("已暂停自动滚动，点「自动滚动」可恢复跟随最新", 4000)

    def _focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def _show_table_menu(self, position) -> None:
        menu = self._table_menu(position)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _table_menu(self, position) -> QMenu:
        view = self.table
        index = view.indexAt(position)
        rows = {item.row() for item in view.selectionModel().selectedRows()}
        if index.isValid() and index.row() not in rows:
            # 右键点在选区之外：先选中该行，菜单里的操作才符合直觉
            self._select_row_guarded(index.row())
            rows = {index.row()}

        menu = QMenu(view)
        entry = self.model.entry_at(index.row()) if index.isValid() else None
        if entry is not None:
            column = index.column()
            name = HEADERS[column] if 0 <= column < len(HEADERS) else "单元格"
            cell = str(self.model.data(self.model.index(index.row(), column), Qt.DisplayRole) or "")
            copy_cell = menu.addAction(f"复制{name}")
            copy_cell.setEnabled(bool(cell))
            copy_cell.triggered.connect(lambda: self._copy_text(cell, f"已复制{name}"))
            copy_row = menu.addAction("复制当前行所有内容")
            copy_row.triggered.connect(
                lambda: self._copy_text(entry.format_line(), "已复制当前行")
            )
        if len(rows) > 1:
            copy_rows = menu.addAction(f"复制选中的 {len(rows)} 行")
            copy_rows.triggered.connect(self.copy_selection)
        menu.addSeparator()
        top_action = menu.addAction("跳到首行")
        top_action.triggered.connect(lambda: self.scroll_top(select=True))
        bottom_action = menu.addAction("跳到最新")
        bottom_action.triggered.connect(lambda: self.scroll_bottom(select=True))
        return menu

    def _copy_text(self, text: str, message: str) -> None:
        if not text:
            return
        QApplication.clipboard().setText(text)
        self.status_bar.showMessage(message, 3000)

    def copy_selection(self) -> None:
        rows = sorted({index.row() for index in self.table.selectionModel().selectedRows()})
        entries = [self.model.entry_at(row) for row in rows]
        text = "\n".join(entry.format_line() for entry in entries if entry is not None)
        self._copy_text(text, f"已复制 {len(rows)} 条日志")

    def update_rate(self) -> None:
        now = time.monotonic()
        elapsed = max(now - self.rate_started, 0.001)
        rate = int(self.rate_count / elapsed)
        self.status_rate.setText(f"速率 {rate:,} 条/秒")
        self.rate_count = 0
        self.rate_started = now

    def update_status(self) -> None:
        self.status_total.setText(f"总行数 {self.model.total_count():,}")
        self.status_visible.setText(f"显示 {self.model.visible_count():,}")
        self.status_size.setText(f"约 {_format_size(self.model.estimated_bytes())}")

    def _set_state(self, text: str, color: str) -> None:
        """状态栏左侧的采集状态：圆点 + 文案，颜色表示严重程度。"""
        self.status_state.setText(f"● {text}")
        self.status_state.setStyleSheet(f"color: {color};")

    def _update_level_button(self) -> None:
        checked = [level for level, action in self.level_actions.items() if action.isChecked()]
        total = len(self.level_actions)
        if not checked:
            text = "无"
        elif len(checked) == total:
            text = "全部"
        elif len(checked) == 1:
            text = checked[0]
        else:
            text = f"{len(checked)}/{total}"
        self.level_button.setText(f"级别：{text} ▾")
        self.level_button.setToolTip(f"已启用级别：{', '.join(checked) if checked else '无'}")

    def _update_capacity_action(self) -> None:
        self.capacity_action.setText(f"日志上限：{self._capacity:,} 条…")

    def edit_capacity(self) -> None:
        value, ok = QInputDialog.getInt(
            self,
            "日志上限",
            "保留最近多少条日志（超出后自动丢弃最旧的）：",
            self._capacity,
            1_000,
            2_000_000,
            10_000,
        )
        if not ok or int(value) == self._capacity:
            return
        self._capacity = int(value)
        self._capacity_explicit = True
        self._update_capacity_action()
        self.on_capacity_changed(self._capacity)

    def save_logs(self) -> None:
        if self._save_worker is not None:
            self.status_bar.showMessage("上一次保存尚未完成，请稍候。", 4000)
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存日志",
            f"logcat_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log",
            "日志文件 (*.log);;所有文件 (*)",
        )
        if not path:
            return
        if not Path(path).suffix:
            path = f"{path}.log"

        box = QMessageBox(self)
        box.setWindowTitle("保存范围")
        box.setText("请选择要保存的日志范围：")
        all_button = box.addButton("全部日志（默认）", QMessageBox.AcceptRole)
        box.addButton("当前筛选结果", QMessageBox.ActionRole)
        cancel_button = box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(all_button)
        box.exec()
        if box.clickedButton() is cancel_button:
            return

        entries = self.model.all_entries() if box.clickedButton() is all_button else self.model.visible_entries()
        self._save_worker = SaveWorker(entries, path, self._save_signals)
        self.save_button.setEnabled(False)
        self.thread_pool.start(self._save_worker)
        self.status_bar.showMessage(f"正在保存 {len(entries):,} 条日志...", 5000)

    @Slot(str)
    def on_save_succeeded(self, path: str) -> None:
        self._save_worker = None
        self.save_button.setEnabled(True)
        self.status_bar.showMessage(f"已保存：{path}", 8000)

    @Slot(str)
    def on_save_failed(self, message: str) -> None:
        self._save_worker = None
        self.save_button.setEnabled(True)
        QMessageBox.warning(self, "保存失败", message)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # 窗口变宽/变窄后换行高度会变化，重新按可视区修正行高
        if hasattr(self, "table") and self.table.wordWrap():
            self._schedule_row_adjust()

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)
