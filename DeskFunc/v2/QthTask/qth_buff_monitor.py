# coding: utf-8
"""
BUFF 监控任务线程。

与其它任务的区别：本任务只读取游戏窗口截图并识别 BUFF，不激活窗口、
不发送按键。图像来源是 WindowsCapture 的客户区实时截图，不读取本地文件。

线程职责：
1. 截图线程按固定帧率只截右上角 BUFF 区域，避免每帧复制整个客户区；
2. 识别线程取“最新一帧”识别，截图比识别快时丢弃旧帧，不排队；
3. 通过 buff_frame 信号把结果交给主线程刷新面板；
4. 只在 BUFF 集合或层数变化时写日志，避免倒计时每帧刷屏；
5. 支持停止按钮，停止时同时退出截图线程和识别线程。
"""
from __future__ import annotations

import threading
import time
from typing import Optional

from PySide6.QtCore import Signal

from Core.windows.capture import PicCapture, WindowsCapture
from Core.windows.geometry import get_client_size
from DeskFunc.v2.QthTask.base_task import BaseTaskThread
from DeskFunc.v2.TaskBussinese.buff.config import resolve_roi
from DeskFunc.v2.TaskBussinese.buff.recognition import (
    BuffDetection,
    BuffRecognizer,
)
from Utils.resource_config import get_resources


class _BuffFrameGrabber(threading.Thread):
    """
    固定帧率截取 BUFF 区域，只保留最新一帧。

    截图比识别快时不能排队：队列会越积越长，面板显示的永远是几秒前的
    画面。这里用“覆盖式”槽位，识别线程每次取到的都是最新帧，旧帧直接丢弃。
    """

    def __init__(self, hwnd: int, capture: WindowsCapture, config: dict,
                 fps: int, stop_event: threading.Event) -> None:
        super().__init__(name="buff-frame-grabber", daemon=True)
        self._hwnd = hwnd
        self._capture = capture
        self._config = config
        self._fps = max(1, int(fps))
        self._stop = stop_event
        self._condition = threading.Condition()
        self._latest: Optional[tuple[int, int, PicCapture]] = None
        self._sequence = 0

    def run(self) -> None:
        period = 1.0 / self._fps
        next_at = time.monotonic()
        while not self._stop.is_set():
            frame = self._grab()
            with self._condition:
                self._latest = frame
                self._sequence += 1
                self._condition.notify_all()

            next_at += period
            delay = next_at - time.monotonic()
            if delay > 0:
                self._stop.wait(delay)
            else:
                # 已经落后就直接重置节拍，不补拍旧帧，避免延迟越积越大
                next_at = time.monotonic()

    def _grab(self) -> Optional[tuple[int, int, PicCapture]]:
        """截取当前 ROI；窗口不可见、最小化或截图失败时返回 None。"""
        try:
            client_width, client_height = get_client_size(self._hwnd)
            left, top, width, height = resolve_roi(
                self._config, client_width, client_height)
            if width <= 0 or height <= 0:
                return None
            return self._capture_region(left, top, width, height)
        except (OSError, ValueError):
            return None

    def _capture_region(self, left: int, top: int, width: int,
                        height: int) -> Optional[tuple[int, int, PicCapture]]:
        capture = self._capture.capture_window_region(
            self._hwnd, left, top, width, height)
        if capture is None:
            return None
        return left, top, capture

    def take(self, last_sequence: int,
             timeout: float = 0.5) -> tuple[int, Optional[tuple[int, int, PicCapture]]]:
        """等待并返回最新一帧；没有新帧或截图失败时返回 (序号, None)。"""
        with self._condition:
            if self._sequence == last_sequence:
                self._condition.wait(timeout)
            return self._sequence, self._latest

    def stop(self) -> None:
        """通知截图线程退出并等待其结束。"""
        self._stop.set()
        with self._condition:
            self._condition.notify_all()
        self.join(timeout=1.0)


