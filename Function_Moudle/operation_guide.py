from PyQt6.QtWidgets import QDialog
from PyQt6.QtCore import Qt
from PyQt6 import uic
from typing import List, Dict, Any, Optional

from app_paths import find_resource


class GuideStep:
    """引导步骤类"""
    
    def __init__(self, title: str, description: str, tips: Optional[str] = None):
        self.title = title
        self.description = description
        self.tips = tips
        self.completed = False


class OperationGuide(QDialog):
    """操作引导对话框"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.steps: List[GuideStep] = []
        self.current_step = 0
        self._init_ui()
    
    def _init_ui(self):
        """初始化UI（UI 结构定义在 operation_guide.ui）"""
        uic.loadUi(find_resource('operation_guide.ui'), self)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        # 初始可见性运行时控制（提示区与完成按钮默认隐藏）
        self.tips_text.setVisible(False)
        self.finish_button.setVisible(False)

        # 按钮信号连接
        self.prev_button.clicked.connect(self._previous_step)
        self.next_button.clicked.connect(self._next_step)
        self.finish_button.clicked.connect(self.accept)
    
    def add_step(self, title: str, description: str, tips: Optional[str] = None) -> None:
        """添加引导步骤"""
        step = GuideStep(title, description, tips)
        self.steps.append(step)
    
    def start(self) -> int:
        """开始引导"""
        if not self.steps:
            return QDialog.DialogCode.Rejected
        
        self.current_step = 0
        self._update_ui()
        return self.exec()
    
    def _update_ui(self):
        """更新UI"""
        if 0 <= self.current_step < len(self.steps):
            step = self.steps[self.current_step]
            
            # 更新标题
            self.title_label.setText(f"步骤 {self.current_step + 1}/{len(self.steps)}: {step.title}")
            
            # 更新描述
            self.description_text.setPlainText(step.description)
            
            # 更新提示
            if step.tips:
                self.tips_text.setPlainText(f"💡 提示：{step.tips}")
                self.tips_text.setVisible(True)
            else:
                self.tips_text.setVisible(False)
            
            # 更新进度条
            progress = int((self.current_step + 1) / len(self.steps) * 100)
            self.progress_bar.setValue(progress)
            
            # 更新按钮状态
            self.prev_button.setEnabled(self.current_step > 0)
            
            if self.current_step == len(self.steps) - 1:
                self.next_button.setVisible(False)
                self.finish_button.setVisible(True)
            else:
                self.next_button.setVisible(True)
                self.finish_button.setVisible(False)
    
    def _previous_step(self):
        """上一步"""
        if self.current_step > 0:
            self.current_step -= 1
            self._update_ui()
    
    def _next_step(self):
        """下一步"""
        if self.current_step < len(self.steps) - 1:
            self.current_step += 1
            self._update_ui()


class QuickGuide(QDialog):
    """快速引导对话框"""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_ui()
    
    def _init_ui(self):
        """初始化UI（UI 结构与静态欢迎文本定义在 quick_guide.ui）"""
        uic.loadUi(find_resource('quick_guide.ui'), self)
        self.setWindowFlags(Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowCloseButtonHint)
        self.ok_button.clicked.connect(self.accept)


def show_quick_guide(parent) -> None:
    """显示快速入门引导"""
    guide = QuickGuide(parent)
    guide.exec()


def create_device_setup_guide(parent) -> OperationGuide:
    """创建设备设置引导"""
    guide = OperationGuide(parent)
    
    guide.add_step(
        "连接设备",
        "请确保您的Android设备已通过USB连接到电脑，并已开启USB调试模式。",
        "USB调试模式通常在开发者选项中开启"
    )
    
    guide.add_step(
        "刷新设备",
        "点击主界面的'刷新设备'按钮，系统将扫描并显示已连接的设备。",
        "如果设备未显示，请检查USB连接和驱动安装"
    )
    
    guide.add_step(
        "选择设备",
        "在设备列表中选择您要操作的设备。",
        "设备ID通常以字母和数字组成"
    )
    
    guide.add_step(
        "开始使用",
        "现在您可以使用各个功能模块进行设备操作了！",
        "建议先熟悉基本功能，再尝试高级功能"
    )
    
    return guide


def create_app_install_guide(parent) -> OperationGuide:
    """创建应用安装引导"""
    guide = OperationGuide(parent)
    
    guide.add_step(
        "选择APK文件",
        "点击'安装APK'按钮，选择要安装的APK文件。",
        "支持选择单个或多个APK文件"
    )
    
    guide.add_step(
        "开始安装",
        "点击'开始安装'按钮，系统将自动安装选中的APK文件。",
        "安装过程中请不要断开设备连接"
    )
    
    guide.add_step(
        "查看结果",
        "安装完成后，查看日志输出确认安装结果。",
        "失败时会显示详细错误信息"
    )
    
    return guide
