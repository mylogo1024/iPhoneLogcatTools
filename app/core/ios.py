from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import NamedTuple


class IOSDevice(NamedTuple):
    udid: str
    name: str
    model: str
    version: str
    state: str

    def label(self) -> str:
        parts = [self.name or "iOS 设备"]
        if self.model:
            parts.append(self.model)
        if self.version:
            parts.append(f"iOS {self.version}")
        return f"{' | '.join(parts)}  ({self.udid})"


class IOSTools(NamedTuple):
    idevicesyslog: str
    idevice_id: str
    ideviceinfo: str
    ideviceinstaller: str

    def ready(self) -> bool:
        return bool(self.idevicesyslog)


def _run(args: list[str], timeout: int = 10) -> str:
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        # 固定 UTF-8：打包版裁掉了 CJK codecs，中文 Windows 的 cp936 会解码失败
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(args, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout


def _which(name: str) -> str:
    found = shutil.which(name)
    if found:
        return str(Path(found).resolve())

    candidates: list[Path] = []
    if sys.platform == "darwin":
        candidates.extend(
            [
                Path("/opt/homebrew/bin") / name,
                Path("/usr/local/bin") / name,
                Path("/opt/local/bin") / name,
            ]
        )
    elif os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        for root in (
            Path("C:/Program Files/libimobiledevice") if Path("C:/Program Files").exists() else None,
            Path(local) / "libimobiledevice" if local else None,
        ):
            if root:
                candidates.append(root / f"{name}.exe")
                candidates.append(root / "bin" / f"{name}.exe")
    else:
        candidates.extend(
            [Path("/usr/bin") / name, Path("/usr/local/bin") / name, Path.home() / ".local/bin" / name]
        )

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return ""


def find_ios_tools() -> IOSTools:
    return IOSTools(
        idevicesyslog=_which("idevicesyslog"),
        idevice_id=_which("idevice_id"),
        ideviceinfo=_which("ideviceinfo"),
        ideviceinstaller=_which("ideviceinstaller"),
    )


def _device_info(ideviceinfo: str, udid: str) -> tuple[str, str]:
    if not ideviceinfo:
        return "", ""
    output = _run([ideviceinfo, "-u", udid, "-k", "ProductType"], timeout=6)
    model = output.strip()
    version_out = _run([ideviceinfo, "-u", udid, "-k", "ProductVersion"], timeout=6)
    return model, version_out.strip()


def list_ios_devices(tools: IOSTools | None = None) -> list[IOSDevice]:
    tools = tools or find_ios_tools()
    udids: list[str] = []

    if tools.idevice_id:
        udids = [
            line.strip()
            for line in _run([tools.idevice_id, "-l"], timeout=8).splitlines()
            if line.strip()
        ]

    if not udids and sys.platform == "darwin":
        udids = _xcode_devicectl_udids()

    devices: list[IOSDevice] = []
    for udid in udids:
        model, version = _device_info(tools.ideviceinfo, udid)
        devices.append(
            IOSDevice(
                udid=udid,
                name=PRODUCT_NAMES.get(model, "iOS Device"),
                model=model,
                version=version,
                state="connected",
            )
        )
    return devices


def _xcode_devicectl_udids() -> list[str]:
    output = _run(["xcrun", "devicectl", "list", "devices"], timeout=15)
    udids: list[str] = []
    for line in output.splitlines():
        if "physical" not in line:
            continue
        for token in line.split():
            if token.count("-") == 2 and len(token) in (24, 25) and token[0].isdigit():
                udids.append(token.strip("()"))
                break
    return udids


PRODUCT_NAMES = {
    "iPhone10,3": "iPhone X",
    "iPhone10,6": "iPhone X",
    "iPhone11,2": "iPhone XS",
    "iPhone11,4": "iPhone XS Max",
    "iPhone11,6": "iPhone XS Max",
    "iPhone11,8": "iPhone XR",
    "iPhone12,1": "iPhone 11",
    "iPhone12,3": "iPhone 11 Pro",
    "iPhone12,5": "iPhone 11 Pro Max",
    "iPhone12,8": "iPhone SE (2nd)",
    "iPhone13,1": "iPhone 12 mini",
    "iPhone13,2": "iPhone 12",
    "iPhone13,3": "iPhone 12 Pro",
    "iPhone13,4": "iPhone 12 Pro Max",
    "iPhone14,4": "iPhone 13 mini",
    "iPhone14,5": "iPhone 13",
    "iPhone14,2": "iPhone 13 Pro",
    "iPhone14,3": "iPhone 13 Pro Max",
    "iPhone14,6": "iPhone SE (3rd)",
    "iPhone14,7": "iPhone 14",
    "iPhone14,8": "iPhone 14 Plus",
    "iPhone15,2": "iPhone 14 Pro",
    "iPhone15,3": "iPhone 14 Pro Max",
    "iPhone15,4": "iPhone 15",
    "iPhone15,5": "iPhone 15 Plus",
    "iPhone16,1": "iPhone 15 Pro",
    "iPhone16,2": "iPhone 15 Pro Max",
    "iPhone17,3": "iPhone 16",
    "iPhone17,4": "iPhone 16 Plus",
    "iPhone17,1": "iPhone 16 Pro",
    "iPhone17,2": "iPhone 16 Pro Max",
    "iPhone17,5": "iPhone 16e",
    "iPad13,1": "iPad Air (4th)",
    "iPad13,2": "iPad Air (4th)",
}
