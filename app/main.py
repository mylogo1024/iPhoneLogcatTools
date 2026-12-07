from __future__ import annotations

import gc
import os
from pathlib import Path
import signal
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication

from . import __version__
from .ui.main_window import MainWindow


def _use_light_theme(app: QApplication) -> None:
    """固定浅色主题，不跟随系统深色模式。

    深色模式下系统调色板会把文字变白，而界面背景被样式表钉死成白色，
    结果就是「白底白字」；日志级别配色（红/橙/灰）也是按浅底挑的。
    这里换成 Fusion 样式 + 浅色调色板，复选框、滚动条、下拉框弹层等
    不受样式表控制的部件同样保持浅色。
    """
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor("#F4F5F7"))
    palette.setColor(QPalette.WindowText, QColor("#1F2937"))
    palette.setColor(QPalette.Base, QColor("#FFFFFF"))
    palette.setColor(QPalette.AlternateBase, QColor("#FAFBFC"))
    palette.setColor(QPalette.Text, QColor("#1F2937"))
    palette.setColor(QPalette.Button, QColor("#FFFFFF"))
    palette.setColor(QPalette.ButtonText, QColor("#1F2937"))
    palette.setColor(QPalette.BrightText, QColor("#B91C1C"))
    palette.setColor(QPalette.ToolTipBase, QColor("#FFFFFF"))
    palette.setColor(QPalette.ToolTipText, QColor("#1F2937"))
    palette.setColor(QPalette.Highlight, QColor("#DCE9FF"))
    palette.setColor(QPalette.HighlightedText, QColor("#111827"))
    palette.setColor(QPalette.PlaceholderText, QColor("#9CA3AF"))
    palette.setColor(QPalette.Link, QColor("#2F6FEB"))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, QColor("#A9B1BE"))
    app.setPalette(palette)


def _set_app_icon(app: QApplication) -> None:
    """设置窗口/Dock 图标；打包版从 _MEIPASS 取 assets/icon.png，源码运行取项目根。"""
    candidates = []
    if hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "assets" / "icon.png")
    candidates.append(Path(__file__).resolve().parent.parent / "assets" / "icon.png")
    for path in candidates:
        if path.is_file():
            app.setWindowIcon(QIcon(str(path)))
            return


def _tune_gc() -> None:
    """日志对象动辄十几万个，默认 GC 阈值会在滚屏时触发全量回收，造成周期性掉帧。

    实测 15 万行时把回收阈值调高后，滚动帧耗时的 p95 从 22ms 降到 17ms，
    最长帧从 90ms 降到 23ms；启动阶段已有对象冻结进永久代，不再被反复遍历。
    """
    gc.freeze()
    gc.set_threshold(50_000, 100, 100)


def _install_signal_handlers(app: QApplication, window: MainWindow) -> None:
    """让终端里的 Ctrl+C（SIGINT/SIGTERM）走正常关闭流程。

    直接退出会跳过 ``closeEvent``，导致设置不保存、采集进程残留；同时 Python 的
    默认处理会在 Qt 事件循环里打印一大段 KeyboardInterrupt 堆栈。这里改成关闭窗口，
    由窗口自己的关闭逻辑收尾；第二次 Ctrl+C 则强退。
    """
    requested = False

    def _request_quit(*_args: object) -> None:
        nonlocal requested
        if requested:
            app.exit(130)
            return
        requested = True
        window.close()

    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is not None:
            signal.signal(sig, _request_quit)

    # Qt 事件循环不会主动轮询 Python 信号，需要短周期定时器把控制权交回解释器。
    timer = QTimer(app)
    timer.setInterval(200)
    timer.timeout.connect(lambda: None)
    timer.start()
    app._signal_timer = timer  # 防止 Python 侧引用被回收后定时器失效


def main() -> int:
    if any(arg in ("--version", "-V") for arg in sys.argv[1:]):
        print(f"iPhoneLogcatTools {__version__}")
        return 0

    _tune_gc()
    app = QApplication(sys.argv)
    app.setApplicationName("iPhoneLogcatTools")
    app.setOrganizationName("iPhoneLogcatTools")
    app.setOrganizationDomain("local")
    _use_light_theme(app)
    _set_app_icon(app)

    if "--self-test" in sys.argv[1:]:
        # CI 冒烟测试：真实构造 QApplication + 主窗口，能发现打包漏插件等问题。
        # 不调用 close()，避免冒烟测试把默认配置写进用户（或 CI runner）的真实设置；
        # 也不在 CI 里下载 adb。
        os.environ["ILOGCAT_SKIP_ADB_DOWNLOAD"] = "1"
        # 顺带验证中文检索与正则可用（用于发现 stdlib 裁剪过度）
        from .core.log_entry import parse_logcat_line
        from .core.log_model import LogModel

        model = LogModel(capacity=8)
        model.append_entries(
            [parse_logcat_line("11-27 12:00:00.001 100 100 I Tag: 中文日志 crash", 0)]
        )
        if model.find("中文日志") < 0 or model.set_query("msg:/crash|missing/"):
            raise RuntimeError("self-test: 中文或正则检索失败")
        if model.rowCount() != 1:
            raise RuntimeError("self-test: 查询过滤结果异常")
        print("self-test: 检索 ok", flush=True)
        MainWindow()
        print("self-test ok", flush=True)
        return 0

    window = MainWindow()
    window.show()
    _install_signal_handlers(app, window)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
