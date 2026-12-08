#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AS5PM项目专用功能线程 - 支持 ADB 和 U2 两种连接模式

包含：
- XingtuDebugThread: 星图开Debug模式（touch debug.switch + sync + reboot）
- UnlockGpsThread: 解GPS锁（root + remount + setenforce 0 + chmod）
- GoogleVoiceEngineeringThread: 进入谷歌语音工程模式
- AS5PMFullLogPullThread: 一键拉取全量日志（/mnt/vendor/logdata/sovp/logserver_debug）
"""

import os
import time
from datetime import datetime

from PyQt6.QtCore import pyqtSignal

from Function_Moudle.base_thread import BaseThread
from logger_manager import get_logger

try:
    from adb_utils import adb_utils
except ImportError:
    from fallbacks import ADBUtilsFallback
    adb_utils = ADBUtilsFallback()

logger = get_logger("ADBTools.AS5PMThreads")


class AS5PMBaseThread(BaseThread):
    """AS5PM功能线程基类，封装双模式命令执行"""

    result_signal = pyqtSignal(str)  # 最终结果输出

    def __init__(self, device_id, connection_mode='adb', u2_device=None, thread_name=None):
        super().__init__(thread_name)
        self.device_id = device_id
        # connection_mode 可能为 None，统一回退到 'adb'
        self.connection_mode = connection_mode or 'adb'
        self.u2_device = u2_device

    def _check_device(self):
        """校验设备连接，返回是否可执行"""
        if self.connection_mode == 'u2':
            if not self.u2_device:
                self.result_signal.emit("U2设备连接无效，无法执行AS5PM功能")
                return False
        elif not self.device_id:
            self.result_signal.emit("设备ID无效，无法执行AS5PM功能")
            return False
        return True

    @staticmethod
    def _normalize_output(result):
        """统一提取命令输出文本（兼容 subprocess 结果 / u2 ShellResponse / 字符串）"""
        if result is None:
            return ""
        if hasattr(result, 'output'):
            return str(result.output or "").strip()
        if hasattr(result, 'stdout'):
            return str(result.stdout or "").strip()
        return str(result).strip()

    def _run_shell(self, shell_cmd, timeout=30):
        """执行设备端shell命令（不含 adb -s xxx shell 前缀），按连接模式分发

        Returns:
            (ok, output): ok为是否执行成功，output为输出文本
        """
        try:
            if self.connection_mode == 'u2' and self.u2_device:
                self.progress_signal.emit(f"[U2 shell] {shell_cmd}")
                res = self.u2_device.shell(shell_cmd, timeout=timeout)
                output = self._normalize_output(res)
                exit_code = getattr(res, 'exit_code', 0)
                return exit_code == 0, output
            else:
                self.progress_signal.emit(f"adb -s {self.device_id} shell {shell_cmd}")
                res = adb_utils.run_adb_command(
                    f"shell {shell_cmd}", self.device_id, timeout=timeout)
                output = self._normalize_output(res)
                ok = getattr(res, 'returncode', 1) == 0
                if not ok:
                    err = str(getattr(res, 'stderr', '') or '').strip()
                    output = f"{output}\n{err}".strip() if err else output
                return ok, output
        except Exception as e:
            return False, f"命令执行异常: {e}"

    def _run_adb(self, adb_cmd, timeout=30):
        """执行ADB级命令（root/remount/reboot/pull等），两种模式均走adb进程

        Returns:
            (ok, output)
        """
        try:
            self.progress_signal.emit(f"adb -s {self.device_id} {adb_cmd}")
            res = adb_utils.run_adb_command(adb_cmd, self.device_id, timeout=timeout)
            output = self._normalize_output(res)
            ok = getattr(res, 'returncode', 1) == 0
            if not ok:
                err = str(getattr(res, 'stderr', '') or '').strip()
                output = f"{output}\n{err}".strip() if err else output
            return ok, output
        except Exception as e:
            return False, f"命令执行异常: {e}"


class XingtuDebugThread(AS5PMBaseThread):
    """星图开Debug模式线程

    命令序列：
        cd /Map/ttndata/files/maps
        touch debug.switch
        ls -al
        sync
        reboot（执行前由管理器弹窗确认）
    """

    MAPS_DIR = "/Map/ttndata/files/maps"

    def __init__(self, device_id, connection_mode='adb', u2_device=None):
        super().__init__(device_id, connection_mode, u2_device, "XingtuDebugThread")

    def build_shell_command(self):
        """构造创建debug开关并落盘的shell命令"""
        return (
            f"cd {self.MAPS_DIR} && touch debug.switch && ls -al && sync"
        )

    def _run_implementation(self):
        if not self._check_device():
            return

        self.progress_signal.emit("开始执行星图开Debug模式...")
        ok, output = self._run_shell(self.build_shell_command(), timeout=30)
        if output:
            self.progress_signal.emit(f"命令返回:\n{output}")
        if not ok:
            self.result_signal.emit("星图开Debug模式失败：创建debug.switch未成功，已取消重启")
            return

        self.progress_signal.emit("debug.switch已创建并sync落盘，正在重启设备...")
        ok, output = self._run_adb("reboot", timeout=30)
        if ok:
            self.result_signal.emit("星图开Debug模式执行成功！设备正在重启，重启后Debug模式生效")
        else:
            self.result_signal.emit(f"debug.switch已创建，但重启设备失败: {output or '未知错误'}")


class UnlockGpsThread(AS5PMBaseThread):
    """解GPS锁线程

    命令序列：
        adb root
        adb remount
        adb shell setenforce 0
        adb shell getenforce
        adb shell chmod -R 777 /Map/ttndata
    注：原始需求中的 chmod -r 为笔误，chmod 递归选项应为大写 -R
    """

    GPS_DATA_DIR = "/Map/ttndata"

    def __init__(self, device_id, connection_mode='adb', u2_device=None):
        super().__init__(device_id, connection_mode, u2_device, "UnlockGpsThread")

    def _run_implementation(self):
        if not self._check_device():
            return

        self.progress_signal.emit("开始执行解GPS锁...")

        # 1. adb root（root/remount为ADB级命令，U2模式下同样走adb进程）
        ok, output = self._run_adb("root", timeout=30)
        self.progress_signal.emit(f"adb root 结果: {output or '(空)'}")
        if not ok and "already running as root" not in output.lower():
            self.result_signal.emit(f"解GPS锁失败：adb root 执行失败: {output or '未知错误'}")
            return
        # adbd以root重启需要短暂等待，避免后续命令连接失败
        time.sleep(2)

        # 2. adb remount
        ok, output = self._run_adb("remount", timeout=30)
        self.progress_signal.emit(f"adb remount 结果: {output or '(空)'}")
        if not ok:
            self.progress_signal.emit("警告：remount未成功，继续尝试后续步骤")

        # 3. setenforce 0
        ok, output = self._run_shell("setenforce 0", timeout=15)
        if not ok:
            self.result_signal.emit(f"解GPS锁失败：setenforce 0 执行失败: {output or '未知错误'}")
            return

        # 4. getenforce 回显确认
        ok, output = self._run_shell("getenforce", timeout=15)
        self.progress_signal.emit(f"当前SELinux状态: {output or '(空)'}")
        if output and "permissive" not in output.lower():
            self.progress_signal.emit("警告：SELinux未处于Permissive状态，解GPS锁可能未生效")

        # 5. chmod -R 777 /Map/ttndata
        ok, output = self._run_shell(f"chmod -R 777 {self.GPS_DATA_DIR}", timeout=60)
        if ok:
            self.result_signal.emit("解GPS锁执行成功！已关闭SELinux强制模式并放开 /Map/ttndata 权限")
        else:
            self.result_signal.emit(f"解GPS锁失败：chmod 执行失败: {output or '未知错误'}")


class GoogleVoiceEngineeringThread(AS5PMBaseThread):
    """进入谷歌语音工程模式线程

    命令：
        am start com.saicmotor.voiceservice/com.saicmotor.voiceagent.VREngineModeActivity
    """

    COMPONENT = (
        "com.saicmotor.voiceservice/"
        "com.saicmotor.voiceagent.VREngineModeActivity"
    )

    def __init__(self, device_id, connection_mode='adb', u2_device=None):
        super().__init__(device_id, connection_mode, u2_device, "GoogleVoiceEngineeringThread")

    def build_shell_command(self):
        return f"am start {self.COMPONENT}"

    def _run_implementation(self):
        if not self._check_device():
            return

        self.progress_signal.emit("正在进入谷歌语音工程模式...")
        ok, output = self._run_shell(self.build_shell_command(), timeout=30)
        if output:
            self.progress_signal.emit(f"命令返回: {output}")
        if ok and "error" not in output.lower():
            self.result_signal.emit("进入谷歌语音工程模式成功！")
        else:
            self.result_signal.emit(f"进入谷歌语音工程模式失败: {output or '未知错误'}")


class AS5PMFullLogPullThread(AS5PMBaseThread):
    """AS5PM一键拉取全量日志线程

    将设备 /mnt/vendor/logdata/sovp/logserver_debug 目录整体拉取到本地保存路径，
    以时间戳子目录存放，避免覆盖历史日志。pull为ADB级命令，两种模式均走adb进程。
    """

    REMOTE_LOG_DIR = "/mnt/vendor/logdata/sovp/logserver_debug"

    def __init__(self, device_id, save_path, connection_mode='adb', u2_device=None):
        super().__init__(device_id, connection_mode, u2_device, "AS5PMFullLogPullThread")
        self.save_path = save_path

    def _run_implementation(self):
        if not self._check_device():
            return
        if not self.save_path:
            self.result_signal.emit("日志保存路径不能为空")
            return

        # 创建本地时间戳子目录
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        local_dir = os.path.join(self.save_path, f"logserver_debug_{timestamp}")
        try:
            os.makedirs(local_dir, exist_ok=True)
        except OSError as e:
            self.result_signal.emit(f"创建本地保存目录失败: {e}")
            return

        # 先确认设备端目录存在，避免pull空等
        ok, output = self._run_shell(f"ls -d {self.REMOTE_LOG_DIR}", timeout=15)
        if not ok:
            self.result_signal.emit(
                f"设备上不存在全量日志目录 {self.REMOTE_LOG_DIR}，"
                f"请确认设备为AS5PM项目且已产生日志: {output}")
            return

        self.progress_signal.emit(
            f"开始拉取全量日志: {self.REMOTE_LOG_DIR} -> {local_dir}（日志较多时耗时较长，请耐心等待）")
        # 全量日志可能较大，超时放宽到10分钟
        ok, output = self._run_adb(
            f'pull {self.REMOTE_LOG_DIR} "{local_dir}"', timeout=600)
        if output:
            self.progress_signal.emit(f"pull输出: {output}")
        if ok:
            self.result_signal.emit(f"全量日志拉取完成！已保存到: {local_dir}")
        else:
            self.result_signal.emit(
                f"全量日志拉取失败: {output or '未知错误'}\n"
                f"如提示权限不足，请先在ADB页获取Root权限后重试")