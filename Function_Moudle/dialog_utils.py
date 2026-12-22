#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对话框工具类 - 提供可复用的对话框组件"""

import os
from PyQt6.QtWidgets import (
    QDialog, QListWidgetItem, QFileDialog, QMessageBox
)
from PyQt6.QtCore import Qt
from PyQt6 import uic
from app_paths import find_resource
from Function_Moudle.dialog_styles import apply_dialog_style


class ApkMultiSelectDialog(QDialog):
    """APK文件多选对话框"""
    
    def __init__(self, parent, folder_path, title="选择APK文件"):
        super().__init__(parent)
        self._dialog_title = title
        self.setWindowTitle(title)
        self.resize(600, 400)
        self.selected_files = []
        self.folder_path = folder_path
        
        # 应用统一样式
        apply_dialog_style(self)
        
        # 获取APK文件列表
        self.apk_files = [f for f in os.listdir(folder_path) if f.endswith('.apk')]
        
        self._init_ui()
    
    def _init_ui(self):
        """初始化UI（UI 结构定义在 apk_select_dialog.ui）"""
        uic.loadUi(find_resource('apk_select_dialog.ui'), self)
        # loadUi 会重置窗口标题，恢复调用方自定义标题
        self.setWindowTitle(self._dialog_title)

        # 标题计数与 APK 条目运行时填充
        self.title_label.setText(f"从 {len(self.apk_files)} 个APK文件中选择:")
        for apk_file in self.apk_files:
            item = QListWidgetItem(apk_file)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.file_list.addItem(item)

        # 按钮信号连接
        self.select_all_btn.clicked.connect(self._select_all)
        self.invert_btn.clicked.connect(self._invert_selection)
        self.clear_btn.clicked.connect(self._clear_selection)
        self.confirm_btn.clicked.connect(self.accept)
        self.cancel_btn.clicked.connect(self.reject)
    
    def _select_all(self):
        """全选"""
        for i in range(self.file_list.count()):
            self.file_list.item(i).setCheckState(Qt.CheckState.Checked)
    
    def _invert_selection(self):
        """反选"""
        for i in range(self.file_list.count()):
            item = self.file_list.item(i)
            item.setCheckState(Qt.CheckState.Checked if item.checkState() == Qt.CheckState.Unchecked else Qt.CheckState.Unchecked)
    
    def _clear_selection(self):
        """清空选择"""
        for i in range(self.file_list.count()):
            self.file_list.item(i).setCheckState(Qt.CheckState.Unchecked)
    
    def get_selected_files(self):
        """获取选中的文件列表"""
        selected = []
        for i in range(self.file_list.count()):
            if self.file_list.item(i).checkState() == Qt.CheckState.Checked:
                selected.append(self.file_list.item(i).text())
        return selected
    
    @staticmethod
    def select_apk_files(parent, title="选择APK文件"):
        """
        静态方法：弹出文件夹选择对话框，然后显示APK多选对话框
        
        Args:
            parent: 父窗口
            title: 对话框标题
            
        Returns:
            tuple: (folder_path, selected_files) 或 (None, None)
        """
        # 选择文件夹
        folder_path = QFileDialog.getExistingDirectory(
            parent,
            "选择APK文件所在文件夹",
            "."
        )
        
        if not folder_path:
            return None, None
        
        # 检查是否有APK文件
        apk_files = [f for f in os.listdir(folder_path) if f.endswith('.apk')]
        if not apk_files:
            QMessageBox.warning(parent, "未找到APK文件", f"在 {folder_path} 中未找到任何APK文件")
            return None, None
        
        # 显示多选对话框
        dialog = ApkMultiSelectDialog(parent, folder_path, title)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected_files = dialog.get_selected_files()
            if not selected_files:
                QMessageBox.warning(parent, "未选择文件", "请至少选择一个APK文件")
                return folder_path, None
            return folder_path, selected_files
        
        return folder_path, None


class ConfirmDialog:
    """确认对话框工具类"""
    
    @staticmethod
    def confirm(parent, title, message, default_no=True):
        """
        显示确认对话框
        
        Args:
            parent: 父窗口
            title: 对话框标题
            message: 提示信息
            default_no: 默认选择No
            
        Returns:
            bool: 用户是否确认
        """
        default_button = QMessageBox.StandardButton.No if default_no else QMessageBox.StandardButton.Yes
        reply = QMessageBox.question(
            parent,
            title,
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            default_button
        )
        return reply == QMessageBox.StandardButton.Yes
    
    @staticmethod
    def info(parent, title, message):
        """显示信息对话框"""
        QMessageBox.information(parent, title, message)
    
    @staticmethod
    def warning(parent, title, message):
        """显示警告对话框"""
        QMessageBox.warning(parent, title, message)
