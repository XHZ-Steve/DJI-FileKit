import os
import re
import sys
import time
import json
from datetime import datetime
import cv2
from PySide6.QtCore import QSettings
from PySide6.QtCore import (Qt, QThread, Signal, Slot, QSize, QPropertyAnimation,
                            QEasingCurve, QPoint, QEvent, QTimer)
from PySide6.QtGui import QImage, QPixmap, QColor
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout,
                               QHBoxLayout, QPushButton, QTreeWidget, QTreeWidgetItem,
                               QTextEdit, QLabel, QSplitter, QHeaderView, QMessageBox,
                               QStackedWidget, QListWidget, QListWidgetItem, QComboBox,
                               QCheckBox, QFileDialog, QColorDialog, QMenu, QSlider)

# 阻断 OpenCV 控制台恼人的垃圾日志
os.environ["OPENCV_VIDEOIO_PRIORITY_MSMF"] = "0"
import ctypes
from ctypes import wintypes

# ---- Windows 底层 DWM & SHELL API ----
dwmapi = ctypes.WinDLL("dwmapi")
shell32 = ctypes.WinDLL("shell32")


class MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int), ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int), ("cyBottomHeight", ctypes.c_int),
    ]


class SHELLEXECUTEINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
        ("lpVerb", ctypes.c_wchar_p), ("lpFile", ctypes.c_wchar_p), ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p), ("lpClass", ctypes.c_wchar_p), ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
    ]


SEE_MASK_INVOKEIDLIST = 0x0000000C

DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMSBT_DISABLE = 1  # 纯黑
DWMSBT_TRANSIENTBACKDROP = 2  # 亚克力 Acrylic
DWMSBT_MAINHOSTBACKGROUND = 3  # 云母 Mica
DWMSBT_TABBEDBEDDROP = 4  # 云母 Alt (Mica Alt)

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")


class ScanDurationThread(QThread):
    duration_found = Signal(str, str)

    def __init__(self, video_tasks):
        super().__init__()
        self.video_tasks = video_tasks

    def run(self):
        for base_name, path in self.video_tasks.items():
            try:
                cap = cv2.VideoCapture(path)
                if cap.isOpened():
                    fps = cap.get(cv2.CAP_PROP_FPS)
                    frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
                    if fps > 0:
                        secs = int(frames / fps)
                        m, s = divmod(secs, 60)
                        h, m = divmod(m, 60)
                        self.duration_found.emit(base_name, f"{h:02d}:{m:02d}:{s:02d}")
                cap.release()
            except Exception:
                pass


