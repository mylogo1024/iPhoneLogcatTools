"""当前平台的外部依赖检测与补齐入口。

设计原则：
- 能安全自动下载的（Android Platform-Tools）由本模块分发下载；
- 需要系统包管理器或编译的（libimobiledevice）只给出指引，不静默下载第三方二进制；
- 所有工具都允许用户在界面里手动指定路径。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable
import sys

from .adb import download_adb, find_adb
from .ios import find_ios_tools

PLATFORM_ANDROID = "Android"
PLATFORM_IOS = "iOS"


@dataclass(frozen=True)
class ToolStatus:
    name: str
    label: str
    path: str
    downloadable: bool
    hint: str


def _ios_install_hint() -> str:
    if sys.platform == "darwin":
        return "macOS：brew install libimobiledevice"
    if sys.platform == "win32":
        return (
            "Windows：安装 libimobiledevice 的 Windows 构建，"
            "并在界面里手动指定 idevicesyslog.exe 路径。"
        )
    return "Linux：sudo apt install libimobiledevice-utils（或发行版对应包名）"


class EnvironmentManager:
    """按平台给出依赖状态、安装指引和自动下载能力。"""

    def __init__(self, platform: str, current_path: str = "") -> None:
        self.platform = platform
        self.current_path = current_path

    def statuses(self) -> list[ToolStatus]:
        if self.platform == PLATFORM_ANDROID:
            # 用户在界面里手动指定过的路径优先级最高，不能每次启动都误判为缺失
            path = self.current_path or find_adb()
            return [
                ToolStatus(
                    name="adb",
                    label="adb",
                    path=path,
                    downloadable=True,
                    hint=self.install_hint("adb"),
                )
            ]

        tools = find_ios_tools()
        hint = _ios_install_hint()
        syslog = self.current_path or tools.idevicesyslog
        return [
            ToolStatus("idevicesyslog", "idevicesyslog", syslog, False, hint),
            ToolStatus("idevice_id", "idevice_id", tools.idevice_id, False, hint),
            ToolStatus("ideviceinfo", "ideviceinfo", tools.ideviceinfo, False, hint),
        ]

    def missing(self) -> list[ToolStatus]:
        return [status for status in self.statuses() if not status.path]

    def install_hint(self, name: str) -> str:
        if name == "adb":
            if sys.platform == "darwin":
                return "macOS：brew install android-platform-tools，或让本软件自动下载。"
            if sys.platform == "win32":
                return "Windows：安装 Android SDK Platform-Tools，或让本软件自动下载。"
            return "Linux：sudo apt install adb，或让本软件自动下载。"
        return _ios_install_hint()

    def download(self, name: str, progress: Callable[[int, int], None] | None = None) -> str:
        """下载可自动补齐的工具；不支持的工具抛错并带上安装指引。"""
        if name == "adb" and self.platform == PLATFORM_ANDROID:
            return download_adb(progress)
        raise RuntimeError(f"{name} 暂不支持自动下载。{self.install_hint(name)}")