class BuffMonitorTask(BaseTaskThread):
    """屏幕截图的 BUFF 实时识别任务。"""

    # BuffDetection 列表、窗口标题
    buff_frame = Signal(list, str)

    def __init__(self):
        super().__init__()
        self._hwnd_list: list[int] = []
        self._capture = WindowsCapture()
        self._recognizer: Optional[BuffRecognizer] = None
        self._last_summary = ""

    def init_task_param(self, hwnd_list: list[int]) -> None:
        """初始化需要监控的窗口句柄。"""
        self._hwnd_list = list(hwnd_list)
        self._last_summary = ""
        self.working = True

    def run(self) -> None:
        self.mutex.lock()
        grabber: Optional[_BuffFrameGrabber] = None
        try:
            self.sin_run_status.emit(True)

            if not self._hwnd_list:
                self.sin_out.emit("请先勾选需要监控的游戏窗口")
                return None
            if len(self._hwnd_list) > 1:
                self.sin_out.emit("BUFF 监控暂时只支持一个游戏窗口，已忽略多余窗口")

            # 面板只绑定一个窗口、识别器也只有一份跨帧状态，
            # 多窗口同时识别会让同一模板的轨迹互相覆盖。
            hwnd = self._hwnd_list[0]

            # 模板加载放在线程内，避免主界面在点击开始瞬间卡顿
            assets = get_resources().buff_assets
            try:
                self._recognizer = BuffRecognizer(assets.config_path)
            except (OSError, ValueError) as error:
                self.sin_out.emit(f"BUFF 识别初始化失败：{error}")
                return None

            if not self._recognizer.templates:
                self.sin_out.emit(
                    "没有加载到 BUFF 模板，请检查 "
                    "Resources/ImageTemplate/PicBuff/buff_config.json")
                return None

            config = self._recognizer.config
            fps = self._recognizer.capture_fps
            grabber = _BuffFrameGrabber(
                hwnd, self._capture, config, fps, threading.Event())
            grabber.start()

            self.sin_out.emit(
                f"BUFF 监控已启动，识别 {len(self._recognizer.templates)} 个模板，"
                f"截图 {fps} 帧/秒")

            frame_count = 0
            # 截图线程的初始序号是 0，这里也从 0 开始等待第一帧，
            # 避免在截图线程还没出帧时误报“截图失败”
            last_sequence = 0
            started_at = time.monotonic()
            capture_warned = False

            while self.working:
                sequence, item = grabber.take(last_sequence)
                if item is None:
                    # 记录序号，避免截图持续失败时空转
                    last_sequence = sequence
                    if not capture_warned:
                        self.sin_out.emit(
                            "窗口截图失败，请确认窗口可见且未最小化")
                        capture_warned = True
                    continue
                if sequence == last_sequence:
                    continue
                capture_warned = False
                last_sequence = sequence
                left, top, capture = item

                detections = self._recognizer.recognize(
                    capture.pic_content, origin=(left, top), pre_cropped=True)
                self.buff_frame.emit(detections, "窗口 1")

                # 只在 BUFF 集合或层数变化时写日志，避免倒计时每帧刷屏
                summary = self._format_summary("窗口 1", detections)
                if summary != self._last_summary:
                    self.sin_out.emit(summary)
                    self._last_summary = summary

                frame_count += 1
                # 状态栏按秒更新即可，20fps 每帧发信号会无谓占用主线程
                if frame_count % max(1, fps) == 0:
                    self.status_bar.emit(frame_count)
                if frame_count == 120:
                    elapsed = time.monotonic() - started_at
                    if elapsed > 0:
                        self.sin_out.emit(
                            f"BUFF 识别实测 {frame_count / elapsed:.1f} 帧/秒")
        finally:
            if grabber is not None:
                grabber.stop()
            self.sin_out.emit("BUFF 监控已停止")
            self.sin_run_status.emit(False)
            self.mutex.unlock()
        return None

    @staticmethod
    def _format_summary(title: str,
                        detections: list[BuffDetection]) -> str:
        """把本帧识别结果整理为一行中文日志。"""
        if not detections:
            return f"[{title}] 未检测到激活 BUFF"

        parts: list[str] = []
        for detection in detections:
            text = detection.name
            if detection.stack is not None:
                text += f" 层数{detection.stack}"
            parts.append(text)
        return f"[{title}] " + "，".join(parts)
