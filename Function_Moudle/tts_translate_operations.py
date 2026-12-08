#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TTS 翻译操作管理器 - 设备TTS文本获取、翻译、PC端语音播报

对应 UI 页 tab_tts_translate，功能链路：
1. 设备TTS获取：adb root + cat 设备TTS文本文件 → 解析展示 → 翻译最新一条（英→中）
2. 文本翻译播报：输入文本 → 翻译（方向可选）→ 译文可编辑 → 合成语音 → PC端播放
后端支持在线服务（默认）与 lopatnov/translate gRPC 自托管服务，配置持久化。
"""

from PyQt6 import QtWidgets
from PyQt6.QtCore import QUrl

from logger_manager import get_logger, log_button_click, log_method_result

logger = get_logger("ADBTools.TtsTranslateOperations")

# 翻译方向选项：(显示文本, 源语言, 目标语言)
DIRECTIONS = [
    ("中文 → 英文", "zh", "en"),
    ("英文 → 中文", "en", "zh"),
    ("自动检测 → 中文", "auto", "zh"),
]

# 后端选项：(显示文本, 配置值)
BACKENDS = [
    ("在线服务（免费翻译接口 + edge-tts）", "online"),
    ("lopatnov/translate（gRPC 自托管）", "grpc"),
]


class TtsTranslateOperationsManager:
    """TTS 翻译功能管理器"""

    def __init__(self, main_window):
        self.main_window = main_window
        self._device_entries = []  # 最近一次获取的设备TTS记录 [(时间戳, 文本), ...]
        self._player = None
        self._audio_output = None
        self._tts_tab_page = None
        self._pending_device_text = None  # 监听翻译排队：翻译线程忙时暂存最新待译文本
        self._monitor_restart_pending = False  # 旧监听线程退出后需重启（设备切换/快速重开开关）
        self._init_controls()

    # ==================== 初始化 ====================

    def _init_controls(self):
        """查找控件并连接信号（控件缺失时跳过，不影响其他功能）"""
        from config_manager import config_manager
        mw = self.main_window
        try:
            self.tts_device_path = mw.findChild(QtWidgets.QLineEdit, 'tts_device_path')
            self.tts_fetch_button = mw.findChild(QtWidgets.QPushButton, 'tts_fetch_button')
            self.tts_device_text = mw.findChild(QtWidgets.QTextEdit, 'tts_device_text')
            self.tts_translate_device_button = mw.findChild(QtWidgets.QPushButton, 'tts_translate_device_button')
            self.tts_device_translated = mw.findChild(QtWidgets.QLineEdit, 'tts_device_translated')
            self.tts_input_text = mw.findChild(QtWidgets.QTextEdit, 'tts_input_text')
            self.tts_direction_combo = mw.findChild(QtWidgets.QComboBox, 'tts_direction_combo')
            self.tts_translate_button = mw.findChild(QtWidgets.QPushButton, 'tts_translate_button')
            self.tts_translated_result = mw.findChild(QtWidgets.QLineEdit, 'tts_translated_result')
            self.tts_voice_combo = mw.findChild(QtWidgets.QComboBox, 'tts_voice_combo')
            self.tts_speak_button = mw.findChild(QtWidgets.QPushButton, 'tts_speak_button')
            self.tts_stop_button = mw.findChild(QtWidgets.QPushButton, 'tts_stop_button')
            self.tts_audio_device_combo = mw.findChild(QtWidgets.QComboBox, 'tts_audio_device_combo')
            self.tts_audio_device_refresh_button = mw.findChild(QtWidgets.QPushButton, 'tts_audio_device_refresh_button')
            self.tts_backend_combo = mw.findChild(QtWidgets.QComboBox, 'tts_backend_combo')
            self.tts_grpc_address = mw.findChild(QtWidgets.QLineEdit, 'tts_grpc_address')
            self.tts_monitor_checkbox = mw.findChild(QtWidgets.QCheckBox, 'tts_monitor_checkbox')

            # 从配置恢复 UI 状态
            if self.tts_device_path:
                self.tts_device_path.setText(config_manager.get(
                    'tts_translate.device_tts_path',
                    '/data/user/0/com.saicmotor.voiceservice/files/mgvoice/auotest/tts'))
            if self.tts_backend_combo:
                backend_value = config_manager.get('tts_translate.backend', 'online')
                for i, (_label, value) in enumerate(BACKENDS):
                    if value == backend_value:
                        self.tts_backend_combo.setCurrentIndex(i)
                        break
            if self.tts_grpc_address:
                self.tts_grpc_address.setText(
                    config_manager.get('tts_translate.grpc_address', 'localhost:5100'))
            self._populate_online_voices(self._current_target_lang())
            self._populate_audio_devices()

            # 信号连接（控件判空必须用 is not None：QComboBox 实现 __len__，空下拉框布尔值为 False）
            if self.tts_fetch_button is not None:
                self.tts_fetch_button.clicked.connect(self.fetch_device_tts)
            if self.tts_translate_device_button is not None:
                self.tts_translate_device_button.clicked.connect(self.translate_device_tts)
            if self.tts_translate_button is not None:
                self.tts_translate_button.clicked.connect(self.translate_input_text)
            if self.tts_speak_button is not None:
                self.tts_speak_button.clicked.connect(self.synthesize_and_play)
            if self.tts_stop_button is not None:
                self.tts_stop_button.clicked.connect(self.stop_play)
            if self.tts_direction_combo is not None:
                self.tts_direction_combo.currentIndexChanged.connect(self._on_direction_changed)
            if self.tts_backend_combo is not None:
                self.tts_backend_combo.currentIndexChanged.connect(self._on_backend_changed)
            if self.tts_grpc_address is not None:
                self.tts_grpc_address.editingFinished.connect(self._save_grpc_address)
            if self.tts_voice_combo is not None:
                self.tts_voice_combo.currentTextChanged.connect(self._save_voice)
            if self.tts_audio_device_combo is not None:
                self.tts_audio_device_combo.currentIndexChanged.connect(self._on_audio_device_changed)
            if self.tts_audio_device_refresh_button is not None:
                self.tts_audio_device_refresh_button.clicked.connect(self._populate_audio_devices)
            if self.tts_device_path is not None:
                self.tts_device_path.editingFinished.connect(self._save_device_path)
            if self.tts_monitor_checkbox is not None:
                self.tts_monitor_checkbox.stateChanged.connect(self._on_monitor_toggled)
            # 设备切换时若正在监听，重启监听线程以跟随新设备
            mw.ComboxButton.textActivated.connect(self._on_device_changed_for_monitor)

            # 初始化后端相关控件状态
            self._on_backend_changed(self.tts_backend_combo.currentIndex() if self.tts_backend_combo is not None else 0)

            # 切换到TTS翻译页时自动适当放大主窗口
            self._tts_tab_page = mw.findChild(QtWidgets.QWidget, 'tab_tts_translate')
            tab_widget = mw.findChild(QtWidgets.QTabWidget, 'tabWidget')
            if tab_widget is not None:
                tab_widget.currentChanged.connect(self._on_tab_changed)
        except Exception as e:
            logger.warning(f"初始化TTS翻译Tab控件失败: {e}")

    def _append(self, message):
        self.main_window.textBrowser.append(message)

    def _on_tab_changed(self, index):
        """切换到TTS翻译页时适当自动放大主窗口

        只放大不缩小（避免反复切换时窗口累积变化），
        目标尺寸不超过屏幕可用区域，最大化状态下不干预。
        """
        mw = self.main_window
        tab_widget = mw.findChild(QtWidgets.QTabWidget, 'tabWidget')
        if tab_widget is None or self._tts_tab_page is None:
            return
        if tab_widget.widget(index) is not self._tts_tab_page:
            return
        if mw.isMaximized():
            return

        target_w, target_h = 1200, 850  # 【修改此处】进入TTS页时主窗口目标最小尺寸（px，只放大不缩小）
        screen = mw.screen() or QtWidgets.QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            target_w = min(target_w, avail.width())
            target_h = min(target_h, avail.height())
        new_w = max(mw.width(), target_w)
        new_h = max(mw.height(), target_h)
        if new_w == mw.width() and new_h == mw.height():
            return
        # 放大后保持窗口在屏幕可用区域内
        pos = mw.pos()
        if screen is not None:
            new_x = max(avail.left(), min(pos.x(), avail.right() - new_w + 1))
            new_y = max(avail.top(), min(pos.y(), avail.bottom() - new_h + 1))
        else:
            new_x, new_y = pos.x(), pos.y()
        mw.setGeometry(new_x, new_y, new_w, new_h)
        logger.info(f"切换到TTS翻译页，主窗口自动调整为 {new_w}x{new_h}")

    def get_selected_device(self):
        return self.main_window.ComboxButton.currentText()

    def get_new_device_lst(self):
        from adb_utils import adb_utils
        return adb_utils.get_device_list()

    def _current_direction(self):
        idx = self.tts_direction_combo.currentIndex() if self.tts_direction_combo is not None else 0
        if 0 <= idx < len(DIRECTIONS):
            return DIRECTIONS[idx]
        return DIRECTIONS[0]

    def _current_target_lang(self):
        return self._current_direction()[2]

    def _current_backend(self):
        idx = self.tts_backend_combo.currentIndex() if self.tts_backend_combo is not None else 0
        if 0 <= idx < len(BACKENDS):
            return BACKENDS[idx][1]
        return 'online'

    @staticmethod
    def _thread_busy(thread):
        return thread is not None and thread.isRunning()

    # ==================== 设备TTS获取与翻译 ====================

    def fetch_device_tts(self):
        """从设备读取TTS播报文本文件"""
        log_button_click("tts_fetch_button", "获取设备TTS文本")
        device_id = self.get_selected_device()
        if device_id not in self.get_new_device_lst():
            log_method_result("fetch_device_tts", False, "设备未连接")
            self._append("设备未连接！")
            return
        if self._thread_busy(getattr(self.main_window, 'tts_fetch_thread', None)):
            self._append("正在获取设备TTS文本，请稍候...")
            return

        tts_path = self.tts_device_path.text().strip() if self.tts_device_path else ''
        if not tts_path:
            self._append("设备TTS文件路径不能为空！")
            return
        self._save_device_path()

        try:
            from Function_Moudle.tts_translate_threads import TtsFetchThread
            connection_mode = getattr(self.main_window, 'connection_mode', 'adb') or 'adb'
            u2_device = getattr(self.main_window, 'd', None)
            self.main_window.tts_fetch_thread = TtsFetchThread(
                device_id=device_id,
                tts_file_path=tts_path,
                connection_mode=connection_mode,
                u2_device=u2_device,
            )
            thread = self.main_window.tts_fetch_thread
            thread.progress_signal.connect(self._append)
            thread.error_signal.connect(self._append)
            thread.tts_entries_signal.connect(self._on_device_entries)
            thread.start()
            log_method_result("fetch_device_tts", True, "获取线程已启动")
        except Exception as e:
            log_method_result("fetch_device_tts", False, str(e))
            self._append(f"启动获取设备TTS文本线程失败: {e}")

    def _on_device_entries(self, entries):
        """展示设备TTS记录"""
        self._device_entries = entries or []
        if self.tts_device_text:
            if self._device_entries:
                lines = [f"[{ts}] {text}" if ts else text for ts, text in self._device_entries]
                self.tts_device_text.setPlainText("\n".join(lines))
            else:
                self.tts_device_text.clear()

    def translate_device_tts(self):
        """翻译最新一条设备TTS文本（英→中）"""
        log_button_click("tts_translate_device_button", "翻译设备TTS文本")
        if not self._device_entries:
            self._append("请先获取设备TTS文本！")
            return
        self._start_device_translate(self._device_entries[-1][1])

    def _start_device_translate(self, text):
        """启动设备TTS翻译线程；线程忙时暂存待译文本，完成后自动续译"""
        if self._thread_busy(getattr(self.main_window, 'tts_device_translate_thread', None)):
            self._pending_device_text = text
            return
        self._append(f"翻译TTS文本: {text}")
        try:
            from Function_Moudle.tts_translate_threads import TtsTranslateThread
            self.main_window.tts_device_translate_thread = TtsTranslateThread(
                text=text, source_lang='en', target_lang='zh')
            thread = self.main_window.tts_device_translate_thread
            thread.progress_signal.connect(self._append)
            thread.error_signal.connect(self._append)
            thread.translated_signal.connect(self._on_device_translated)
            thread.finished_signal.connect(self._on_device_translate_finished)
            thread.start()
            log_method_result("translate_device_tts", True, "翻译线程已启动")
        except Exception as e:
            log_method_result("translate_device_tts", False, str(e))
            self._append(f"启动设备TTS翻译线程失败: {e}")

    def _on_device_translate_finished(self):
        """翻译完成后若有排队的待译文本（监听期间连续新增）则续译"""
        pending = self._pending_device_text
        if pending:
            self._pending_device_text = None
            self._start_device_translate(pending)

    def _on_device_translated(self, translated):
        if self.tts_device_translated:
            self.tts_device_translated.setText(translated)
        self._append(f"设备TTS译文: {translated}")

    # ==================== 持续监听开关 ====================

    def _on_monitor_toggled(self, _state):
        """持续监听开关：勾选启动轮询线程，取消勾选停止"""
        if self.tts_monitor_checkbox is None:
            return
        log_button_click("tts_monitor_checkbox", "持续监听开关",
                         f"checked={self.tts_monitor_checkbox.isChecked()}")
        if self.tts_monitor_checkbox.isChecked():
            self.start_monitor()
        else:
            self.stop_monitor()

    def start_monitor(self):
        """启动持续监听线程（轮询间隔读配置 tts_translate.monitor_interval）"""
        from config_manager import config_manager
        device_id = self.get_selected_device()
        if device_id not in self.get_new_device_lst():
            self._append("设备未连接，无法开启持续监听！")
            self._set_monitor_checked(False)
            return
        tts_path = self.tts_device_path.text().strip() if self.tts_device_path is not None else ''
        if not tts_path:
            self._append("设备TTS文件路径不能为空！")
            self._set_monitor_checked(False)
            return

        old = getattr(self.main_window, 'tts_monitor_thread', None)
        if self._thread_busy(old):
            # 旧线程还在退出中（快速重开/设备切换）：取消后等它结束再重启
            old.cancel()
            self._monitor_restart_pending = True
            return

        try:
            from Function_Moudle.tts_translate_threads import TtsMonitorThread
            connection_mode = getattr(self.main_window, 'connection_mode', 'adb') or 'adb'
            u2_device = getattr(self.main_window, 'd', None)
            interval = config_manager.get('tts_translate.monitor_interval', 3)
            self.main_window.tts_monitor_thread = TtsMonitorThread(
                device_id=device_id,
                tts_file_path=tts_path,
                connection_mode=connection_mode,
                u2_device=u2_device,
                interval=interval,
            )
            thread = self.main_window.tts_monitor_thread
            thread.progress_signal.connect(self._append)
            thread.error_signal.connect(self._append)
            thread.tts_entries_signal.connect(self._on_device_entries)
            thread.new_entries_signal.connect(self._on_monitor_new_entries)
            thread.finished_signal.connect(self._on_monitor_finished)
            thread.start()
            log_method_result("start_monitor", True, "监听线程已启动")
        except Exception as e:
            log_method_result("start_monitor", False, str(e))
            self._append(f"启动持续监听线程失败: {e}")
            self._set_monitor_checked(False)

    def stop_monitor(self):
        """停止持续监听（非阻塞取消，线程在下一检查点退出）"""
        thread = getattr(self.main_window, 'tts_monitor_thread', None)
        if self._thread_busy(thread):
            thread.cancel()
            log_method_result("stop_monitor", True, "监听取消请求已发送")

    def _on_monitor_new_entries(self, entries):
        """监听到新增TTS记录：刷新展示并自动翻译最新一条"""
        if not entries:
            return
        latest = entries[-1][1]
        self._append(f"监听到新TTS播报（{len(entries)} 条新增）: {latest}")
        self._start_device_translate(latest)

    def _on_monitor_finished(self):
        """监听线程退出：需重启则重启，否则同步开关状态（异常自动停止场景）"""
        if self._monitor_restart_pending:
            self._monitor_restart_pending = False
            if self.tts_monitor_checkbox is not None and self.tts_monitor_checkbox.isChecked():
                self.start_monitor()
            return
        if self.tts_monitor_checkbox is not None and self.tts_monitor_checkbox.isChecked():
            # 线程自行退出（如连续失败自动停止）：同步取消勾选
            self._set_monitor_checked(False)

    def _on_device_changed_for_monitor(self, _text):
        """设备切换时重启监听以跟随新设备"""
        if self.tts_monitor_checkbox is None or not self.tts_monitor_checkbox.isChecked():
            return
        thread = getattr(self.main_window, 'tts_monitor_thread', None)
        if self._thread_busy(thread):
            thread.cancel()
            self._monitor_restart_pending = True
        else:
            self.start_monitor()

    def _set_monitor_checked(self, checked):
        """同步开关状态（阻塞信号避免递归触发开关逻辑）"""
        if self.tts_monitor_checkbox is None:
            return
        self.tts_monitor_checkbox.blockSignals(True)
        self.tts_monitor_checkbox.setChecked(checked)
        self.tts_monitor_checkbox.blockSignals(False)

    # ==================== 输入文本翻译与播报 ====================

    def translate_input_text(self):
        """翻译输入框文本，结果写入可编辑译文框"""
        log_button_click("tts_translate_button", "翻译输入文本")
        text = self.tts_input_text.toPlainText().strip() if self.tts_input_text else ''
        if not text:
            self._append("请输入要翻译的文本！")
            return
        if self._thread_busy(getattr(self.main_window, 'tts_translate_thread', None)):
            self._append("正在翻译，请稍候...")
            return

        _label, source_lang, target_lang = self._current_direction()
        try:
            from Function_Moudle.tts_translate_threads import TtsTranslateThread
            self.main_window.tts_translate_thread = TtsTranslateThread(
                text=text, source_lang=source_lang, target_lang=target_lang)
            thread = self.main_window.tts_translate_thread
            thread.progress_signal.connect(self._append)
            thread.error_signal.connect(self._append)
            thread.translated_signal.connect(self._on_input_translated)
            thread.start()
            log_method_result("translate_input_text", True, "翻译线程已启动")
        except Exception as e:
            log_method_result("translate_input_text", False, str(e))
            self._append(f"启动翻译线程失败: {e}")

    def _on_input_translated(self, translated):
        if self.tts_translated_result:
            self.tts_translated_result.setText(translated)
        self._append(f"译文: {translated}")

    def synthesize_and_play(self):
        """合成译文语音并在PC端播放"""
        log_button_click("tts_speak_button", "合成并播放TTS")
        text = self.tts_translated_result.text().strip() if self.tts_translated_result else ''
        if not text:
            self._append("译文为空，请先翻译文本（也可直接在译文框输入要播报的内容）！")
            return
        if self._thread_busy(getattr(self.main_window, 'tts_synthesize_thread', None)):
            self._append("正在合成语音，请稍候...")
            return

        lang = self._current_target_lang()
        voice = self.tts_voice_combo.currentText().strip() if self.tts_voice_combo is not None else ''
        # 先停止旧播放并清空源：释放旧音频文件句柄，
        # 避免合成写入时文件被占用，也避免播放器同 URL 缓存旧音频
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
        try:
            from Function_Moudle.tts_translate_threads import TtsSynthesizeThread
            self.main_window.tts_synthesize_thread = TtsSynthesizeThread(
                text=text, lang=lang, voice=voice)
            thread = self.main_window.tts_synthesize_thread
            thread.progress_signal.connect(self._append)
            thread.error_signal.connect(self._append)
            thread.audio_ready_signal.connect(self._play_audio)
            thread.start()
            log_method_result("synthesize_and_play", True, "合成线程已启动")
        except Exception as e:
            log_method_result("synthesize_and_play", False, str(e))
            self._append(f"启动语音合成线程失败: {e}")

    def _play_audio(self, audio_path):
        """PC端播放音频文件（QMediaPlayer，主线程调用）"""
        try:
            from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
            if self._player is None:
                self._player = QMediaPlayer(self.main_window)
                self._audio_output = QAudioOutput(self.main_window)
                self._player.setAudioOutput(self._audio_output)
                self._player.errorOccurred.connect(self._on_player_error)
                self._apply_audio_device()
            self._player.stop()
            # 清空旧源再设新源：确保重新加载文件内容（同 URL 不会触发重载）
            self._player.setSource(QUrl())
            self._player.setSource(QUrl.fromLocalFile(audio_path))
            self._player.play()
            self._append(f"正在PC端播放: {audio_path}")
        except Exception as e:
            self._append(f"PC端播放失败: {e}")

    def _on_player_error(self, error, error_string):
        self._append(f"播放器错误: {error_string}")

    def stop_play(self):
        """停止PC端播放"""
        log_button_click("tts_stop_button", "停止播放")
        if self._player is not None:
            self._player.stop()
            self._append("已停止播放")

    # ==================== 播放设备选择 ====================

    def _populate_audio_devices(self):
        """枚举系统音频输出设备填充下拉框，恢复配置中的选择（无则用系统默认）"""
        if self.tts_audio_device_combo is None:
            return
        from PyQt6.QtMultimedia import QMediaDevices
        from config_manager import config_manager
        devices = QMediaDevices.audioOutputs()
        default_dev = QMediaDevices.defaultAudioOutput()
        saved_id = config_manager.get('tts_translate.audio_device_id', '')
        # 赋初值前阻塞信号，避免触发选择回调级联
        self.tts_audio_device_combo.blockSignals(True)
        self.tts_audio_device_combo.clear()
        select_idx = 0
        for i, dev in enumerate(devices):
            self.tts_audio_device_combo.addItem(dev.description(), bytes(dev.id()))
            if bytes(dev.id()) == saved_id.encode('utf-8') or (
                    not saved_id and default_dev is not None and dev.id() == default_dev.id()):
                select_idx = i
        if self.tts_audio_device_combo.count() > 0:
            self.tts_audio_device_combo.setCurrentIndex(select_idx)
        self.tts_audio_device_combo.blockSignals(False)

    def _selected_audio_device(self):
        """当前下拉框选中的音频输出设备（未选中/设备已移除时返回 None 用系统默认）"""
        if self.tts_audio_device_combo is None or self.tts_audio_device_combo.count() == 0:
            return None
        from PyQt6.QtMultimedia import QMediaDevices
        selected_id = self.tts_audio_device_combo.currentData()
        for dev in QMediaDevices.audioOutputs():
            if bytes(dev.id()) == selected_id:
                return dev
        return None

    def _apply_audio_device(self):
        """将选中设备应用到音频输出（播放器已创建时调用）"""
        if self._audio_output is None:
            return
        dev = self._selected_audio_device()
        if dev is not None:
            self._audio_output.setDevice(dev)

    def _on_audio_device_changed(self, _index):
        """切换播放设备：立即应用并持久化（设备ID，重命名/重启后仍可恢复）"""
        from config_manager import config_manager
        self._apply_audio_device()
        if self.tts_audio_device_combo is not None and self.tts_audio_device_combo.count() > 0:
            device_id = bytes(self.tts_audio_device_combo.currentData() or b'').decode('utf-8', 'replace')
            config_manager.set('tts_translate.audio_device_id', device_id)
            self._append(f"播放设备已切换: {self.tts_audio_device_combo.currentText()}")

    # ==================== 后端与音色 ====================

    def _on_direction_changed(self, _index):
        """翻译方向变化时刷新在线音色列表"""
        if self._current_backend() == 'online':
            self._populate_online_voices(self._current_target_lang())

    def _on_backend_changed(self, _index):
        """后端切换：持久化配置，gRPC 模式下查询服务音色"""
        from config_manager import config_manager
        backend_value = self._current_backend()
        config_manager.set('tts_translate.backend', backend_value)
        if self.tts_grpc_address:
            self.tts_grpc_address.setEnabled(backend_value == 'grpc')

        if backend_value == 'grpc':
            address = self.tts_grpc_address.text().strip() if self.tts_grpc_address else 'localhost:5100'
            if self._thread_busy(getattr(self.main_window, 'tts_grpc_voices_thread', None)):
                return
            try:
                from Function_Moudle.tts_translate_threads import TtsGrpcVoicesThread
                self.main_window.tts_grpc_voices_thread = TtsGrpcVoicesThread(address)
                thread = self.main_window.tts_grpc_voices_thread
                thread.progress_signal.connect(self._append)
                thread.error_signal.connect(self._append)
                thread.voices_signal.connect(self._on_grpc_voices)
                thread.start()
            except Exception as e:
                self._append(f"查询gRPC音色失败: {e}")
        else:
            self._populate_online_voices(self._current_target_lang())

    def _on_grpc_voices(self, voices):
        """用服务端返回的音色列表填充音色下拉框"""
        if self.tts_voice_combo is None:
            return
        self.tts_voice_combo.blockSignals(True)
        self.tts_voice_combo.clear()
        self.tts_voice_combo.addItems(voices or [])
        self.tts_voice_combo.blockSignals(False)
        self._append(f"gRPC服务可用音色 {len(voices or [])} 个" if voices else "gRPC服务未返回可用音色")

    def _populate_online_voices(self, lang):
        """按目标语言填充 edge-tts 在线音色，并恢复配置中的选择"""
        from config_manager import config_manager
        from Function_Moudle.tts_translate_backend import ONLINE_VOICES
        if self.tts_voice_combo is None:
            return
        voices = ONLINE_VOICES.get(lang, ONLINE_VOICES['en'])
        saved = config_manager.get(f'tts_translate.voice_{lang}', '')
        self.tts_voice_combo.blockSignals(True)
        self.tts_voice_combo.clear()
        self.tts_voice_combo.addItems(voices)
        if saved in voices:
            self.tts_voice_combo.setCurrentText(saved)
        self.tts_voice_combo.blockSignals(False)

    def _save_voice(self, voice):
        """持久化当前目标语言的音色选择（仅在线音色）"""
        from config_manager import config_manager
        from Function_Moudle.tts_translate_backend import ONLINE_VOICES
        lang = self._current_target_lang()
        if voice and voice in ONLINE_VOICES.get(lang, []):
            config_manager.set(f'tts_translate.voice_{lang}', voice)

    def _save_grpc_address(self):
        from config_manager import config_manager
        if self.tts_grpc_address:
            config_manager.set('tts_translate.grpc_address', self.tts_grpc_address.text().strip())

    def _save_device_path(self):
        from config_manager import config_manager
        if self.tts_device_path:
            config_manager.set('tts_translate.device_tts_path', self.tts_device_path.text().strip())