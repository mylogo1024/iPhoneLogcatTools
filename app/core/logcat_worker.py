from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import threading
import time

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

from .log_entry import LogEntry, parse_logcat_line

BATCH_SIZE = 250
FLUSH_INTERVAL = 0.05


class LogcatSignals(QObject):
    """跨线程信号载体。

    必须由主线程持有（见 LogcatWorker.signals），不能作为 QRunnable 的成员被子线程析构：
    Shiboken 在非主线程销毁 QObject 包装器会访问已释放内存，导致 SIGSEGV。
    """

    batch_ready = Signal(list)
    error = Signal(str)
    finished = Signal()


class LogcatWorker(QRunnable):
    """在 QThreadPool 中运行 adb logcat。"""

    def __init__(
        self,
        adb_path: str,
        serial: str = "",
        signals: LogcatSignals | None = None,
    ) -> None:
        super().__init__()
        # 生命周期由主线程/任务池管理，禁止 Qt 在工作线程中删除本对象
        self.setAutoDelete(False)
        self.signals = signals or LogcatSignals()
        self._adb_path = adb_path
        self._serial = serial
        self._process: subprocess.Popen[bytes] | None = None
        self._stop_flag = False
        self._pause_flag = False
        self._seq = 0
        self._lock = threading.Lock()

    def batch_ready_connect(self, slot) -> None:
        self.signals.batch_ready.connect(slot)

    def error_connect(self, slot) -> None:
        self.signals.error.connect(slot)

    def finished_connect(self, slot) -> None:
        self.signals.finished.connect(slot)

    def reset(self) -> None:
        with self._lock:
            self._stop_flag = False
            self._pause_flag = False
        self._seq = 0

    def request_pause(self, paused: bool) -> None:
        with self._lock:
            self._pause_flag = paused

    def request_stop(self) -> None:
        with self._lock:
            self._stop_flag = True
            self._pause_flag = False
            process = self._process
        self._terminate(process)

    def _should_stop(self) -> bool:
        with self._lock:
            return self._stop_flag

    def _is_paused(self) -> bool:
        with self._lock:
            return self._pause_flag

    @Slot()
    def run(self) -> None:
        if not self._adb_path or not Path(self._adb_path).is_file():
            self.signals.error.emit("未找到 adb，请在工具栏中手动指定 adb 路径。")
            self.signals.finished.emit()
            return

        command = [self._adb_path]
        if self._serial:
            command.extend(["-s", self._serial])
        command.extend(["logcat", "-v", "threadtime"])

        kwargs: dict = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "bufsize": 0,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True

        try:
            process = subprocess.Popen(command, **kwargs)
        except OSError as exc:
            self.signals.error.emit(f"启动 adb logcat 失败：{exc}")
            self.signals.finished.emit()
            return

        with self._lock:
            self._process = process

        if self._should_stop():
            self._stop_process()
            self.signals.finished.emit()
            return

        batch: list[LogEntry] = []
        last_flush = time.monotonic()
        stream = process.stdout

        try:
            # 以管道 EOF 作为结束条件：进程快速退出时也能读完缓冲内容（如错误提示）
            while not self._should_stop():
                if stream is None or stream.closed:
                    break
                try:
                    raw = stream.readline()
                except (OSError, ValueError):
                    break
                if not raw:
                    break

                if self._is_paused():
                    continue

                text = raw.decode("utf-8", errors="replace")
                if text.lstrip().startswith("error:"):
                    self.signals.error.emit(text.strip())

                batch.append(parse_logcat_line(text, self._seq))
                self._seq += 1

                now = time.monotonic()
                if len(batch) >= BATCH_SIZE or now - last_flush >= FLUSH_INTERVAL:
                    self.signals.batch_ready.emit(batch)
                    batch = []
                    last_flush = now

            if batch and not self._should_stop():
                self.signals.batch_ready.emit(batch)
        finally:
            self._stop_process()
            self.signals.finished.emit()

    def _stop_process(self) -> None:
        with self._lock:
            process = self._process
            self._process = None
        if process is None:
            return
        self._terminate(process)

        stream = process.stdout
        if stream is not None and not stream.closed:
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    @staticmethod
    def _terminate(process: subprocess.Popen[bytes] | None) -> None:
        if process is None:
            return
        try:
            if process.poll() is not None:
                return
        except OSError:
            return

        try:
            if os.name != "nt" and process.pid:
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
        except (OSError, ProcessLookupError):
            pass

        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=1)
            except (OSError, subprocess.SubprocessError):
                pass
        except (OSError, subprocess.SubprocessError):
            pass
