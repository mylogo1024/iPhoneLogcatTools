#!/usr/bin/env python3
"""使用 PyInstaller 在本地打包可执行程序。

用法：
    python3 scripts/build.py

打包细节（图标、Qt 组件裁剪、浅色外观等）都在 scripts/iPhoneLogcatTools.spec 里。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "scripts" / "iPhoneLogcatTools.spec"
APP_NAME = "iPhoneLogcatTools"


def executable_path(dist: Path, name: str) -> Path:
    if sys.platform == "darwin":
        return dist / f"{name}.app" / "Contents" / "MacOS" / name
    # Windows / Linux 是单文件产物，不再有 dist/<name>/ 目录
    if sys.platform == "win32":
        return dist / f"{name}.exe"
    return dist / name


def _enable_utf8_output() -> None:
    """Windows 控制台默认 cp1252，打印中文会抛 UnicodeEncodeError 并让打包以失败退出。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def main() -> int:
    _enable_utf8_output()
    parser = argparse.ArgumentParser(description="打包 iPhoneLogcatTools 可执行程序")
    parser.add_argument("--dist", default=str(ROOT / "dist"), help="产物输出目录")
    parser.add_argument("--work", default=str(ROOT / "build"), help="中间文件目录")
    args = parser.parse_args()

    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print(
            "未安装 PyInstaller，请先执行：\n"
            f"  {sys.executable} -m pip install -r requirements-build.txt",
            file=sys.stderr,
        )
        return 1

    dist = Path(args.dist).resolve()
    work = Path(args.work).resolve()

    if not SPEC.is_file():
        print(
            f"[build] 未找到打包配置：{SPEC}\n"
            "       请确认 scripts/iPhoneLogcatTools.spec 已随仓库一起提交。",
            file=sys.stderr,
        )
        return 1

    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(dist),
        "--workpath",
        str(work),
        str(SPEC),
    ]

    print("[build] " + " ".join(command))
    try:
        subprocess.run(command, cwd=ROOT, check=True)
    except subprocess.CalledProcessError as exc:
        print(f"[build] 打包失败，退出码 {exc.returncode}", file=sys.stderr)
        return exc.returncode or 1

    target = executable_path(dist, APP_NAME)
    if not target.is_file():
        print(f"[build] 未找到预期产物：{target}", file=sys.stderr)
        return 1

    bundle = dist / f"{APP_NAME}.app" if sys.platform == "darwin" else target
    if sys.platform == "darwin":
        # spec 剔除了未使用的 Qt framework，但 PyInstaller 仍留下指向它们的符号链接
        resources = bundle / "Contents" / "Resources"
        removed = 0
        for link in resources.iterdir():
            if link.is_symlink() and not link.exists():
                link.unlink()
                removed += 1
        if removed:
            print(f"[build] 清理失效框架链接：{removed} 个")
    # 跳过符号链接，避免 Qt framework 的 Versions/Current 等被重复计入
    total = (
        bundle.stat().st_size
        if bundle.is_file()
        else sum(
            path.stat().st_size
            for path in bundle.rglob("*")
            if path.is_file() and not path.is_symlink()
        )
    )
    print(f"[build] 完成：{target}")
    print(f"[build] 可执行文件：{target.stat().st_size / 1024 / 1024:.1f} MB")
    print(f"[build] 整体包体积：{total / 1024 / 1024:.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
