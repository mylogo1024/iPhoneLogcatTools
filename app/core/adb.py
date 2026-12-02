from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Iterable


def _run(args: list[str], timeout: int = 8) -> subprocess.CompletedProcess[str]:
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "errors": "replace",
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(args, **kwargs)


def find_adb() -> str:
    explicit = os.environ.get("ADB_PATH", "").strip()
    if explicit and Path(explicit).is_file():
        return str(Path(explicit).resolve())

    on_path = shutil.which("adb")
    if on_path:
        return str(Path(on_path).resolve())

    candidates: list[Path] = []
    for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(key, "").strip()
        if root:
            candidates.append(Path(root) / "platform-tools" / "adb")

    home = Path.home()
    if sys.platform == "darwin":
        candidates.append(home / "Library" / "Android" / "sdk" / "platform-tools" / "adb")
    elif os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            candidates.append(Path(local) / "Android" / "Sdk" / "platform-tools" / "adb.exe")
    else:
        candidates.append(home / "Android" / "Sdk" / "platform-tools" / "adb")

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    return ""


def list_devices(adb_path: str) -> list[str]:
    if not adb_path or not Path(adb_path).is_file():
        return []
    try:
        result = _run([adb_path, "devices"], timeout=6)
    except (OSError, subprocess.SubprocessError):
        return []

    devices: list[str] = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    return devices


PROCESS_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:@\-]*$")


def looks_like_process(name: str) -> bool:
    """过滤 ps 里的内核线程与被截断的异常进程名，只保留可读的进程名。"""
    base = name.split(":", 1)[0].strip()
    return bool(PROCESS_NAME_RE.match(base))


def parse_pm_packages(output: str) -> list[str]:
    """解析 `pm list packages` 输出为包名列表。"""
    names: list[str] = []
    for line in output.splitlines():
        line = line.strip()
        if not line.startswith("package:"):
            continue
        name = line.split(":", 1)[1].strip()
        if name:
            names.append(name)
    return sorted(set(names))


def list_packages(adb_path: str, serial: str) -> list[str]:
    """列出设备上已安装应用的包名。"""
    return parse_pm_packages(_shell(adb_path, serial, ["pm", "list", "packages"], timeout=15))


def _shell(adb_path: str, serial: str, args: list[str], timeout: int = 8) -> str:
    command = [adb_path]
    if serial:
        command.extend(["-s", serial])
    command.extend(["shell", *args])
    try:
        result = _run(command, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout or ""


def parse_ps_output(output: str) -> dict[int, str]:
    """解析 ps 输出为 PID -> 进程名。

    兼容三种常见格式：
    - `ps -A -o PID,COMM`：PID COMM
    - `ps -A`：USER PID PPID VSZ RSS WCHAN ADDR S NAME
    - `ps -A -o PID,ARGS`：PID 后接完整命令行，取 argv[0]
    """
    names: dict[int, str] = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        if parts[0].isdigit():
            pid = int(parts[0])
            name = " ".join(parts[1:])
        elif len(parts) >= 2 and parts[1].isdigit():
            # ps -A 的 PID 位于第二列，进程名在末尾（中间是 VSZ/RSS/WCHAN/ADDR/S 等列）
            pid = int(parts[1])
            name = parts[-1]
        else:
            continue

        name = name.strip()
        if not name:
            continue
        # 完整命令行时仅取可执行文件部分
        name = name.split()[0]
        names[pid] = name
    return names


def resolve_packages(
    adb_path: str, serial: str, packages: Iterable[str]
) -> dict[int, str]:
    needles = [value.strip().lower() for value in packages if value.strip()]
    if not adb_path or not needles:
        return {}

    # 优先使用 ps -A（进程名完整），仅在其不可用时退化到 PID,COMM（部分机型会截断进程名）
    names: dict[int, str] = {}
    for args in (["ps", "-A"], ["ps", "-A", "-o", "PID,NAME"], ["ps", "-A", "-o", "PID,COMM"]):
        names = parse_ps_output(_shell(adb_path, serial, args))
        if names:
            break

    if not names:
        return {}

    if "all" in needles:
        return names

    # 返回全部进程映射，包名列对所有行都可见；筛选由模型统一处理
    return names
