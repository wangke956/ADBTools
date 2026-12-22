#!/usr/bin/env python3
"""
u2重新初始化进度对话框 - 显示uiautomator2重新初始化的进度
"""

from PyQt6.QtWidgets import QDialog
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QTextCursor
from PyQt6 import uic
from logger_manager import get_logger
from app_paths import find_resource
from Function_Moudle.dialog_styles import apply_dialog_style, SUCCESS_STYLE, ERROR_STYLE

logger = get_logger("ADBTools.U2ReinitDialog")


class U2ReinitDialog(QDialog):
    """u2重新初始化进度对话框"""
    
    def __init__(self, parent=None):
        """
        初始化对话框
        
        Args:
            parent: 父窗口
        """
        super().__init__(parent)
        self.setWindowTitle("重新初始化 uiautomator2")
        self.setMinimumSize(500, 400)
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowTitleHint | Qt.WindowType.CustomizeWindowHint)
        
        # 应用统一样式
        apply_dialog_style(self)
        
        # 创建UI
        self._init_ui()
        
        logger.info("u2重新初始化对话框已创建")
    
    def _init_ui(self):
        """初始化UI（UI 结构定义在 u2_reinit_dialog.ui）"""
        uic.loadUi(find_resource('u2_reinit_dialog.ui'), self)
        self.close_button.clicked.connect(self.close)
    
    def add_progress(self, message):
        """
        添加进度信息
        
        Args:
            message: 进度消息
        """
        self.progress_text.append(message)
        # 自动滚动到底部
        cursor = self.progress_text.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.progress_text.setTextCursor(cursor)
        
        # 更新状态标签
        self.status_label.setText(message.split(":")[0].strip() if ":" in message else message)
        
        logger.debug(f"进度更新: {message}")
    
    def set_error(self, error_message):
        """
        设置错误信息
        
        Args:
            error_message: 错误消息
        """
        self.progress_text.append(f"\n[错误] {error_message}")
        self.progress_bar.setRange(0, 1)  # 停止进度条
        self.status_label.setText("初始化失败")
        self.status_label.setStyleSheet(ERROR_STYLE)
        self.close_button.setEnabled(True)
        
        logger.error(f"初始化失败: {error_message}")
    
    def set_success(self, success_message):
        """
        设置成功信息
        
        Args:
            success_message: 成功消息
        """
        self.progress_text.append(f"\n[成功] {success_message}")
        self.progress_bar.setRange(0, 1)  # 停止进度条
        self.progress_bar.setValue(1)
        self.status_label.setText("初始化成功")
        self.status_label.setStyleSheet(SUCCESS_STYLE)
        self.close_button.setEnabled(True)
        
        logger.info(f"初始化成功: {success_message}")
    
    def start(self):
        """开始初始化"""
        self.progress_text.clear()
        self.progress_bar.setRange(0, 0)  # 不确定进度
        self.status_label.setText("正在初始化...")
        self.status_label.setStyleSheet("")
        self.close_button.setEnabled(False)
        self.progress_text.append("=" * 50)
        self.progress_text.append("开始重新初始化 uiautomator2 服务")
        self.progress_text.append("=" * 50)
    
    def closeEvent(self, event):
        """关闭事件"""
        if self.close_button.isEnabled():
            event.accept()
        else:
            # 如果正在初始化，不允许关闭
            event.ignore()