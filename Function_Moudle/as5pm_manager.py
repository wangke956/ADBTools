#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AS5PM项目专用功能管理器

处理AS5PM项目的特定功能（ADB/U2双模式兼容）：
- 星图开Debug模式（执行后重启设备）
- 解GPS锁
- 进入谷歌语音工程模式
- 一键拉取全量日志（pull log页入口）
"""

import os

from logger_manager import (
    get_logger, log_button_click, log_method_result
)

logger = get_logger("ADBTools.AS5PMManager")


class AS5PMManager:
    """AS5PM项目专用功能管理器"""

    def __init__(self, main_window):
        """
        初始化AS5PM管理器

        Args:
            main_window: 主窗口实例，用于获取设备和UI控件
        """
        self.main_window = main_window
        # 线程引用保存在管理器上，防止被垃圾回收
        self.xingtu_debug_thread = None
        self.unlock_gps_thread = None
        self.google_voice_engineering_thread = None
        self.full_log_pull_thread = None

    # ========== 设备和连接信息 ==========

    def _get_selected_device(self):
        """获取当前选中的设备ID"""
        return self.main_window.get_selected_device()

    def _get_device_list(self):
        """获取设备列表"""
        return self.main_window.get_new_device_lst()

    def _get_connection_mode(self):
        """获取当前连接模式（None时回退到adb）"""
        return self.main_window.connection_mode or 'adb'

    def _get_u2_device(self):
        """获取U2设备对象"""
        return self.main_window.d

    def _is_device_connected(self):
        """检查设备是否已连接"""
        device_id = self._get_selected_device()
        devices = self._get_device_list()
        return device_id in devices

    def _append_output(self, text):
        """输出文本到主窗口"""
        self.main_window.textBrowser.append(text)

    def _connect_thread_signals(self, thread):
        """连接线程的通用信号"""
        thread.progress_signal.connect(self._append_output)
        thread.error_signal.connect(self._append_output)
        thread.result_signal.connect(self._append_output)

    def _check_device_or_warn(self, action_name):
        """设备连接检查，未连接时输出提示并返回False"""
        if not self._is_device_connected():
            log_method_result(action_name, False, "设备未连接")
            self._append_output("设备未连接！")
            return False
        return True

    def _thread_busy(self, thread, task_name):
        """防重入：上一任务线程仍在运行时拒绝启动新线程，避免运行中线程引用被替换后遭GC崩溃"""
        if thread is not None and thread.isRunning():
            self._append_output(f"{task_name}正在执行中，请等待完成后再试！")
            return True
        return False

    # ========== 星图开Debug模式 ==========

    def xingtu_debug_action(self):
        """星图开Debug模式：创建debug.switch并重启设备（重启前弹窗确认）"""
        log_button_click("as5pm_xingtu_debug_button", "星图开Debug模式")

        if not self._check_device_or_warn("as5pm_xingtu_debug_action"):
            return
        if self._thread_busy(self.xingtu_debug_thread, "星图开Debug模式"):
            return

        device_id = self._get_selected_device()

        from PyQt6.QtWidgets import QMessageBox
        reply = QMessageBox.question(
            self.main_window,
            '确认开启星图Debug模式',
            f'是否要在设备 {device_id} 上开启星图Debug模式？\n\n'
            '执行内容：\n'
            '1. 在 /Map/ttndata/files/maps 下创建 debug.switch\n'
            '2. sync 落盘\n'
            '3. 重启设备（reboot）\n\n'
            '注意：设备将立即重启，请确保已保存所有工作！\n'
            '（仅适用于AS5PM项目设备）',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )

        if reply != QMessageBox.StandardButton.Yes:
            self._append_output("用户取消开启星图Debug模式")
            return

        from Function_Moudle.as5pm_threads import XingtuDebugThread
        self.xingtu_debug_thread = XingtuDebugThread(
            device_id,
            connection_mode=self._get_connection_mode(),
            u2_device=self._get_u2_device() if self._get_connection_mode() == 'u2' else None
        )
        self._connect_thread_signals(self.xingtu_debug_thread)
        self.xingtu_debug_thread.start()
        log_method_result("as5pm_xingtu_debug_action", True, "星图Debug线程已启动")

    # ========== 解GPS锁 ==========

    def unlock_gps_action(self):
        """解GPS锁：root + remount + setenforce 0 + chmod 777 /Map/ttndata"""
        log_button_click("as5pm_unlock_gps_button", "解GPS锁")

        if not self._check_device_or_warn("as5pm_unlock_gps_action"):
            return
        if self._thread_busy(self.unlock_gps_thread, "解GPS锁"):
            return

        from Function_Moudle.as5pm_threads import UnlockGpsThread
        self.unlock_gps_thread = UnlockGpsThread(
            self._get_selected_device(),
            connection_mode=self._get_connection_mode(),
            u2_device=self._get_u2_device() if self._get_connection_mode() == 'u2' else None
        )
        self._connect_thread_signals(self.unlock_gps_thread)
        self.unlock_gps_thread.start()
        log_method_result("as5pm_unlock_gps_action", True, "解GPS锁线程已启动")

    # ========== 进入谷歌语音工程模式 ==========

    def google_voice_engineering_action(self):
        """进入谷歌语音工程模式（am start VREngineModeActivity）"""
        log_button_click("as5pm_google_voice_engineering_button", "进入谷歌语音工程模式")

        if not self._check_device_or_warn("as5pm_google_voice_engineering_action"):
            return
        if self._thread_busy(self.google_voice_engineering_thread, "进入谷歌语音工程模式"):
            return

        from Function_Moudle.as5pm_threads import GoogleVoiceEngineeringThread
        self.google_voice_engineering_thread = GoogleVoiceEngineeringThread(
            self._get_selected_device(),
            connection_mode=self._get_connection_mode(),
            u2_device=self._get_u2_device() if self._get_connection_mode() == 'u2' else None
        )
        self._connect_thread_signals(self.google_voice_engineering_thread)
        self.google_voice_engineering_thread.start()
        log_method_result("as5pm_google_voice_engineering_action", True, "谷歌语音工程模式线程已启动")

    # ========== 一键拉取全量日志（pull log页） ==========

    def pull_full_log_action(self):
        """一键拉取AS5PM全量日志到日志路径（复用pull log页的保存路径输入框）"""
        log_button_click("as5pm_pull_full_log_button", "一键拉取全量日志（AS5PM）")

        if not self._check_device_or_warn("as5pm_pull_full_log_action"):
            return
        if self._thread_busy(self.full_log_pull_thread, "全量日志拉取"):
            return

        file_path = self.main_window.inputbox_log_path.text().strip()
        if not file_path:
            log_method_result("as5pm_pull_full_log_action", False, "路径不能为空")
            self._append_output("请先在上方「日志路径」中填写或选择保存目录！")
            return

        # 路径不存在时自动创建（与全量日志线程内的时间戳子目录配合）
        if not os.path.exists(file_path):
            try:
                os.makedirs(file_path, exist_ok=True)
                self._append_output(f"已创建保存目录: {file_path}")
            except OSError as e:
                log_method_result("as5pm_pull_full_log_action", False, str(e))
                self._append_output(f"创建保存目录失败: {e}")
                return

        from Function_Moudle.as5pm_threads import AS5PMFullLogPullThread
        self.full_log_pull_thread = AS5PMFullLogPullThread(
            self._get_selected_device(),
            file_path,
            connection_mode=self._get_connection_mode(),
            u2_device=self._get_u2_device() if self._get_connection_mode() == 'u2' else None
        )
        self._connect_thread_signals(self.full_log_pull_thread)
        self.full_log_pull_thread.start()
        log_method_result("as5pm_pull_full_log_action", True, "全量日志拉取线程已启动")