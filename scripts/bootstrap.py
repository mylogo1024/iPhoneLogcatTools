#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]
VENV_DIR = ROOT / ".venv"


def venv_python() -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def ensure_environment() -> Path:
    if not VENV_DIR.exists():
        print(f"[setup] 创建虚拟环境：{VENV_DIR}")
        venv.create(VENV_DIR, with_pip=True, system_site_packages=True)

    python = venv_python()
    probe = subprocess.run(
        [str(python), "-c", "import PySide6"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if probe.returncode != 0:
        print("[setup] 安装依赖 PySide6 ...")
        subprocess.check_call([str(python), "-m", "pip", "install", "--upgrade", "pip"])
        subprocess.check_call(
            [str(python), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")]
        )
    return python


def check_device_tools(install: bool = False) -> None:
    sys.path.insert(0, str(ROOT))
    from app.core.adb import find_adb
    from app.core.ios import find_ios_tools

    adb = find_adb()
    print(f"[check] adb            : {adb or '未检测到（Android 采集不可用）'}")

    ios = find_ios_tools()
    print(f"[check] idevicesyslog  : {ios.idevicesyslog or '未检测到（iOS 采集不可用）'}")
    print(f"[check] idevice_id     : {ios.idevice_id or '未检测到'}")
    print(f"[check] ideviceinfo    : {ios.ideviceinfo or '未检测到'}")

    if ios.ready():
        return

    hint = {
        "darwin": "brew install libimobiledevice",
        "win32": "下载 libimobiledevice Windows 版并加入 PATH",
    }.get(sys.platform, "sudo apt install libimobiledevice-utils")
    print(f"[setup] 如需抓取 iPhone 日志，请安装 libimobiledevice：{hint}")

    if not install:
        return

    if sys.platform == "darwin" and shutil.which("brew"):
        print("[setup] 正在通过 Homebrew 安装 libimobiledevice ...")
        subprocess.call(["brew", "install", "libimobiledevice"])


def main() -> int:
    parser = argparse.ArgumentParser(description="iPhoneLogcatTools 环境自检与启动器")
    parser.add_argument("--install-only", action="store_true", help="只创建环境并安装依赖")
    parser.add_argument("--install-ios-tools", action="store_true", help="尝试自动安装 libimobiledevice（macOS/Homebrew）")
    args = parser.parse_args()

    python = ensure_environment()
    check_device_tools(install=args.install_ios_tools)
    if args.install_only:
        print("[setup] 环境已就绪。")
        return 0

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    process = subprocess.Popen([str(python), "-m", "app"], cwd=ROOT, env=env)
    try:
        return process.wait()
    except KeyboardInterrupt:
        # Ctrl+C 同时发给了前台进程组的子进程，它会自己保存设置再退出；
        # 这里等它收尾，避免父进程再抛一次 KeyboardInterrupt 堆栈。
        try:
            return process.wait(timeout=10)
        except KeyboardInterrupt:
            pass
        except subprocess.TimeoutExpired:
            process.terminate()
        try:
            return process.wait(timeout=5)
        except (KeyboardInterrupt, subprocess.TimeoutExpired):
            process.kill()
            return process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
