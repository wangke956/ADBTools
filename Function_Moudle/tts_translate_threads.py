#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TTS 翻译功能后台线程集合

- TtsFetchThread: 从设备读取 TTS 播报文本文件并解析（支持 ADB/U2 双模式，ADB 模式自动提权）
- TtsTranslateThread: 调用双后端翻译文本
- TtsSynthesizeThread: 调用双后端合成语音并保存到本地
- TtsGrpcVoicesThread: 查询 lopatnov/translate 服务可用音色

所有耗时操作均在后台线程执行并带超时，线程引用需保存在主窗口属性上防止被 GC。
"""

import re
import time
import subprocess

from PyQt6.QtCore import pyqtSignal

from Function_Moudle.base_thread import BaseThread
from Function_Moudle import tts_translate_backend as backend

# 设备 TTS 文本行格式：[2026-12-03 19:27:01] >>> Okay, displaying the interface for you.
_TTS_LINE_RE = re.compile(r'^\[(?P<time>[^\]]+)\]\s*>>>\s*(?P<text>.*)$')


def read_device_tts_content(device_id, tts_file_path, connection_mode='adb', u2_device=None,
                            progress=None, error=None):
    """读取设备端 TTS 文本文件内容（单次获取与持续监听共用）

    文件位于应用私有目录需 root：ADB 模式遇 Permission denied 自动 adb root 后重试。
    progress/error 为可选回调（监听轮询时传 None 保持安静），失败返回 None。
    """
    def emit_progress(msg):
        if progress is not None:
            progress(msg)

    def emit_error(msg):
        if error is not None:
            error(msg)

    if connection_mode == 'u2' and u2_device:
        emit_progress(f"[U2 shell] cat {tts_file_path}")
        res = u2_device.shell(f'cat {tts_file_path}', timeout=30)
        output = str(res.output) if hasattr(res, 'output') else str(res)
        if 'Permission denied' in output:
            emit_error("U2模式读取被拒绝：请先在ADB模式下执行 adb root 提权，或切换到ADB模式获取")
            return None
        if 'No such file' in output:
            emit_error(f"设备上不存在TTS文件: {tts_file_path}")
            return None
        return output

    # ADB 模式：列表参数调用不经 shell，遇权限不足自动提权重试
    from adb_utils import adb_utils
    adb_path = adb_utils.get_adb_path()

    def adb_cat():
        cmd = [adb_path, '-s', device_id, 'shell', 'cat', tts_file_path]
        emit_progress(f"执行命令: {' '.join(cmd)}")
        try:
            res = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=30
            )
        except subprocess.TimeoutExpired:
            emit_error("读取设备TTS文件超时（30秒）")
            return None
        # cat 失败时错误信息在 stderr（如 Permission denied / No such file）
        return (res.stdout or '') + (res.stderr or '')

    content = adb_cat()
    if content is not None and 'Permission denied' in content:
        emit_progress("权限不足，尝试 adb root 提权后重试...")
        root_res = subprocess.run(
            [adb_path, '-s', device_id, 'root'],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15
        )
        root_out = (root_res.stdout or '') + (root_res.stderr or '')
        emit_progress(f"adb root: {root_out.strip() or '(无输出)'}")
        if 'cannot run as root' in root_out:
            emit_error("设备不支持 adb root（生产版本），无法读取应用私有目录")
            return None
        # 等待 adbd 以 root 重启后设备重新上线
        subprocess.run(
            [adb_path, '-s', device_id, 'wait-for-device'],
            capture_output=True, text=True, timeout=20
        )
        content = adb_cat()

    if content is None:
        return None
    if 'Permission denied' in content:
        emit_error("提权后仍无法读取TTS文件，请确认设备已root")
        return None
    if 'No such file' in content:
        emit_error(f"设备上不存在TTS文件: {tts_file_path}")
        return None
    return content


class TtsFetchThread(BaseThread):
    """读取设备端 TTS 播报文本文件

    文件位于应用私有目录，需要 root 权限：ADB 模式下先尝试直接读取，
    遇 Permission denied 自动执行 adb root 后重试。
    """

    tts_entries_signal = pyqtSignal(list)  # [(时间戳, 文本), ...]

    def __init__(self, device_id, tts_file_path, connection_mode='adb', u2_device=None):
        super().__init__(thread_name="TtsFetchThread", timeout=60)
        self.device_id = device_id
        self.tts_file_path = tts_file_path
        self.connection_mode = connection_mode
        self.u2_device = u2_device

    def _run_implementation(self):
        if not self.device_id:
            self.error_signal.emit("设备ID不能为空")
            return
        if not self.tts_file_path:
            self.error_signal.emit("设备TTS文件路径不能为空")
            return

        content = read_device_tts_content(
            self.device_id, self.tts_file_path,
            connection_mode=self.connection_mode, u2_device=self.u2_device,
            progress=self.progress_signal.emit, error=self.error_signal.emit)

        if content is None:
            return  # 错误信号已发出

        entries = self.parse_tts_entries(content)
        if not entries:
            self.progress_signal.emit("TTS文件内容为空或格式无法解析（预期格式：[时间戳] >>> 文本）")
        else:
            self.progress_signal.emit(f"共解析到 {len(entries)} 条TTS播报记录")
        self.tts_entries_signal.emit(entries)

    @staticmethod
    def parse_tts_entries(content):
        """解析 [时间戳] >>> 文本 格式的行，无法匹配的非空行按无时间戳文本保留"""
        entries = []
        for line in (content or '').splitlines():
            line = line.strip()
            if not line:
                continue
            m = _TTS_LINE_RE.match(line)
            if m:
                entries.append((m.group('time'), m.group('text').strip()))
            else:
                entries.append(('', line))
        return entries


class TtsTranslateThread(BaseThread):
    """调用当前配置后端翻译文本"""

    translated_signal = pyqtSignal(str)  # 译文

    def __init__(self, text, source_lang, target_lang):
        super().__init__(thread_name="TtsTranslateThread", timeout=90)
        self.text = text
        self.source_lang = source_lang
        self.target_lang = target_lang

    def _run_implementation(self):
        self.progress_signal.emit(f"正在翻译（{self.source_lang} → {self.target_lang}）...")
        translated, provider = backend.translate_text(self.text, self.source_lang, self.target_lang)
        self.progress_signal.emit(f"翻译完成 [{provider}]")
        self.translated_signal.emit(translated)


class TtsSynthesizeThread(BaseThread):
    """调用当前配置后端合成语音并保存到本地临时文件"""

    audio_ready_signal = pyqtSignal(str)  # 音频文件路径

    def __init__(self, text, lang, voice):
        super().__init__(thread_name="TtsSynthesizeThread", timeout=120)
        self.text = text
        self.lang = lang
        self.voice = voice

    def _run_implementation(self):
        cfg = backend.get_backend_config()
        self.progress_signal.emit(f"正在合成语音（后端: {cfg['backend']}，音色: {self.voice or '默认'}）...")
        audio_path = backend.synthesize_to_file(self.text, self.lang, self.voice)
        self.progress_signal.emit(f"语音合成完成: {audio_path}")
        self.audio_ready_signal.emit(audio_path)


class TtsGrpcVoicesThread(BaseThread):
    """查询 lopatnov/translate 服务的可用音色列表"""

    voices_signal = pyqtSignal(list)  # 音色名列表

    def __init__(self, address):
        super().__init__(thread_name="TtsGrpcVoicesThread", timeout=30)
        self.address = address

    def _run_implementation(self):
        self.progress_signal.emit(f"正在查询 gRPC 服务可用音色（{self.address}）...")
        voices = backend.grpc_list_voices(self.address)
        self.voices_signal.emit(voices)


class TtsMonitorThread(BaseThread):
    """持续监听设备 TTS 文件，发现新增记录时发出信号

    轮询间隔 interval 秒（可配置），轮询过程安静（不刷日志），
    仅在发现新内容/状态变化/错误时发信号；错误信息去重避免刷屏。
    连续 10 次读取失败自动退出（设备断开等场景），由管理器同步开关状态。
    取消响应：等待间隔拆成 0.1s 片段检查取消标志，stop 不会长时间阻塞。
    """

    tts_entries_signal = pyqtSignal(list)   # 全量记录（刷新展示）
    new_entries_signal = pyqtSignal(list)   # 仅新增记录（触发自动翻译）

    MAX_CONSECUTIVE_FAILURES = 10

    def __init__(self, device_id, tts_file_path, connection_mode='adb', u2_device=None, interval=3):
        super().__init__(thread_name="TtsMonitorThread")
        self.device_id = device_id
        self.tts_file_path = tts_file_path
        self.connection_mode = connection_mode
        self.u2_device = u2_device
        self.interval = max(1, int(interval))
        self._prev_entries = None
        self._last_error = None
        self._fail_count = 0

    def _run_implementation(self):
        self.progress_signal.emit(f"开始持续监听设备TTS（间隔 {self.interval} 秒，新内容自动翻译）...")
        while not self._should_cancel and not self.isInterruptionRequested():
            content = read_device_tts_content(
                self.device_id, self.tts_file_path,
                connection_mode=self.connection_mode, u2_device=self.u2_device,
                error=self._on_poll_error)
            if content is None:
                self._fail_count += 1
                if self._fail_count >= self.MAX_CONSECUTIVE_FAILURES:
                    self.error_signal.emit(
                        f"持续监听已停止：连续 {self.MAX_CONSECUTIVE_FAILURES} 次读取失败，请检查设备连接")
                    return
            else:
                self._fail_count = 0
                self._last_error = None
                self._diff_entries(TtsFetchThread.parse_tts_entries(content))

            # 等待间隔，拆成 0.1s 片段以便快速响应取消
            for _ in range(self.interval * 10):
                if self._should_cancel or self.isInterruptionRequested():
                    break
                time.sleep(0.1)
        self.progress_signal.emit("持续监听设备TTS已停止")

    def _on_poll_error(self, msg):
        """轮询错误去重：同一条错误只提示一次，避免刷屏"""
        if msg != self._last_error:
            self._last_error = msg
            self.error_signal.emit(msg)

    def _diff_entries(self, entries):
        """与上次基线比对，提取新增记录"""
        if self._prev_entries is None:
            # 首次读取只建立基线并展示，不触发翻译
            self._prev_entries = entries
            self.tts_entries_signal.emit(entries)
            return
        if entries == self._prev_entries:
            return
        if len(entries) < len(self._prev_entries):
            # 文件被清空/轮转：重置基线，不触发翻译
            self._prev_entries = entries
            self.tts_entries_signal.emit(entries)
            return
        # 按最长公共前缀提取新增/被改写的记录
        # （兼容追加写入和整文件重写两种设备端行为）
        k = 0
        while k < len(self._prev_entries) and k < len(entries) and self._prev_entries[k] == entries[k]:
            k += 1
        new = entries[k:]
        self._prev_entries = entries
        self.tts_entries_signal.emit(entries)
        if new:
            self.new_entries_signal.emit(new)