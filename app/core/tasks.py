from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

from .adb import (
    download_adb,
    list_devices,
    list_packages,
    looks_like_process,
    resolve_packages,
)
from .ios import IOSTools, list_ios_devices
from .log_entry import LogEntry


class SaveSignals(QObject):
    succeeded = Signal(str)
    failed = Signal(str)


class SaveWorker(QRunnable):
    """在后台线程写出日志文件。

    信号对象必须由主线程传入并持有（见 MainWindow.save_logs）：
    Shiboken 在工作线程销毁 QObject 包装器会访问已释放内存。
    """

    def __init__(self, entries: list[LogEntry], path: str, signals: SaveSignals | None = None) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.signals = signals or SaveSignals()
        self._entries = entries
        self._path = path

    @Slot()
    def run(self) -> None:
        try:
            target = Path(self._path)
            if target.parent and not target.parent.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8", newline="") as handle:
                for entry in self._entries:
                    handle.write(entry.format_line())
                    handle.write("\n")
        except OSError as exc:
            self.signals.failed.emit(str(exc))
            return
        self.signals.succeeded.emit(str(self._path))


class PackageSignals(QObject):
    # token 用于丢弃设备/平台切换前发出的旧结果
    resolved = Signal(int, object)


class PackageResolver(QRunnable):
    """后台执行 adb shell ps，解析 PID -> 进程名。"""

    def __init__(
        self,
        adb_path: str,
        serial: str,
        packages: list[str],
        signals: PackageSignals | None = None,
        token: int = 0,
    ) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.signals = signals or PackageSignals()
        self._adb_path = adb_path
        self._serial = serial
        self._packages = packages
        self._token = token

    @Slot()
    def run(self) -> None:
        result = resolve_packages(self._adb_path, self._serial, self._packages)
        self.signals.resolved.emit(self._token, result)


class AppListSignals(QObject):
    listed = Signal(int, object)


class AppListWorker(QRunnable):
    """后台列出可筛选的应用：优先使用已安装包名，取不到时退回运行进程名。"""

    def __init__(
        self,
        adb_path: str,
        serial: str,
        signals: AppListSignals | None = None,
        token: int = 0,
    ) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.signals = signals or AppListSignals()
        self._adb_path = adb_path
        self._serial = serial
        self._token = token

    @Slot()
    def run(self) -> None:
        names = list_packages(self._adb_path, self._serial)
        if not names:
            processes = resolve_packages(self._adb_path, self._serial, ["all"]).values()
            names = [name for name in processes if looks_like_process(name)]
        self.signals.listed.emit(self._token, sorted(set(names)))


class AdbDownloadSignals(QObject):
    progress = Signal(int, int)
    succeeded = Signal(str)
    failed = Signal(str)


class AdbDownloadWorker(QRunnable):
    """首次启动时在后台下载官方 adb，不阻塞界面。"""

    def __init__(self, signals: AdbDownloadSignals | None = None) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.signals = signals or AdbDownloadSignals()

    @Slot()
    def run(self) -> None:
        try:
            path = download_adb(
                lambda done, total: self.signals.progress.emit(done, total)
            )
        except Exception as exc:
            self.signals.failed.emit(str(exc))
            return
        self.signals.succeeded.emit(path)


class DeviceListSignals(QObject):
    listed = Signal(str, object)


class DeviceListWorker(QRunnable):
    """后台探测设备，避免 adb / idevice_id / xcrun 阻塞界面。"""

    def __init__(
        self,
        platform: str,
        adb_path: str,
        ios_tools: IOSTools,
        signals: DeviceListSignals | None = None,
    ) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.signals = signals or DeviceListSignals()
        self._platform = platform
        self._adb_path = adb_path
        self._ios_tools = ios_tools

    @Slot()
    def run(self) -> None:
        if self._platform == "iOS":
            devices: object = list_ios_devices(self._ios_tools)
        else:
            devices = list_devices(self._adb_path)
        self.signals.listed.emit(self._platform, devices)