class VideoThread(QThread):
    frame_ready = Signal(QImage)

    def __init__(self, path):
        super().__init__()
        self.path = path
        self._run_flag = True

    def run(self):
        cap = cv2.VideoCapture(self.path)
        while self._run_flag and cap.isOpened():
            ret, frame = cap.read()
            if not ret:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                continue
            frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            h, w, ch = frame.shape
            bytes_per_line = ch * w
            qt_img = QImage(frame.data, w, h, bytes_per_line, QImage.Format_RGB888)
            scaled_img = qt_img.scaled(480, 270, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.frame_ready.emit(scaled_img)
            time.sleep(0.033)
        cap.release()

    def stop(self):
        self._run_flag = False
        self.wait()


class DJIManagerV5(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DJI-FileKit")
        self.resize(1200, 720)

        self.video_data = {}
        self.selected_base = None
        self.video_thread = None
        self.duration_thread = None
        self.sidebar_is_open = False
        self.anim = None

        # 静态图片内存缓存，防止重复读取硬盘
        self.thumbnail_cache = {}

        # 【防抖核心】创建定时器，延迟处理选择变化
        self.selection_timer = QTimer(self)
        self.selection_timer.setSingleShot(True)
        self.selection_timer.timeout.connect(self.process_deferred_selection)

        # 默认配置初始化设定（非焦点透明选项强制固定为 True）
        self.default_cfg = {
            "target_dir": "",
            "backdrop_type": DWMSBT_TRANSIENTBACKDROP,  # 默认 Acrylic
            "bg_alpha": 2,  # 默认不透明度 2%
            "use_animation": True,  # 默认动画 开
            "keep_blur_inactive": True,  # 【修改】默认且必须启用非焦点透明
            "color_bg": "#0f172a",
            "color_fg": "#38bdf8"
        }
        self.cfg = self.default_cfg.copy()
        self.load_settings()
        self.cfg["keep_blur_inactive"] = True  # 强制纠正脏数据

        self.init_ui()
        self.apply_theme_styles()
        self.apply_win_backdrop(self.cfg["backdrop_type"])

        if self.cfg["target_dir"]:
            self.scan_files()

    def load_settings(self):
        # 注册表路径：HKEY_CURRENT_USER\Software\DJI-FileKit
        settings = QSettings("DJI-FileKit", "Settings")

        # 逐个读取配置，如果不存在则使用 default_cfg 里的默认值
        for key in self.default_cfg.keys():
            # QSettings 读出来默认是字符串，这里做一下类型转换
            val = settings.value(key, self.default_cfg[key])

            if isinstance(self.default_cfg[key], bool):
                # 处理布尔值转换
                self.cfg[key] = (val == 'true' or val is True)
            elif isinstance(self.default_cfg[key], int):
                # 处理整型转换
                self.cfg[key] = int(val)
            else:
                self.cfg[key] = val

    def save_settings(self):
        try:
            settings = QSettings("DJI-FileKit", "Settings")
            for key, val in self.cfg.items():
                settings.setValue(key, val)
        except Exception:
            pass

    def apply_win_backdrop(self, backdrop_type):
        hwnd = int(self.winId())
        margins = MARGINS(-1, -1, -1, -1)
        dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))

        val = ctypes.c_int(backdrop_type)
        dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(val), ctypes.sizeof(val))
        self.update_container_alpha()

    def changeEvent(self, event):
        if event.type() == QEvent.ActivationChange:
            if not self.isActiveWindow():
                # 失去焦点：由于 keep_blur_inactive 被移除了设置并默认启用，这里直接执行透明保活黑魔法
                if self.cfg["backdrop_type"] in [DWMSBT_MAINHOSTBACKGROUND, DWMSBT_TABBEDBEDDROP]:
                    self.apply_win_backdrop(DWMSBT_TRANSIENTBACKDROP)
                else:
                    self.update_container_alpha()
            else:
                # 恢复焦点：切回原定方案
                self.apply_win_backdrop(self.cfg["backdrop_type"])
        super().changeEvent(event)

    def update_container_alpha(self):
        if not hasattr(self, 'main_container'): return
        bg = self.cfg["color_bg"]
        qcolor = QColor(bg)
        r, g, b = qcolor.red(), qcolor.green(), qcolor.blue()

        alpha_ratio = self.cfg.get("bg_alpha", 2) / 100.0

        current_backdrop = self.cfg["backdrop_type"]
        if not self.isActiveWindow():
            if self.cfg["backdrop_type"] in [DWMSBT_MAINHOSTBACKGROUND, DWMSBT_TABBEDBEDDROP]:
                current_backdrop = DWMSBT_TRANSIENTBACKDROP

        if current_backdrop == DWMSBT_DISABLE:
            self.main_container.setStyleSheet(f"background-color: rgb({r}, {g}, {b});")
        else:
            self.main_container.setStyleSheet(f"background-color: rgba({r}, {g}, {b}, {alpha_ratio});")

    def apply_theme_styles(self):
        bg = self.cfg["color_bg"]
        fg = self.cfg["color_fg"]
        clean_fg = fg.replace('#', '%23')

        q_bg = QColor(bg)
        r_bg, g_bg, b_bg = q_bg.red(), q_bg.green(), q_bg.blue()

        self.setStyleSheet(f"""
            QMainWindow {{ background: transparent; }}
            QLabel {{ font-family: 'Microsoft YaHei'; }}
            QPushButton {{
                background-color: rgba(30, 41, 59, 0.8); color: {fg};
                border: 1px solid {fg}; border-radius: 4px; padding: 6px 14px; font-weight: bold;
            }}
            QPushButton:hover {{ background-color: {fg}; color: #ffffff; }}
            QPushButton#DangerBtn {{ color: #f87171; border: 1px solid #dc2626; }}
            QPushButton#DangerBtn:hover {{ background-color: #dc2626; color: #ffffff; }}

            QListWidget#Sidebar {{
                background-color: rgba(15, 23, 42, 0.2); border: none;
                border-right: 1px solid rgba(255,255,255,0.1); color: #94a3b8;
                outline: none;
            }}
            QListWidget#Sidebar::item {{ padding: 15px 12px; font-weight: bold; border-left: 3px solid transparent; }}
            QListWidget#Sidebar::item:hover {{ color: {fg}; }}
            QListWidget#Sidebar::item:selected {{ color: {fg}; border-left: 3px solid {fg}; background-color: rgba(255,255,255,0.05); }}

            QTreeWidget {{ 
                background-color: rgba(15, 23, 42, 0.2); 
                border: 1px solid rgba(255,255,255,0.1); 
                border-radius: 6px; 
                color: #e2e8f0; 
                outline: none; 
            }}
            QTreeWidget::item {{ height: 32px; border-bottom: 1px solid rgba(255,255,255,0.03); }}
            QTreeWidget::item:selected {{ background-color: rgba(255,255,255,0.15); color: #ffffff; }}

            QHeaderView {{
                background-color: transparent;
                border: none;
            }}
            QHeaderView::section {{ 
                background-color: rgba({r_bg}, {g_bg}, {b_bg}, 0.4); 
                color: {fg}; 
                padding: 6px; 
                font-weight: bold; 
                border: none; 
                border-right: 1px solid rgba(255,255,255,0.08); 
                border-bottom: 2px solid {fg}; 
            }}

            QComboBox, QTextEdit {{ background-color: rgba(15, 23, 42, 0.6); border: 1px solid rgba(255,255,255,0.1); border-radius: 4px; color: #e2e8f0; padding: 5px; outline: none; }}
            QComboBox QAbstractItemView {{ background-color: {bg}; color: #e2e8f0; selection-background-color: {fg}; outline: none; }}

            QCheckBox {{
                color: #e2e8f0;
                font-family: 'Microsoft YaHei';
                font-size: 14px;
                spacing: 8px;
            }}
            QCheckBox::indicator {{
                width: 18px;
                height: 18px;
                border: 2px solid #64748b;
                border-radius: 4px;
                background-color: rgba(15, 23, 42, 0.6);
            }}
            QCheckBox::indicator:hover {{
                border-color: {fg};
            }}
            QCheckBox::indicator:checked {{
                border-color: {fg};
                background-color: #020617; 
                image: url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="{clean_fg}"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg>');
            }}

            QMenu {{
                background-color: {bg};
                color: #e2e8f0;
                border: 1px solid rgba(255,255,255,0.1);
                border-radius: 6px;
                padding: 4px;
            }}
            QMenu::item {{ padding: 6px 24px; border-radius: 4px; }}
            QMenu::item:selected {{ background-color: {fg}; color: #ffffff; }}

            /* ========================================================
               ✨ 现代流线型滚动条样式定制 (全局应用 - 柔和微动版)
               ======================================================== */
            /* 1. 垂直滚动条 */
            QScrollBar:vertical {{
                background: transparent;
                width: 8px;
                margin: 0px 0px 0px 0px;
                border-radius: 4px;
            }}
            /* 滑块主体 */
            QScrollBar::handle:vertical {{
                background: rgba(255, 255, 255, 0.15);
                min-height: 30px;
                border-radius: 4px;
            }}
            /* 鼠标悬停时只做轻微加深，不再使用耀眼的主题色 */
            QScrollBar::handle:vertical:hover {{
                background: rgba(255, 255, 255, 0.3);
            }}
            /* 隐藏垂直滚动条的上下箭头 */
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
                background: transparent;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
            }}

            /* 2. 水平滚动条 */
            QScrollBar:horizontal {{
                background: transparent;
                height: 8px;
                margin: 0px 0px 0px 0px;
                border-radius: 4px;
            }}
            /* 滑块主体 */
            QScrollBar::handle:horizontal {{
                background: rgba(255, 255, 255, 0.15);
                min-width: 30px;
                border-radius: 4px;
            }}
            /* 鼠标悬停时只做轻微加深 */
            QScrollBar::handle:horizontal:hover {{
                background: rgba(255, 255, 255, 0.3);
            }}
            /* 隐藏水平滚动条的左右箭头 */
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
                width: 0px;
                background: transparent;
            }}
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
                background: transparent;
            }}
        """)

        if hasattr(self, 'slider_alpha'):
            self.slider_alpha.setStyleSheet(f"""
                QSlider::groove:horizontal {{ height: 4px; background: rgba(255,255,255,0.1); border-radius: 2px; }}
                QSlider::handle:horizontal {{ background: {fg}; width: 14px; margin-top: -5px; margin-bottom: -5px; border-radius: 7px; }}
            """)
        self.update_container_alpha()

    def init_ui(self):
        self.main_container = QWidget(self)
        self.setCentralWidget(self.main_container)

        root_layout = QHBoxLayout(self.main_container)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.page_stack = QStackedWidget()

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(160)
        self.sidebar.setFocusPolicy(Qt.NoFocus)

        self.sidebar.addItem(QListWidgetItem("📂 媒体文件"))
        self.sidebar.addItem(QListWidgetItem("⚙️ 设置"))
        self.sidebar.setCurrentRow(0)
        self.sidebar.currentRowChanged.connect(self.page_stack.setCurrentIndex)

        root_layout.addWidget(self.sidebar)
        root_layout.addWidget(self.page_stack)

        # ---- 页面一：媒体浏览器 ----
        explore_page = QWidget()
        explore_layout = QVBoxLayout(explore_page)
        explore_layout.setContentsMargins(15, 15, 15, 15)

        top_bar = QHBoxLayout()
        self.toggle_btn = QPushButton("☰ 菜单")
        self.toggle_btn.setFocusPolicy(Qt.NoFocus)
        self.toggle_btn.clicked.connect(self.toggle_sidebar)
        top_bar.addWidget(self.toggle_btn)

        self.path_lbl = QLabel(f"当前路径: {self.cfg['target_dir'] if self.cfg['target_dir'] else '未设置'}")
        self.path_lbl.setStyleSheet("color: #94a3b8; font-size: 12px; margin-left: 10px;")
        top_bar.addWidget(self.path_lbl)
        top_bar.addStretch()

        self.stats_lbl = QLabel("扫描到 【0】 项 视频 【0】 照片 【0】 ")
        self.stats_lbl.setStyleSheet("color: #cbd5e1; font-weight: bold; font-size: 13px; margin-right: 12px;")
        top_bar.addWidget(self.stats_lbl)

        self.refresh_btn = QPushButton("⟳ 重新扫描")
        self.refresh_btn.setFocusPolicy(Qt.NoFocus)
        self.refresh_btn.clicked.connect(self.scan_files)
        top_bar.addWidget(self.refresh_btn)

        self.delete_btn = QPushButton("❌ 删除所选")
        self.delete_btn.setObjectName("DangerBtn")
        self.delete_btn.setFocusPolicy(Qt.NoFocus)
        self.delete_btn.clicked.connect(self.delete_selected)
        top_bar.addWidget(self.delete_btn)
        explore_layout.addLayout(top_bar)

        splitter = QSplitter(Qt.Horizontal)
        explore_layout.addWidget(splitter)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["文件组名称", "拍摄时间", "文件大小", "业务类型"])
        self.tree.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.tree.header().setSectionResizeMode(QHeaderView.Interactive)
        self.tree.setSortingEnabled(True)

        # 依然监听该信号，但是内部通过 Timer 截断高频触发
        self.tree.itemSelectionChanged.connect(self.on_selection_changed)

        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.show_context_menu)

        splitter.addWidget(self.tree)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(10, 0, 0, 0)

        self.video_canvas = QLabel()
        self.video_canvas.setFixedSize(480, 270)
        self.video_canvas.setAlignment(Qt.AlignCenter)
        self.video_canvas.setStyleSheet(
            "background-color: #020617; border: 1px solid rgba(255,255,255,0.1); border-radius: 4px;")
        right_layout.addWidget(self.video_canvas, 0, Qt.AlignCenter)

        self.info_box = QTextEdit()
        self.info_box.setReadOnly(True)
        right_layout.addWidget(self.info_box)
        splitter.addWidget(right_panel)
        splitter.setSizes([650, 470])

        self.page_stack.addWidget(explore_page)

        # ---- 页面二：设置面板 ----
        setting_page = QWidget()
        setting_layout = QVBoxLayout(setting_page)
        setting_layout.setContentsMargins(30, 30, 30, 30)
        setting_layout.setSpacing(16)

        path_box = QHBoxLayout()
        path_title = QLabel("媒体扫描路径:")
        path_title.setFixedWidth(120)
        self.path_input_lbl = QLabel(self.cfg["target_dir"] if self.cfg["target_dir"] else "请选择文件夹...")
        self.path_input_lbl.setStyleSheet("background: rgba(0,0,0,0.2); padding: 5px; border-radius:4px;")
        btn_select_dir = QPushButton("浏览...")
        btn_select_dir.setFocusPolicy(Qt.NoFocus)
        btn_select_dir.clicked.connect(self.select_directory)
        path_box.addWidget(path_title)
        path_box.addWidget(self.path_input_lbl, 1)
        path_box.addWidget(btn_select_dir)
        setting_layout.addLayout(path_box)

        style_box = QHBoxLayout()
        style_title = QLabel("界面透明方案:")
        style_title.setFixedWidth(120)
        self.combo_backdrop = QComboBox()
        self.combo_backdrop.setFocusPolicy(Qt.NoFocus)
        self.combo_backdrop.addItem("亚克力磨砂玻璃 (Acrylic)", DWMSBT_TRANSIENTBACKDROP)
        self.combo_backdrop.addItem("Windows 11 云母 Alt (Mica Alt)", DWMSBT_TABBEDBEDDROP)
        self.combo_backdrop.addItem("Windows 11 标准云母 (Mica)", DWMSBT_MAINHOSTBACKGROUND)
        self.combo_backdrop.addItem("关闭透明效果 (纯黑风格)", DWMSBT_DISABLE)

        idx = self.combo_backdrop.findData(self.cfg["backdrop_type"])
        if idx != -1: self.combo_backdrop.setCurrentIndex(idx)
        self.combo_backdrop.currentIndexChanged.connect(self.on_backdrop_changed)
        style_box.addWidget(style_title)
        style_box.addWidget(self.combo_backdrop, 1)
        setting_layout.addLayout(style_box)

        alpha_box = QHBoxLayout()
        alpha_title = QLabel("背景层不透明度:")
        alpha_title.setFixedWidth(120)
        self.slider_alpha = QSlider(Qt.Horizontal)
        self.slider_alpha.setFocusPolicy(Qt.NoFocus)
        self.slider_alpha.setRange(0, 100)
        current_alpha = self.cfg.get("bg_alpha", 2)
        self.slider_alpha.setValue(current_alpha)
        self.lbl_alpha_val = QLabel(f"{current_alpha}%")
        self.lbl_alpha_val.setFixedWidth(40)
        self.slider_alpha.valueChanged.connect(self.on_alpha_slider_changed)
        alpha_box.addWidget(alpha_title)
        alpha_box.addWidget(self.slider_alpha, 1)
        alpha_box.addWidget(self.lbl_alpha_val)
        setting_layout.addLayout(alpha_box)

        anim_box = QHBoxLayout()
        self.check_anim = QCheckBox("开启左侧菜单折叠缓动动画")
        self.check_anim.setFocusPolicy(Qt.NoFocus)
        self.check_anim.setChecked(self.cfg["use_animation"])
        self.check_anim.toggled.connect(self.on_anim_toggled)
        anim_box.addWidget(self.check_anim)
        setting_layout.addLayout(anim_box)

        # 【注】删除了原有非焦点透明复选框组件，保持底层默认开启

        color_box = QHBoxLayout()
        btn_color_bg = QPushButton("自定义软件底色")
        btn_color_bg.setFocusPolicy(Qt.NoFocus)
        btn_color_bg.clicked.connect(lambda: self.pick_color("color_bg"))
        btn_color_fg = QPushButton("自定义高亮强调色")
        btn_color_fg.setFocusPolicy(Qt.NoFocus)
        btn_color_fg.clicked.connect(lambda: self.pick_color("color_fg"))

        btn_reset = QPushButton("重置颜色设置")
        btn_reset.setObjectName("DangerBtn")
        btn_reset.setFocusPolicy(Qt.NoFocus)
        btn_reset.clicked.connect(self.reset_colors)

        color_box.addWidget(btn_color_bg)
        color_box.addWidget(btn_color_fg)
        color_box.addStretch()
        color_box.addWidget(btn_reset)
        setting_layout.addLayout(color_box)

        setting_layout.addStretch()
        self.page_stack.addWidget(setting_page)

        self.sidebar.setMinimumWidth(0)
        self.sidebar.setMaximumWidth(0)

    def toggle_sidebar(self):
        if self.anim and self.anim.state() == QPropertyAnimation.Running:
            return

        start_w = self.sidebar.width()
        end_w = 160 if not self.sidebar_is_open else 0
        self.sidebar_is_open = not self.sidebar_is_open

        if self.cfg["use_animation"]:
            self.sidebar.setMinimumWidth(0)
            self.sidebar.setMaximumWidth(160)

            self.anim = QPropertyAnimation(self.sidebar, b"maximumWidth")
            self.anim.setDuration(220)
            self.anim.setStartValue(start_w)
            self.anim.setEndValue(end_w)
            self.anim.setEasingCurve(QEasingCurve.OutCubic)

            def on_finished():
                if not self.sidebar_is_open:
                    self.sidebar.setMinimumWidth(0)
                    self.sidebar.setMaximumWidth(0)
                else:
                    self.sidebar.setMinimumWidth(160)
                    self.sidebar.setMaximumWidth(160)

            self.anim.finished.connect(on_finished)
            self.anim.start()
        else:
            self.sidebar.setMinimumWidth(end_w)
            self.sidebar.setMaximumWidth(end_w)

    def select_directory(self):
        dir_path = QFileDialog.getExistingDirectory(self, "选择大疆相机储存路径(通常是DCIM的上一级)")
        if dir_path:
            self.cfg["target_dir"] = dir_path
            self.path_input_lbl.setText(dir_path)
            self.path_lbl.setText(f"当前路径: {dir_path}")
            self.save_settings()
            self.scan_files()

    def on_backdrop_changed(self, index):
        bd_type = self.combo_backdrop.itemData(index)
        self.cfg["backdrop_type"] = bd_type
        self.save_settings()
        self.apply_win_backdrop(bd_type)

    def on_alpha_slider_changed(self, value):
        self.lbl_alpha_val.setText(f"{value}%")
        self.cfg["bg_alpha"] = value
        self.save_settings()
        self.update_container_alpha()

    def on_anim_toggled(self, checked):
        self.cfg["use_animation"] = checked
        self.save_settings()

    def pick_color(self, key):
        init_color = QColor(self.cfg[key])
        color = QColorDialog.getColor(init_color, self, "调色板")
        if color.isValid():
            self.cfg[key] = color.name()
            self.save_settings()
            self.apply_theme_styles()

    def reset_colors(self):
        self.cfg["color_bg"] = self.default_cfg["color_bg"]
        self.cfg["color_fg"] = self.default_cfg["color_fg"]
        self.save_settings()
        self.apply_theme_styles()

    def show_context_menu(self, pos: QPoint):
        item = self.tree.itemAt(pos)
        if not item: return

        base_name = item.text(0)
        if base_name not in self.video_data: return

        files_pool = self.video_data[base_name]["DCIM"] + self.video_data[base_name]["MISC"]
        target_file = next((p for p in files_pool if p.upper().endswith(".MP4")), None) or \
                      next((p for p in files_pool if p.upper().endswith(".JPG")), None) or \
                      next((p for p in files_pool if p.upper().endswith(".DNG")), None) or \
                      next((p for p in files_pool if p.upper().endswith(".LRF")), None)

        if not target_file or not os.path.exists(target_file): return

        menu = QMenu(self)
        open_action = menu.addAction("▶ 使用系统默认应用打开/播放")
        show_action = menu.addAction("📂 在文件资源管理器中定位")
        menu.addSeparator()
        native_action = menu.addAction("🛠 呼叫 Windows 系统原生菜单")

        action = menu.exec(self.tree.mapToGlobal(pos))

        if action == open_action:
            os.startfile(target_file)
        elif action == show_action:
            ctypes.windll.shell32.ShellExecuteW(None, "open", "explorer.exe",
                                                f'/select,"{os.path.normpath(target_file)}"', None, 1)
        elif action == native_action:
            self.invoke_win_native_menu(target_file)

    def invoke_win_native_menu(self, file_path):
        abs_path = os.path.abspath(file_path)
        sei = SHELLEXECUTEINFO()
        sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFO)
        sei.fMask = SEE_MASK_INVOKEIDLIST
        sei.hwnd = int(self.winId())
        sei.lpVerb = "properties"
        sei.lpFile = abs_path
        sei.nShow = 1
        shell32.ShellExecuteExW(ctypes.byref(sei))

    def scan_files(self):
        self.stop_video()
        if self.duration_thread and self.duration_thread.isRunning():
            self.duration_thread.terminate()

        self.tree.clear()
        self.video_data.clear()
        self.thumbnail_cache.clear()  # 清除缩略图缓存

        base_dir = self.cfg["target_dir"]
        if not base_dir or not os.path.exists(base_dir):
            self.stats_lbl.setText("扫描到 【0】 项 视频 【0】 照片 【0】 ")
            return

        duration_tasks = {}
        dcim_path = os.path.join(base_dir, "DCIM") if not base_dir.endswith("DCIM") else base_dir

        video_count = 0
        photo_count = 0

        if os.path.exists(dcim_path):
            for root, _, files in os.walk(dcim_path):
                for file in files:
                    match = re.match(r"(DJI_\d+_\d+_[A-Z]|\d{4}_\d{4}_[A-Z])\.(MP4|LRF|DNG|JPG)", file, re.IGNORECASE)
                    if match:
                        base_name = match.group(1)
                        ext = match.group(2).upper()

                        is_new_group = base_name not in self.video_data
                        if is_new_group:
                            self.video_data[base_name] = {
                                "DCIM": [], "MISC": [], "size_bytes": 0,
                                "time_str": "", "duration_str": "—", "type": "📷 照片"
                            }

                        full_path = os.path.join(root, file)
                        self.video_data[base_name]["DCIM"].append(full_path)
                        self.video_data[base_name]["size_bytes"] += os.path.getsize(full_path)

                        if not self.video_data[base_name]["time_str"]:
                            self.video_data[base_name]["time_str"] = datetime.fromtimestamp(
                                os.path.getmtime(full_path)).strftime('%Y-%m-%d %H:%M:%S')

                        if ext == "MP4":
                            if self.video_data[base_name]["type"] != "🎬 视频":
                                self.video_data[base_name]["type"] = "🎬 视频"
                                if not is_new_group:
                                    photo_count -= 1
                                video_count += 1
                            self.video_data[base_name]["duration_str"] = "计算中..."
                            duration_tasks[base_name] = full_path
                        elif ext in ["JPG", "DNG"]:
                            if is_new_group:
                                photo_count += 1

        misc_path = os.path.join(base_dir, "MISC", "THM")
        if os.path.exists(misc_path):
            for root, _, files in os.walk(misc_path):
                for file in files:
                    match = re.match(r"(DJI_\d+_\d+_[A-Z]|\d{4}_\d{4}_[A-Z])\.(THM|SCR)", file, re.IGNORECASE)
                    if match:
                        base_name = match.group(1)
                        if base_name in self.video_data:
                            full_path = os.path.join(root, file)
                            if full_path not in self.video_data[base_name]["MISC"]:
                                self.video_data[base_name]["MISC"].append(full_path)
                                self.video_data[base_name]["size_bytes"] += os.path.getsize(full_path)

        for base_name, info in self.video_data.items():
            item = QTreeWidgetItem(self.tree)
            item.setText(0, base_name)
            item.setText(1, info["time_str"])
            item.setText(2, f"{info['size_bytes'] / (1024 * 1024):.1f} MB")
            item.setText(3, f"{info['type']} ({info['duration_str']})" if info['type'] == "🎬 视频" else info['type'])

        self.tree.sortItems(0, Qt.DescendingOrder)

        total_groups = len(self.video_data)
        self.stats_lbl.setText(f"扫描到 【{total_groups}】 项 | 视频 【{video_count}】| 照片 【{photo_count}】 ")

        if duration_tasks:
            self.duration_thread = ScanDurationThread(duration_tasks)
            self.duration_thread.duration_found.connect(self.on_duration_back)
            self.duration_thread.start()

    @Slot(str, str)
    def on_duration_back(self, base_name, duration_str):
        if base_name in self.video_data:
            self.video_data[base_name]["duration_str"] = duration_str
            for i in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(i)
                if item.text(0) == base_name:
                    item.setText(3, f"🎬 视频 ({duration_str})")
                    break

    def on_selection_changed(self):
        """ 【防抖优化步骤 1】滑动选择时，重置定时器，彻底拦截高频 IO 请求 """
        self.selection_timer.stop()
        # 200 毫秒防抖。鼠标滑得再快，只要不停下，就不会有任何性能消耗
        self.selection_timer.start(100)

    def process_deferred_selection(self):
        """ 【防抖优化步骤 2】只有当选择稳定停顿 200ms 后，该函数才执行一次 """
        items = self.tree.selectedItems()
        if not items: return

        # 始终预览当前选中的最后一个项目
        base_name = items[-1].text(0)
        if base_name == self.selected_base: return
        self.selected_base = base_name

        info = self.video_data[base_name]

        # 1. 异步非阻塞组装文本信息
        meta_text = f"📁 预览文件组: {base_name}\n⏰ 拍摄时间: {info['time_str']}\n💾 总计大小: {info['size_bytes'] / (1024 * 1024):.2f} MB\n\n包含的本地实体文件:\n"
        for p in info["DCIM"] + info["MISC"]:
            meta_text += f" • {p}\n"
        self.info_box.setText(meta_text)

        # 2. 判断媒体类型并加载预览
        p_vid = next((p for p in info["DCIM"] if p.upper().endswith(".LRF")), None) or \
                next((p for p in info["DCIM"] if p.upper().endswith(".MP4")), None)

        if p_vid:
            # 是视频：启动后台流式解码线程，主线程完全不卡顿
            self.start_video(p_vid)
        else:
            self.stop_video()
            p_img = next((p for p in info["DCIM"] if p.upper().endswith(".JPG")), None)
            if p_img and os.path.exists(p_img):
                # 检查图片缩略图内存缓存
                if p_img in self.thumbnail_cache:
                    self.video_canvas.setPixmap(self.thumbnail_cache[p_img])
                else:
                    # 使用 Qt 内部的高精解码替代 cv2.imread（防止 GIL 锁死主线程）
                    pixmap = QPixmap(p_img)
                    if not pixmap.isNull():
                        scaled_pix = pixmap.scaled(480, 270, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                        self.thumbnail_cache[p_img] = scaled_pix  # 缓存结果
                        self.video_canvas.setPixmap(scaled_pix)

    def start_video(self, path):
        self.stop_video()
        self.video_thread = VideoThread(path)
        self.video_thread.frame_ready.connect(self.update_image)
        self.video_thread.start()

    def stop_video(self):
        if self.video_thread:
            self.video_thread.stop()
            self.video_thread = None

    @Slot(QImage)
    def update_image(self, img):
        self.video_canvas.setPixmap(QPixmap.fromImage(img))

    def delete_selected(self):
        items = self.tree.selectedItems()
        if not items:
            QMessageBox.information(self, "提示", "请先在列表中点击选择要删除的文件组（可配合Ctrl/Shift多选）。")
            return

        names = [item.text(0) for item in items]
        all_files = []
        for name in names:
            if name in self.video_data:
                all_files.extend(self.video_data[name]["DCIM"] + self.video_data[name]["MISC"])

        reply = QMessageBox.question(self, "确认删除",
                                     f"确定要彻底清除这 {len(names)} 个文件组（共 {len(all_files)} 个实体文件）吗？\n该操作不可撤销！",
                                     QMessageBox.Yes | QMessageBox.No)
        if reply == QMessageBox.Yes:
            self.stop_video()
            self.video_canvas.clear()
            self.info_box.clear()
            for p in all_files:
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass
            self.selected_base = None
            self.scan_files()

    def closeEvent(self, event):
        self.stop_video()
        if self.duration_thread and self.duration_thread.isRunning():
            self.duration_thread.terminate()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    palette = app.palette()
    palette.setColor(app.palette().ColorRole.Window, QColor(0, 0, 0, 0))
    app.setPalette(palette)

    manager = DJIManagerV5()
    manager.show()
    sys.exit(app.exec())