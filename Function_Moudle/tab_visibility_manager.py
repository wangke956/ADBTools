#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""标签页可见性管理器 - 通过菜单选择性隐藏/显示标签页，并持久化到配置"""

from PyQt6.QtGui import QAction
from PyQt6.QtCore import Qt, QPoint
from PyQt6.QtWidgets import QMenu, QMessageBox

from logger_manager import get_logger, log_operation

logger = get_logger("ADBTools.TabVisibilityManager")


class TabVisibilityManager:
    """标签页可见性管理器

    - 在菜单栏添加"标签页"菜单，每个标签页对应一个可勾选菜单项（勾选=显示）
    - 同步隐藏/显示侧边栏对应的导航按钮
    - 使用 setTabVisible 隐藏标签页，保持索引不变，导航按钮索引映射不受影响
    - 隐藏状态按标签页 objectName 持久化到配置 ui.hidden_tabs，重启后自动恢复
    - 至少保留一个可见标签页；隐藏当前标签页时自动切换到第一个可见页
    """

    CONFIG_KEY = "ui.hidden_tabs"

    def __init__(self, main_window):
        """
        初始化标签页可见性管理器

        Args:
            main_window: 主窗口实例 (ADB_Mainwindow)
        """
        self.main_window = main_window
        self.tab_widget = getattr(main_window, 'tabWidget', None)
        self.tab_infos = []      # [(index, objectName, title), ...]
        self.tab_actions = {}    # objectName -> QAction
        self.hidden_names = set()

        if self.tab_widget is None:
            logger.warning("未找到 tabWidget，标签页可见性管理器不可用")
            return

        self._collect_tabs()
        self._load_hidden_names()
        self._init_menu()
        self._init_tabbar_context_menu()
        # 启动时应用已保存的隐藏状态（不重复写配置）
        self._apply_visibility()
        self._sync_menu_checks()

    # ---------- 初始化 ----------

    def _collect_tabs(self):
        """收集所有标签页的索引、objectName 和标题"""
        self.tab_infos = []
        for i in range(self.tab_widget.count()):
            widget = self.tab_widget.widget(i)
            name = widget.objectName() if widget else f"tab_{i}"
            title = self.tab_widget.tabText(i) or name
            self.tab_infos.append((i, name, title))

    def _load_hidden_names(self):
        """从配置加载隐藏的标签页（按 objectName 记录，忽略已不存在的页面）"""
        try:
            from config_manager import config_manager
            saved = config_manager.get(self.CONFIG_KEY, []) or []
        except Exception as e:
            logger.warning(f"读取标签页隐藏配置失败: {e}")
            saved = []

        valid_names = {name for _, name, _ in self.tab_infos}
        self.hidden_names = {n for n in saved if n in valid_names}

        # 防御：配置异常导致全部隐藏时，恢复全部显示
        if len(self.hidden_names) >= len(self.tab_infos):
            logger.warning("配置中所有标签页均被隐藏，已重置为全部显示")
            self.hidden_names = set()

    def _init_menu(self):
        """在菜单栏添加"标签页"菜单"""
        menubar = self.main_window.menuBar()
        self.tab_menu = menubar.addMenu('标签页')

        for _, name, title in self.tab_infos:
            action = QAction(title, self.main_window)
            action.setCheckable(True)
            action.setChecked(name not in self.hidden_names)
            action.setToolTip(f"勾选显示「{title}」标签页，取消勾选隐藏")
            action.triggered.connect(
                lambda checked, n=name: self._on_action_triggered(n, checked))
            self.tab_menu.addAction(action)
            self.tab_actions[name] = action

        self.tab_menu.addSeparator()

        show_all_action = QAction('全部显示', self.main_window)
        show_all_action.triggered.connect(self.show_all_tabs)
        self.tab_menu.addAction(show_all_action)

    def _init_tabbar_context_menu(self):
        """标签栏右键菜单：快速隐藏当前标签页 / 显示全部"""
        tab_bar = self.tab_widget.tabBar()
        tab_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tab_bar.customContextMenuRequested.connect(self._show_tabbar_context_menu)

    # ---------- 状态查询 ----------

    def _visible_indexes(self):
        """返回当前可见标签页的索引列表"""
        return [i for i, name, _ in self.tab_infos if name not in self.hidden_names]

    def _get_nav_button(self, index):
        """获取标签页索引对应的侧边栏导航按钮（按名称查找，避免缺失按钮导致错位）"""
        from PyQt6.QtWidgets import QPushButton
        names = getattr(self.main_window, 'nav_button_names', [])
        if 0 <= index < len(names):
            return self.main_window.findChild(QPushButton, names[index])
        return None

    # ---------- 菜单交互 ----------

    def _on_action_triggered(self, name, checked):
        """菜单项勾选变化：checked=True 显示，False 隐藏"""
        if checked:
            self.hidden_names.discard(name)
        else:
            # 至少保留一个可见标签页
            if len(self._visible_indexes()) <= 1:
                title = next((t for _, n, t in self.tab_infos if n == name), name)
                QMessageBox.warning(self.main_window, "无法隐藏",
                                    f"「{title}」是当前唯一可见的标签页，至少需要保留一个。")
                self._sync_menu_checks()
                return
            self.hidden_names.add(name)

        self._apply_visibility()
        self._save_hidden_names()

        title = next((t for _, n, t in self.tab_infos if n == name), name)
        state_text = "显示" if checked else "隐藏"
        self.main_window.textBrowser.append(f"已{state_text}标签页：{title}")
        log_operation("tab_visibility", {"action": f"{state_text}标签页", "tab": name, "visible": checked})

    def show_all_tabs(self):
        """显示所有标签页"""
        if not self.hidden_names:
            self.main_window.textBrowser.append("所有标签页均已显示")
            return
        self.hidden_names = set()
        self._apply_visibility()
        self._sync_menu_checks()
        self._save_hidden_names()
        self.main_window.textBrowser.append("已显示全部标签页")
        log_operation("tab_visibility", {"action": "显示全部标签页"})

    def _show_tabbar_context_menu(self, pos: QPoint):
        """标签栏右键菜单"""
        tab_bar = self.tab_widget.tabBar()
        index = tab_bar.tabAt(pos)
        if index < 0:
            return

        menu = QMenu(tab_bar)
        title = self.tab_widget.tabText(index)
        hide_action = menu.addAction(f"隐藏「{title}」标签页")
        # 最后一个可见标签页不允许隐藏
        hide_action.setEnabled(len(self._visible_indexes()) > 1)
        menu.addSeparator()
        show_all_action = menu.addAction("显示全部标签页")
        show_all_action.setEnabled(bool(self.hidden_names))

        chosen = menu.exec(tab_bar.mapToGlobal(pos))
        if chosen == hide_action:
            name = next((n for i, n, _ in self.tab_infos if i == index), None)
            if name:
                action = self.tab_actions.get(name)
                if action:
                    action.setChecked(False)
                self._on_action_triggered(name, False)
        elif chosen == show_all_action:
            self.show_all_tabs()

    # ---------- 应用与持久化 ----------

    def _apply_visibility(self):
        """应用隐藏状态到标签页和侧边栏导航按钮，并保证当前页可见"""
        for i, name, _ in self.tab_infos:
            visible = name not in self.hidden_names
            # setTabVisible 只隐藏页签，不改变索引，导航按钮索引映射保持有效
            self.tab_widget.setTabVisible(i, visible)
            nav_button = self._get_nav_button(i)
            if nav_button:
                nav_button.setVisible(visible)

        # 当前标签页被隐藏时，切换到第一个可见标签页
        # （Qt 可能已自动切到相邻可见页，此时保持其选择）
        visible_indexes = self._visible_indexes()
        if visible_indexes and self.tab_widget.currentIndex() not in visible_indexes:
            self.tab_widget.setCurrentIndex(visible_indexes[0])
        # 同步侧边栏导航选中状态到实际当前页
        if hasattr(self.main_window, '_update_nav_button_style'):
            self.main_window._update_nav_button_style(self.tab_widget.currentIndex())

    def _sync_menu_checks(self):
        """按当前隐藏状态同步菜单勾选（阻断信号，避免触发级联）"""
        for name, action in self.tab_actions.items():
            action.blockSignals(True)
            action.setChecked(name not in self.hidden_names)
            action.blockSignals(False)

    def _save_hidden_names(self):
        """持久化隐藏状态到配置"""
        try:
            from config_manager import config_manager
            # 按标签页原始顺序保存，便于阅读配置
            ordered = [name for _, name, _ in self.tab_infos if name in self.hidden_names]
            config_manager.set(self.CONFIG_KEY, ordered)
        except Exception as e:
            logger.warning(f"保存标签页隐藏配置失败: {e}")