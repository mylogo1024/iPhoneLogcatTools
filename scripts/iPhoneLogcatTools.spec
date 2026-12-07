# -*- mode: python ; coding: utf-8 -*-
"""iPhoneLogcatTools 的 PyInstaller 打包配置。

相比命令行打包，spec 能精确剔除用不到的 Qt 组件：
- QtQml/QtQuick/QtPdf/QtSvg/QtOpenGL/QtNetwork 等 framework 与对应 PySide6 绑定
- Qt 多语言 translations（6.9MB，只用中文界面，不需要）
- tls / networkinformation 等插件与大部分 imageformats（PNG 由 QtGui 内建支持）

QtGui 实际链接依赖 QtDBus，因此 QtDBus 必须保留，否则会启动崩溃。
"""
from pathlib import Path
import sys

ROOT = Path(SPECPATH).resolve().parent
ENTRY = ROOT / "scripts" / "pyinstaller_entry.py"
NAME = "iPhoneLogcatTools"
BUNDLE_ID = "local.iphonelogcattools"
ICON = ROOT / "assets" / ("icon.icns" if sys.platform == "darwin" else "icon.ico")

# Python 模块级排除：这些 PySide6 子模块项目里完全没用到
EXCLUDES = [
    # 纯本地日志工具，不联网，用不到 ssl / decimal / lzma
    "ssl",
    "decimal",
    "lzma",
    "unicodedata",
    "_codecs_cn",
    "_codecs_jp",
    "_codecs_kr",
    "_codecs_hk",
    "_codecs_tw",
    # hashlib 有纯 Python 后端（3.9 / 3.12 / 3.14 均可回退），去掉 OpenSSL 依赖可省 4.7MB；
    # adb 下载走系统 curl，因此打包版不需要 ssl / hashlib 的 OpenSSL 后端
    "_hashlib",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtNetwork",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel",
    "PySide6.Qt3DCore",
    "PySide6.QtBluetooth",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtVirtualKeyboard",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtSpatialAudio",
    "PySide6.QtTextToSpeech",
    "PySide6.QtRemoteObjects",
    "PySide6.QtNfc",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtUiTools",
    "PySide6.QtPrintSupport",
]

# 需要删除的 Qt framework（按 otool -L 确认均未被 QtCore/Gui/Widgets 依赖）
DROP_FRAMEWORKS = (
    "QtQml",
    "QtQuick",
    "QtQmlModels",
    "QtQmlMeta",
    "QtQmlWorkerScript",
    "QtVirtualKeyboard",
    "QtVirtualKeyboardQml",
    "QtPdf",
    "QtSvg",
    "QtOpenGL",
    "QtNetwork",
    "QtQuickWidgets",
    "QtWebEngine",
    "QtWebChannel",
    "Qt3D",
    "QtMultimedia",
    "QtPositioning",
    "QtSensors",
    "QtSerialPort",
    "QtSql",
    "QtCharts",
    "QtDataVisualization",
    "QtScxml",
    "QtSpatialAudio",
    "QtTextToSpeech",
    "QtRemoteObjects",
    "QtNfc",
)

# 插件：tls / networkinformation 随 QtNetwork 一起不需要；imageformats 只保留图标读取
DROP_PLUGIN_MARKERS = (
    "plugins/tls",
    "plugins/networkinformation",
    "libqpdf",
    "libqsvg",
    "libqwebp",
    "libqtiff",
    "libqgif",
    "libqjpeg",
    "libqtga",
    "libqwbmp",
    "libqmacheif",
    "libqmacjp2",
)


# 各平台只需要原生平台插件 + 离屏插件（CI 冒烟测试用），其他平台的一律不带
_PLATFORM_PLUGINS = {
    "darwin": {"libqcocoa.dylib", "libqoffscreen.dylib"},
    "win32": {"qwindows.dll", "qoffscreen.dll"},
    "linux": {"libqxcb.so", "libqoffscreen.so"},
}


def _should_drop(path: str) -> bool:
    """根据路径判断该二进制/数据文件是否应当剔除。"""
    normalized = path.replace("\\", "/")
    if "/plugins/" in normalized:
        name = normalized.rsplit("/", 1)[-1].lower()
        if "/platforms/" in normalized:
            # 编译机只收集本平台插件，这里再排除用不到的 minimal/wayland/android 等
            return name not in _PLATFORM_PLUGINS.get(sys.platform, set())
        # 虚拟键盘、触摸、系统风格、图片格式：界面用 Fusion + PNG，全部不需要
        for marker in ("platforminputcontexts/", "generic/", "styles/", "imageformats/"):
            if f"/plugins/{marker}" in normalized or normalized.startswith(marker):
                return True
    for name in DROP_FRAMEWORKS:
        if f"{name}.framework" in normalized:
            return True
    for marker in DROP_PLUGIN_MARKERS:
        if marker in normalized:
            return True
    # Qt 多语言翻译文件，中文界面用不到
    if "/Qt/translations/" in normalized:
        return True
    # 不联网、adb 下载走系统 curl，openssl 两个动态库都可以去掉
    if "libssl" in normalized or "libcrypto" in normalized:
        return True
    # 项目不使用 zstandard，libzstd 也未被任何打包二进制链接
    if "libzstd" in normalized:
        return True
    return False


a = Analysis(
    [str(ENTRY)],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[(str(ROOT / "assets" / "icon.png"), "assets")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)

# 剔除 Analysis 收集进来的多余 Qt 二进制与数据
a.binaries = [item for item in a.binaries if not _should_drop(item[0])]
a.datas = [item for item in a.datas if not _should_drop(item[0])]

pyz = PYZ(a.pure, a.zipped_data)

# macOS 保留 .app（Dock 图标需要）；Windows/Linux 打成单文件，不产生额外目录
onefile = sys.platform != "darwin"

# Windows 上不能开 strip：PyInstaller 会去调用 PATH 里的 MSYS strip 处理 pe 文件
# （连 api-ms-win-crt-* 这类转发桩 DLL 和 Qt 的 .pyd 都会被改写），产物加载失败后
# 窗口版程序会弹原生错误框，进程既不退出也不输出，CI 冒烟测试因此挂死。
STRIP = sys.platform != "win32"

exe_kwargs = dict(
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=STRIP,
    upx=False,
    console=False,
    # Windows 的 EXE 图标；macOS 由下面的 BUNDLE 写入 .icns
    icon=str(ICON) if sys.platform == "win32" else None,
    # Windows 下异常不要弹模态错误框，否则 CI 会一直卡住
    disable_windowed_traceback=True,
)

if onefile:
    exe = EXE(
        pyz, a.scripts, a.binaries, a.zipfiles, a.datas, [],
        exclude_binaries=False, **exe_kwargs
    )
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, **exe_kwargs)
    coll = COLLECT(
        exe,
        a.binaries,
        a.zipfiles,
        a.datas,
        strip=STRIP,
        upx=False,
        name=NAME,
    )

if sys.platform == "darwin" and not onefile:
    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=str(ICON),
        bundle_identifier=BUNDLE_ID,
        info_plist={
            # 固定浅色外观，替代之前的 plutil 后处理
            "NSRequiresAquaSystemAppearance": True,
            "CFBundleName": NAME,
            "CFBundleDisplayName": NAME,
        },
    )
