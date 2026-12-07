from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Callable, Iterable
import urllib.request
import zipfile


def _run(args: list[str], timeout: int = 8) -> subprocess.CompletedProcess[str]:
    """运行命令并收集输出。

    不能用 ``subprocess.run(stdout=PIPE)``：Windows 上第一次调用 adb 会拉起常驻的
    adb server，它继承了管道写端；一旦命令超时，CPython 的 run() 会在 kill() 之后
    再调用一次不带超时的 communicate()，于是永久阻塞（CI 上表现为冒烟测试挂死）。
    这里改用临时文件收集输出，即使句柄被子进程继承也不会阻塞等待。
    """
    flags: dict = {"stdin": subprocess.DEVNULL}
    if os.name == "nt":
        flags["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(args, stdout=out, stderr=err, **flags)
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        out.seek(0)
        err.seek(0)
        # 固定 UTF-8：打包裁剪掉了 CJK codecs，中文 Windows 的 cp936 会解码失败
        stdout = out.read().decode("utf-8", "replace")
        stderr = err.read().decode("utf-8", "replace")
    if timed_out:
        raise subprocess.TimeoutExpired(args, timeout, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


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
    managed = managed_adb_path()
    return managed if managed else ""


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


# 官方 Platform-Tools 压缩包，按当前操作系统选择
_ADB_ARCHIVES = {
    "darwin": "platform-tools-latest-darwin.zip",
    "win32": "platform-tools-latest-windows.zip",
    "linux": "platform-tools-latest-linux.zip",
}


def managed_adb_dir() -> Path:
    """工具自己管理的 adb 存放目录，不写进程序安装目录。"""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "iPhoneLogcatTools" / "adb"


def managed_adb_path() -> str:
    executable = "adb.exe" if os.name == "nt" else "adb"
    path = managed_adb_dir() / executable
    if not path.is_file():
        return ""
    # 校验失败的残留文件不能当成可用工具，否则下次启动永远不会重试
    try:
        result = _run([str(path), "version"], timeout=4)
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0 or "Android Debug Bridge" not in (
        result.stdout + result.stderr
    ):
        return ""
    return str(path)


def _fetch_archive(url: str, target: Path, progress: Callable[[int, int], None] | None) -> None:
    """优先用系统 curl：打包版为了体积不含 ssl 模块，urllib 的 HTTPS 会失效。"""
    curl = shutil.which("curl")
    if curl:
        if progress:
            progress(0, 0)
        kwargs: dict = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 240,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        result = subprocess.run(
            [
                curl, "-fL", "--silent", "--show-error",
                "--retry", "2", "--connect-timeout", "15", "--max-time", "180",
                "-o", str(target), url,
            ],
            **kwargs,
        )
        if result.returncode != 0:
            raise RuntimeError(f"下载失败：{(result.stderr or '').strip()[:200]}")
        if not target.is_file() or not target.stat().st_size:
            raise RuntimeError("下载到的内容为空，请检查网络后重试。")
        if progress:
            size = target.stat().st_size
            progress(size, size)
        return

    # 源码运行时没有 curl 的兜底路径
    with urllib.request.urlopen(url, timeout=30) as response, target.open("wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        received = 0
        while True:
            chunk = response.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            received += len(chunk)
            if progress:
                progress(received, total)
        if not received:
            raise RuntimeError("下载到的内容为空，请检查网络后重试。")


def download_adb(progress: Callable[[int, int], None] | None = None) -> str:
    """从 Google 官方源下载平台对应的 adb，校验后返回可执行文件路径。"""
    archive = _ADB_ARCHIVES.get(sys.platform)
    if not archive:
        raise RuntimeError(f"当前平台不支持自动下载 adb：{sys.platform}")

    executable = "adb.exe" if os.name == "nt" else "adb"
    members = [f"platform-tools/{executable}"]
    if os.name == "nt":
        # Windows 版 adb.exe 依赖同目录下的这两个 DLL
        members += ["platform-tools/AdbWinApi.dll", "platform-tools/AdbWinUsbApi.dll"]

    target_dir = managed_adb_dir()
    url = f"https://dl.google.com/android/repository/{archive}"
    with tempfile.TemporaryDirectory(prefix="ilogcat-adb-") as tmp:
        archive_path = Path(tmp) / archive
        stage = Path(tmp) / "stage"
        stage.mkdir()
        _fetch_archive(url, archive_path, progress)
        try:
            with zipfile.ZipFile(archive_path) as bundle:
                names = set(bundle.namelist())
                missing = [name for name in members if name not in names]
                if missing:
                    raise RuntimeError("官方压缩包缺少文件：" + ", ".join(missing))
                for member in members:
                    (stage / Path(member).name).write_bytes(bundle.read(member))
        except zipfile.BadZipFile as exc:
            raise RuntimeError("下载的内容不是有效的压缩包，请检查网络后重试。") from exc

        # 先在临时目录校验，通过后才落到受管目录；失败不留残余文件
        staged = stage / executable
        if os.name != "nt":
            staged.chmod(0o755)
        try:
            result = _run([str(staged), "version"], timeout=8)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("adb 已下载但无法执行，请检查系统防护软件是否拦截。") from exc
        if result.returncode != 0 or "Android Debug Bridge" not in (
            result.stdout + result.stderr
        ):
            detail = (result.stdout + result.stderr).strip()[:200]
            raise RuntimeError(f"adb 校验失败：{detail}")

        target_dir.mkdir(parents=True, exist_ok=True)
        for member in members:
            target = target_dir / Path(member).name
            if target.exists():
                target.unlink()
            shutil.move(str(stage / Path(member).name), str(target))
    return str(target_dir / executable)
