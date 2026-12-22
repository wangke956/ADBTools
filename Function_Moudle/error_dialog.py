from PyQt6.QtWidgets import QDialog, QMessageBox
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6 import uic
from enum import Enum
from typing import Optional

from app_paths import find_resource


class ErrorLevel(Enum):
    """错误级别枚举"""
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class ErrorDialog(QDialog):
    """错误提示对话框"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_ui()
    
    def _init_ui(self):
        """初始化UI（UI 结构定义在 error_dialog.ui）"""
        uic.loadUi(find_resource('error_dialog.ui'), self)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        # 按钮信号连接
        self.help_button.clicked.connect(self._show_help)
        self.copy_button.clicked.connect(self._copy_to_clipboard)
        self.ok_button.clicked.connect(self.accept)
    
    def show_error(self, title: str, message: str, details: Optional[str] = None, 
                   level: ErrorLevel = ErrorLevel.ERROR):
        """显示错误信息"""
        self.title_label.setText(title)
        self.details_text.setPlainText(message)
        
        # 设置图标
        self._set_icon(level)
        
        # 显示对话框
        return self.exec()
    
    def _set_icon(self, level: ErrorLevel):
        """设置图标"""
        icon_path = None
        
        if level == ErrorLevel.INFO:
            icon_path = "icons/info.png"
        elif level == ErrorLevel.WARNING:
            icon_path = "icons/warning.png"
        elif level == ErrorLevel.ERROR:
            icon_path = "icons/error.png"
        elif level == ErrorLevel.CRITICAL:
            icon_path = "icons/critical.png"
        
        if icon_path and os.path.exists(icon_path):
            pixmap = QPixmap(icon_path).scaled(48, 48, Qt.AspectRatioMode.KeepAspectRatio)
            self.icon_label.setPixmap(pixmap)
        else:
            # 使用系统图标
            if level == ErrorLevel.INFO:
                icon = QMessageBox.Icon.Information
            elif level == ErrorLevel.WARNING:
                icon = QMessageBox.Icon.Warning
            elif level == ErrorLevel.ERROR:
                icon = QMessageBox.Icon.Critical
            else:
                icon = QMessageBox.Icon.Critical
            
            qbox = QMessageBox(self)
            qbox.setIcon(icon)
            pixmap = qbox.iconPixmap()
            self.icon_label.setPixmap(pixmap.scaled(48, 48, Qt.AspectRatioMode.KeepAspectRatio))
    
    def _show_help(self):
        """显示帮助信息（UI 结构与静态帮助文本定义在 error_help_dialog.ui）"""
        help_dialog = QDialog(self)
        uic.loadUi(find_resource('error_help_dialog.ui'), help_dialog)
        help_dialog.ok_button.clicked.connect(help_dialog.accept)
        help_dialog.exec()
    
    def _copy_to_clipboard(self):
        """复制错误信息到剪贴板"""
        clipboard = QApplication.clipboard()
        clipboard.setText(self.details_text.toPlainText())


# 简化的错误提示函数
def show_error_dialog(parent, title: str, message: str, details: Optional[str] = None, 
                     level: ErrorLevel = ErrorLevel.ERROR):
    """显示错误对话框"""
    dialog = ErrorDialog(parent)
    return dialog.show_error(title, message, details, level)


def show_info_message(parent, title: str, message: str):
    """显示信息提示"""
    return show_error_dialog(parent, title, message, level=ErrorLevel.INFO)


def show_warning_message(parent, title: str, message: str):
    """显示警告提示"""
    return show_error_dialog(parent, title, message, level=ErrorLevel.WARNING)


def show_error_message(parent, title: str, message: str):
    """显示错误提示"""
    return show_error_dialog(parent, title, message, level=ErrorLevel.ERROR)


def show_critical_message(parent, title: str, message: str):
    """显示严重错误提示"""
    return show_error_dialog(parent, title, message, level=ErrorLevel.CRITICAL)


import os
from PyQt6.QtWidgets import QApplication
