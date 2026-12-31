"""主窗口：模拟量采集精度测试系统的界面装配与交互。"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from core.qt_compat import QtCore, QtWidgets, exec_qt
import pyqtgraph as pg
Qt = QtCore.Qt
QThread = QtCore.QThread
QTimer = QtCore.QTimer
Signal = QtCore.Signal
QApplication = QtWidgets.QApplication
QCheckBox = QtWidgets.QCheckBox
QDialog = QtWidgets.QDialog
QDoubleSpinBox = QtWidgets.QDoubleSpinBox
QFileDialog = QtWidgets.QFileDialog
QGridLayout = QtWidgets.QGridLayout
QGroupBox = QtWidgets.QGroupBox
QHBoxLayout = QtWidgets.QHBoxLayout
QLabel = QtWidgets.QLabel
QLineEdit = QtWidgets.QLineEdit
QMainWindow = QtWidgets.QMainWindow
QMessageBox = QtWidgets.QMessageBox
QPushButton = QtWidgets.QPushButton
QSizePolicy = QtWidgets.QSizePolicy
QSpinBox = QtWidgets.QSpinBox
QTabWidget = QtWidgets.QTabWidget
QVBoxLayout = QtWidgets.QVBoxLayout
QWidget = QtWidgets.QWidget

from core.board import BoardSession
from core.config import load_channels_config
from core.constants import (
    CALIB_FAIL, DEFAULT_BOARD_ADDR, DEFAULT_INSTRUMENT_MODE, GROUP_AI, GROUP_AO,
    GROUP_LABEL, MODE_USB, USB_IFACE_CDC, format_v_range,
)
from core.diagnostics import diagnose_all, format_diagnosis
from core.evaluator import ChannelAccuracyEvaluator
from core.report import MultiChannelReportGenerator
from core.transport import (
    PYVISA_AVAILABLE, PYVISA_ERR, ScpiVisaClient, create_instrument_client,
    guess_usb_resource, guess_usb_serial_port, is_usbtmc_resource,
    list_visa_resources, _new_resource_manager,
)
from core.worker import ChannelTestWorker

from .calibration_ui import (
    CAL_TO_PRECISION_DELAY_S, MODE_CALIBRATE, MODE_CAL_THEN_PREC,
    MODE_PRECISION, CalibrationPanel,
)
from .channel_dialog import ChannelConfigDialog
from .channel_tab import ChannelViewTab
from .connection_widget import InstrumentConnectionWidget
from .history_window import HistoryViewerWindow
from .log_window import LogWindow
# 【已注释】手动校准窗口（暂不启用）
# from .manual_calib_window import ManualCalibWindow

# 【已注释】板卡通信调试窗口（通信已调通，功能已并入主窗口）
# from .board_debug_window import BoardCommTestWindow


class FiveChannelAIMainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DN80 模拟量精度校准")
        self.resize(1380, 840)
        # 全局字体与悬停提示样式：兼容 Windows（微软雅黑）与 macOS（苹方），避免白底白字
        self.setStyleSheet(
            "QWidget { font-family: 'Microsoft YaHei', 'PingFang SC', 'Hiragino Sans GB', '微软雅黑'; }"
            "QToolTip { background-color: #FFFDE7; color: #212121; "
            "border: 1px solid #9E9E9E; padding: 6px 8px; font-size: 12px; }"
        )
        # 居中放在 showEvent 里做：init_ui 之后窗口的实际尺寸
        # 由内容的最小尺寸撑开，此处算出来的位置会偏，故延后到显示时再居中。

        self.ch_configs = load_channels_config(GROUP_AI)
        self.ao_ch_configs = load_channels_config(GROUP_AO)
        self.worker = None
        self.board_session = BoardSession()
        # 两组结果完全隔离：AI 用通道号索引，AO 独立存放，避免同名通道串数据
        self.all_ch_results = {ch["id"]: [] for ch in self.ch_configs}
        self.ao_results = {ch["id"]: [] for ch in self.ao_ch_configs}
        self.ch_buttons = {}
        self.ch_status_labels = {}
        self.ch_tabs = {}
        # AI 合并分组：10V 组（通道1 P1、通道2 P2）与 5V 组（通道3 压力、通道4 速率、通道5 阀门开度）
        self.ai_btn_groups = [
            ("10V", "10V", [0, 1]),
            ("5V",  "5V",  [2, 3, 4]),
        ]
        # AO 合并分组：AO1+AO2 合并为 10V 组；AO3 独立保留
        self.ao_btn_groups = [
            ("AO_10V", "AO 10V", [0, 1]),
            ("AO_5V",  "AO3: 阀门位置输出", [2]),
        ]
        self.ai_ch_states = {ch["id"]: "未测试" for ch in self.ch_configs}
        self.ao_ch_states = {ch["id"]: "未测试" for ch in self.ao_ch_configs}
        self._pending_queue: list[tuple[str, int]] = []
        self.ao_buttons = {}
        self.ao_status_labels = {}
        self.ao_tabs = {}
        self.last_report_path = None
        self.log_buffer: list[tuple[str, str, str]] = []
        self._history_windows: list[HistoryViewerWindow] = []
        # 实时日志窗口（独立窗口，可多开；调试用）
        self._log_windows: list[LogWindow] = []
        # 【已注释】手动校准窗口（暂不启用）
        # self._manual_calib_window: ManualCalibWindow | None = None
        # 【已注释】板卡通信调试窗口（独立窗口，可多开；调试用）
        # self._board_debug_windows: list[BoardCommTestWindow] = []
        # 联机状态：none 未连接 / ok 已连接 / fail 连接失败
        # 按钮在「已连接」状态下再次点击即视为断开
        self._conn_state = "none"
        # 判稳峰峰阈值（mV）：在「⚙️ 通道参数配置」对话框里设置
        self.stab_tol_mv = 0.20

        pg.setConfigOption("background", "#1E1E1E")
        pg.setConfigOption("foreground", "#D4D4D4")
        self.init_ui()
        self._centered = False

    def showEvent(self, event):
        """首次显示时按窗口的真实尺寸居中（init_ui 可能把窗口撑大）。"""
        super().showEvent(event)
        if self._centered:
            return
        self._centered = True
        screen = QApplication.primaryScreen().availableGeometry()
        # 窗口比屏幕还大时（内容最小尺寸偏大），贴左上角显示，避免跑到屏幕外
        w = min(self.width(), screen.width())
        h = min(self.height(), screen.height())
        self.resize(w, h)
        self.move(
            (screen.width() - w) // 2 + screen.x(),
            (screen.height() - h) // 2 + screen.y(),
        )

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)

        # 顶部仪器连接配置栏（支持 LAN / USB / RS-232，按方式动态切换输入项）
        net_group = QGroupBox("仪器连接（Keithley 2280S / DMM7510 · LAN / USB / 串口）")
        net_layout = QHBoxLayout(net_group)

        # 默认 USB 方式；LAN 地址保留在下方 LAN 页内，切换方式即可使用
        # defer_scan=True：不在构造阶段同步扫 VISA，避免 NI-VISA 卡死导致窗口打不开
        self.psu_conn = InstrumentConnectionWidget(DEFAULT_INSTRUMENT_MODE, "", self, defer_scan=True)
        self.dmm_conn = InstrumentConnectionWidget(DEFAULT_INSTRUMENT_MODE, "", self, defer_scan=True)
        self.psu_conn.lan_ip_edit.setText("169.254.103.10")
        self.dmm_conn.lan_ip_edit.setText("192.168.1.102")

        self.brd_ip_edit = QLineEdit(DEFAULT_BOARD_ADDR)
        self.brd_ip_edit.setFixedWidth(140)
        self.brd_ip_edit.setToolTip(
            "采集卡地址（IP:端口）。\n"
            "采集卡连上后主动推送 ASCII 报文：\n"
            "  data: P1,P2,press_set,rate_set,deg   (单位 V)\n"
            "报文内容即为被测件的模拟量电压，经采集卡 ADC 采上来。\n"
            "整轮测试期间保持长连接，切换设备时才重连。"
        )

        self.ping_inst_btn = QPushButton("⚪ 未连接")
        self.ping_inst_btn.setStyleSheet(self._btn_style_disconnected())
        self.ping_inst_btn.setToolTip(
            "点击：查询两台仪器的 *IDN? 验证通信\n"
            "再次点击（已连接状态下）：断开连接，状态重置为「未连接」"
        )
        self.ping_inst_btn.clicked.connect(self.test_instrument_connection)

        self.diag_btn = QPushButton("🔍 深度诊断")
        self.diag_btn.setStyleSheet("background-color: #6A1B9A; color: white; font-weight: bold; padding: 6px 12px;")
        self.diag_btn.setToolTip(
            "逐环节探测两台仪器（环境→资源→会话→*IDN?→测量电压），\n"
            "精确定位 VI_ERROR_TMO 发生在哪一环"
        )
        self.diag_btn.clicked.connect(self.run_deep_diagnosis)

        self.cfg_btn = QPushButton("⚙️ 通道参数配置")
        self.cfg_btn.setStyleSheet("background-color: #455A64; color: white; font-weight: bold; padding: 6px 12px;")
        self.cfg_btn.clicked.connect(self.open_config_dialog)

        net_layout.addWidget(QLabel("激励源:"))
        net_layout.addWidget(self.psu_conn, 1)
        net_layout.addWidget(QLabel("基准表:"))
        net_layout.addWidget(self.dmm_conn, 1)
        net_layout.addWidget(QLabel("采集卡:"))
        net_layout.addWidget(self.brd_ip_edit)
        net_layout.addWidget(self.ping_inst_btn)
        net_layout.addWidget(self.diag_btn)
        net_layout.addWidget(self.cfg_btn)
        net_layout.setStretch(1, 1)
        net_layout.setStretch(3, 1)
        root_layout.addWidget(net_group, 0)
        body_layout = QHBoxLayout()
        body_layout.setSpacing(8)

        # 左侧操作面板：宽度固定，不随窗口拉伸变化
        left_panel = QVBoxLayout()
        left_panel.setSpacing(10)
        left_panel.setContentsMargins(0, 0, 0, 0)

        sn_group = QGroupBox("1. 设备信息（支持扫码枪自动拆分）")
        sn_layout = QGridLayout(sn_group)
        sn_layout.setVerticalSpacing(6)

        self.sn_input = QLineEdit()
        self.sn_input.setPlaceholderText("扫码或输入（如 CACB-080-182011226-0001 回车）...")
        self.sn_input.setStyleSheet("font-size: 13px; font-weight: bold; padding: 6px; border: 2px solid #1976D2;")
        self.sn_input.returnPressed.connect(self._on_sn_scanned)

        self.dev_name_input = QLineEdit()
        self.dev_name_input.setPlaceholderText("自动识别设备名称（如 CACB-080-182）")
        self.dev_name_input.setStyleSheet("font-size: 12px; font-weight: bold; padding: 5px; border: 1px solid #90A4AE;")

        new_dut_btn = QPushButton("🔄 切换下一台待测件（清空数据）")
        new_dut_btn.setMinimumHeight(36)
        new_dut_btn.setStyleSheet("font-size: 13px; font-weight: bold; padding: 7px 12px;")
        new_dut_btn.clicked.connect(self.reset_for_next_device)

        sn_layout.addWidget(QLabel("设备编号:"), 0, 0)
        sn_layout.addWidget(self.sn_input, 0, 1)
        sn_layout.addWidget(QLabel("设备名称:"), 1, 0)
        sn_layout.addWidget(self.dev_name_input, 1, 1)
        sn_layout.addWidget(new_dut_btn, 2, 0, 1, 2)
        sn_group.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        left_panel.addWidget(sn_group, 0)

        ch_group = QGroupBox("2. 分路测试")
        ch_grid = QGridLayout(ch_group)
        ch_grid.setVerticalSpacing(8)

        # ---- 测试模式切换开关（校准 / 测试精度）----
        self.cal_panel = CalibrationPanel(self)
        self.cal_panel.mode_changed.connect(self.on_cal_mode_changed)
        ch_grid.addWidget(self.cal_panel, 0, 0, 1, 2)

        # ---- AI 组：合并为 10V 组（P1·P2）与 5V 组（压力·速率·阀门开度）----
        ai_title = QLabel("模拟量输入 (AI)")
        ai_title.setStyleSheet("font-size: 12px; font-weight: bold; color: #1565C0; padding: 2px;")
        ch_grid.addWidget(ai_title, 1, 0, 1, 2)

        row = 2
        for gkey, _glabel, g_cids in self.ai_btn_groups:
            btn = QPushButton()
            btn.setFixedHeight(38)
            btn.setStyleSheet(
                "QPushButton { text-align: left; font-size: 13px; font-weight: bold; "
                "padding: 8px 12px; background-color: #1565C0; color: white; "
                "border: none; border-radius: 4px; }"
                "QPushButton:hover { background-color: #0D47A1; }"
                "QPushButton:disabled { background-color: #90CAF9; color: #ECEFF1; }")
            btn.clicked.connect(lambda checked=False, gk=gkey: self.start_ai_group_test(gk))

            lbl = QLabel("未测试")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setMinimumWidth(96)
            lbl.setFixedHeight(38)
            lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            lbl.setStyleSheet(
                "background-color: #E0E0E0; font-weight: bold; padding: 4px; "
                "border-radius: 3px; font-size: 11px;")

            ch_grid.addWidget(btn, row, 0)
            ch_grid.addWidget(lbl, row, 1)
            self.ch_buttons[gkey] = btn
            self.ch_status_labels[gkey] = lbl
            row += 1

        # ---- AO 组：AO1+AO2 合并，AO3 独立 ----
        ao_title = QLabel("模拟量输出 (AO)")
        ao_title.setStyleSheet("font-size: 12px; font-weight: bold; color: #00695C; padding: 2px;")
        ch_grid.addWidget(ao_title, row, 0, 1, 2)
        row += 1

        for gkey, _glabel, g_cids in self.ao_btn_groups:
            btn = QPushButton()
            btn.setFixedHeight(38)
            btn.setStyleSheet(
                "QPushButton { text-align: left; font-size: 13px; font-weight: bold; "
                "padding: 8px 12px; background-color: #00695C; color: white; "
                "border: none; border-radius: 4px; }"
                "QPushButton:hover { background-color: #004D40; }"
                "QPushButton:disabled { background-color: #80CBC4; color: #ECEFF1; }")
            btn.clicked.connect(lambda checked=False, gk=gkey: self.start_ao_group_test(gk))

            lbl = QLabel("未测试")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setMinimumWidth(96)
            lbl.setFixedHeight(38)
            lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            lbl.setStyleSheet(
                "background-color: #E0E0E0; font-weight: bold; padding: 4px; "
                "border-radius: 3px; font-size: 11px;")

            ch_grid.addWidget(btn, row, 0)
            ch_grid.addWidget(lbl, row, 1)
            self.ao_buttons[gkey] = btn
            self.ao_status_labels[gkey] = lbl
            row += 1

        self.stop_btn = QPushButton("⏹ 紧急停止当前测试（电源归零）")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setFixedHeight(38)
        self.stop_btn.setStyleSheet(
            "QPushButton { background-color: #C62828; color: white; font-size: 13px; "
            "font-weight: bold; padding: 8px 12px; border: none; border-radius: 4px; }"
            "QPushButton:hover { background-color: #B71C1C; }")
        self.stop_btn.clicked.connect(self.stop_test)
        ch_grid.addWidget(self.stop_btn, row, 0, 1, 2)
        # 通道按钮行保持固定自然高度，窗口放大时由左侧底部弹性空白吸收高度，
        # 避免「测试模式」和按钮区域被挤压或拉伸变形
        for r in range(row + 1):
            ch_grid.setRowStretch(r, 0)
        ch_group.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        left_panel.addWidget(ch_group, 0)

        rep_group = QGroupBox("3. 判稳设置")
        rep_layout = QGridLayout(rep_group)

        self.min_delay_spin = QSpinBox()
        self.min_delay_spin.setRange(20, 5000)
        self.min_delay_spin.setSingleStep(20)
        self.min_delay_spin.setValue(100)
        self.min_delay_spin.setSuffix(" ms")
        self.min_delay_spin.setToolTip(
            "每个测试点输出电压后，等待被测件响应的时间。\n"
            "被测件有滤波器/滤波电容时需要加大该值。")

        rep_layout.addWidget(QLabel("最小建立延时:"), 0, 0)
        rep_layout.addWidget(self.min_delay_spin, 0, 1)
        rep_layout.setRowStretch(1, 1)
        rep_group.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        left_panel.addWidget(rep_group, 0)

        # ---- 报告导出 ----
        report_group = QGroupBox("4. 报告导出")
        report_layout = QVBoxLayout(report_group)

        self.export_btn = QPushButton("📄 生成汇总报告 (Excel)")
        self.export_btn.setStyleSheet("background-color: #2E7D32; color: white; font-size: 13px; font-weight: bold; padding: 10px;")
        self.export_btn.setToolTip("含精度评定总结、逐点明细、运行日志，生成后自动打开")
        self.export_btn.clicked.connect(self.export_full_report)

        self.import_btn = QPushButton("📂 历史报告查看")
        self.import_btn.setStyleSheet("background-color: #00695C; color: white; font-size: 13px; font-weight: bold; padding: 10px;")
        self.import_btn.setToolTip("打开独立窗口，查看/对比历史报告曲线")
        self.import_btn.clicked.connect(self.open_history_window)

        self.log_btn = QPushButton("📋 实时日志")
        self.log_btn.setStyleSheet("background-color: #455A64; color: white; font-size: 13px; font-weight: bold; padding: 10px;")
        self.log_btn.setToolTip(
            "打开独立日志窗口，实时显示程序运行日志。\n"
            "支持按级别过滤、关键字过滤、另存为文本文件。\n"
            "（调试用：主窗口状态栏只保留最后一条）")
        self.log_btn.clicked.connect(self.open_log_window)

        # ==========================================
        # 【已注释】板卡通信调试窗口
        #
        # 通信已经调通，功能已合并进主窗口（板卡校准走「测试模式 → 校准」，
        # 十六进制帧显示也已并入校准日志），所以独立调试窗口不再需要。
        #
        # 需要时把下面的注释打开即可恢复：
        #
        # self.brd_debug_btn = QPushButton("🔌 板卡通信调试")
        # self.brd_debug_btn.setStyleSheet("background-color: #6A1B9A; color: white; font-size: 13px; font-weight: bold; padding: 10px;")
        # self.brd_debug_btn.setToolTip(
        #     "打开独立窗口，可连采集卡（不需要电源 / 万用表）：\n"
        #     "• 板卡校准协议（CALIB_START / POINT / ABORT）\n"
        #     "• 实际发送/应答的十六进制帧\n"
        #     "• 实时查看推流报文\n\n"
        #     "⚠️ 板卡只允许单客户端：本窗口连上板卡时，\n"
        #     "主窗口不要再连采集卡。")
        # self.brd_debug_btn.clicked.connect(self.open_board_debug_window)
        # report_layout.addWidget(self.brd_debug_btn)

        # 【已注释】手动校准窗口入口（暂不启用）
        # self.manual_cal_btn = QPushButton("🎛️ 手动校准 (0V / 5V / 10V)")
        # self.manual_cal_btn.setStyleSheet(
        #     "background-color: #6A1B9A; color: white; font-size: 13px; font-weight: bold; padding: 10px;")
        # self.manual_cal_btn.setToolTip(
        #     "打开手动校准窗口：\n"
        #     "• 使用万用表反馈闭环控制电源输出 0V / 5V / 10V\n"
        #     "• 支持手动逐条发送板卡校准命令并查看十六进制原始帧")
        # self.manual_cal_btn.clicked.connect(self.open_manual_calib_window)

        report_layout.addWidget(self.export_btn)
        report_layout.addWidget(self.import_btn)
        report_layout.addWidget(self.log_btn)
        # report_layout.addWidget(self.manual_cal_btn)
        report_group.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        left_panel.addWidget(report_group, 0)
        left_panel.addStretch(1)

        # 左栏宽度锁定：窗口缩放时只拉伸右侧图表区，左侧控件保持原尺寸
        left_panel_w = QWidget()
        left_panel_w.setLayout(left_panel)
        left_panel_w.setFixedWidth(372)
        left_panel_w.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        left_panel_w.setMinimumWidth(372)
        left_panel_w.setMaximumWidth(372)

        # 右侧标签页：AI 和 AO 两个独立的 TabWidget（互不干扰）
        self.tab_widget = QTabWidget()
        self.tab_widget.setStyleSheet("QTabBar::tab { font-size: 12px; font-weight: bold; padding: 8px 14px; }")
        for ch in self.ch_configs:
            tab = ChannelViewTab(ch, group=GROUP_AI)
            self.ch_tabs[ch["id"]] = tab
            self.tab_widget.addTab(tab, "")

        self.ao_tab_widget = QTabWidget()
        self.ao_tab_widget.setStyleSheet("QTabBar::tab { font-size: 12px; font-weight: bold; padding: 8px 14px; }")
        for ch in self.ao_ch_configs:
            tab = ChannelViewTab(ch, group=GROUP_AO)
            self.ao_tabs[ch["id"]] = tab
            self.ao_tab_widget.addTab(tab, "")

        self.group_tab_widget = QTabWidget()
        self.group_tab_widget.setStyleSheet(
            "QTabBar::tab { font-size: 13px; font-weight: bold; padding: 9px 22px; }")
        self.group_tab_widget.addTab(self.tab_widget, GROUP_LABEL[GROUP_AI])
        self.group_tab_widget.addTab(self.ao_tab_widget, GROUP_LABEL[GROUP_AO])

        self.refresh_channel_labels()

        body_layout.addWidget(left_panel_w, 0)
        body_layout.addWidget(self.group_tab_widget, 1)
        root_layout.addLayout(body_layout, 1)

        # 把两组连接控件的日志转发到状态栏
        self.psu_conn.log_msg.connect(self.append_log)
        self.dmm_conn.log_msg.connect(self.append_log)
        self.psu_conn.mode_changed.connect(
            lambda m: self._on_conn_mode_changed("psu", m)
        )
        self.dmm_conn.mode_changed.connect(
            lambda m: self._on_conn_mode_changed("dmm", m)
        )
        # 地址变更 → 联机状态失效
        self.psu_conn.addr_changed.connect(
            lambda: self._set_conn_state("none", "连接参数已变更，请重新连接")
        )
        self.dmm_conn.addr_changed.connect(
            lambda: self._set_conn_state("none", "连接参数已变更，请重新连接")
        )

        self.statusBar().showMessage(
            "就绪：顶部每台仪器可独立选择 LAN / USB / 串口，界面会自动切换对应的地址输入项。"
        )
        self.append_log("程序启动完成", "OK")
        if PYVISA_AVAILABLE:
            self.append_log("正在后台扫描 USB / VISA 仪器资源 …", "INFO")
            # 延后到窗口显示后再在后台线程扫描 VISA，避免 NI-VISA 异常时阻塞主窗口打开
            QTimer.singleShot(100, self._start_initial_usb_scan)
        else:
            self.append_log(f"PyVISA 不可用：{PYVISA_ERR}", "ERR")

    @staticmethod
    def _visalib_name() -> str:
        """读取当前 VISA 后端名；无可用后端时不应导致启动失败。"""
        try:
            rm, backend = _new_resource_manager()
            try:
                return f"{backend} ({rm.visalib})"
            finally:
                try:
                    rm.close()
                except Exception:
                    pass
        except Exception as e:
            return f"不可用（{e}）"

    def _on_conn_mode_changed(self, which: str, mode: str):
        """仪器通信方式切换后的联动处理"""
        conn = self.psu_conn if which == "psu" else self.dmm_conn
        label = "2280S 电源" if which == "psu" else "DMM7510 万用表"
        self.append_log(f"{label} 通信方式切换为 {mode}", "DEBUG")
        # 连接参数变了，之前的联机状态失效
        self._set_conn_state("none", "连接参数已变更，请重新连接")

        if mode == MODE_USB:
            # 切到 USB：按当前接口类型刷新资源并按型号自动选中
            pid = "2280" if which == "psu" else "7510"
            conn.refresh_usb_resources(silent=True)
            if conn.usb_iface == USB_IFACE_CDC:
                guess = guess_usb_serial_port(pid)
                kind = "USB 虚拟串口"
            else:
                guess = guess_usb_resource(pid)
                kind = "USBTMC 资源"
            if guess:
                conn.set_address(guess)
                self.append_log(f"{label} 自动选中 {kind}：{guess}", "OK")
            else:
                self.append_log(
                    f"{label} 未找到匹配的 {kind} (PID {pid})，请手动选择", "WARN")

        elif mode == "SERIAL":
            conn.refresh_serial_ports()

    def _start_initial_usb_scan(self):
        """在后台线程执行启动时的 VISA 资源扫描，避免阻塞主窗口打开。"""
        class _VisaInitWorker(QThread):
            done = Signal(str, list)

            def run(self):
                visalib = FiveChannelAIMainWindow._visalib_name()
                res = list_visa_resources(timeout=3.0)
                self.done.emit(visalib, res)

        w = _VisaInitWorker(self)
        w.done.connect(self._on_initial_usb_scan_done)
        w.finished.connect(w.deleteLater)
        self._visa_init_worker = w
        w.start()

    def _on_initial_usb_scan_done(self, visalib: str, res: list):
        """启动后台 VISA 扫描完成：填充下拉框并按型号自动选中。"""
        usb = [r for r in res if is_usbtmc_resource(r)]
        self.append_log(f"PyVISA 就绪，VISA 库：{visalib}", "DEBUG")
        if usb:
            self.append_log(f"USB 资源：{usb}", "INFO")
            for conn, pid, label in ((self.psu_conn, "2280", "2280S 电源"),
                                     (self.dmm_conn, "7510", "DMM7510 万用表")):
                conn.usb_combo.blockSignals(True)
                conn.usb_combo.clear()
                for r in usb:
                    conn.usb_combo.addItem(r, r)
                conn.usb_combo.blockSignals(False)
                # 仅按已知资源列表匹配，不再重复调用 list_visa_resources
                guess = next((r for r in usb if pid in r.upper()), None)
                if guess:
                    conn.set_address(guess)
                    self.append_log(f"{label} 已自动选中 USBTMC 资源：{guess}", "OK")
        else:
            self.append_log(
                "USB 资源：（无 / 扫描超时）。若仪器已连接但未识别，"
                "请重新插拔 USB 线或重启 NI-VISA 后点「⟳ 刷新」",
                "WARN",
            )

    def _autoselect_usb_defaults(self):
        """启动时按型号自动选中两台仪器的 USB 资源（USBTMC 或虚拟串口）"""
        for conn, pid, label in ((self.psu_conn, "2280", "2280S 电源"),
                                 (self.dmm_conn, "7510", "DMM7510 万用表")):
            conn.refresh_usb_resources(silent=True)
            if conn.usb_iface == USB_IFACE_CDC:
                guess = guess_usb_serial_port(pid)
                kind = "USB 虚拟串口"
            else:
                guess = guess_usb_resource(pid)
                kind = "USBTMC 资源"
            if guess:
                conn.set_address(guess)
                self.append_log(f"{label} 已自动选中 {kind}：{guess}", "OK")
            else:
                self.append_log(
                    f"{label} 未找到匹配的 {kind} (PID {pid})。"
                    "请在界面上手动选择或点击「⟳ 刷新」", "WARN")

    def append_log(self, msg: str, level: str = "INFO"):
        """输出日志到右下角状态栏（同时写入内存缓冲，供报告保存）"""
        if not msg:
            return
        ts = datetime.now().strftime("%H:%M:%S")
        # 使用纯文本标记，避免状态栏字体缺字导致方块
        prefix = {
            "INFO": "",
            "OK": "[OK]",
            "WARN": "[WARN]",
            "ERR": "[ERR]",
            "DEBUG": "[DBG]",
        }.get(level, "")
        line = f"[{ts}] {prefix} {msg}".strip()

        # 状态栏显示（带级别标记，便于快速识别）
        self.statusBar().showMessage(line)

        # 内存缓冲（供导出报告时写入）
        self.log_buffer.append((datetime.now().strftime("%Y-%m-%d %H:%M:%S"), level, msg))

        # 转发到所有打开的实时日志窗口（调试用）
        for win in list(self._log_windows):
            try:
                win.append(msg, level)
            except Exception:
                # 日志窗口异常不能影响主流程
                pass

    def refresh_usb_all(self, silent: bool = True):
        """刷新两台仪器的 USB 资源下拉，并按型号自动选中"""
        for conn, pid in ((self.psu_conn, "2280"), (self.dmm_conn, "7510")):
            resources = conn.refresh_usb_resources(silent=silent)
            if not resources:
                continue
            if conn.usb_iface == USB_IFACE_CDC:
                guess = guess_usb_serial_port(pid)
            else:
                guess = guess_usb_resource(pid)
            if guess:
                conn.usb_combo.blockSignals(True)
                i = conn.usb_combo.findData(guess)
                if i >= 0:
                    conn.usb_combo.setCurrentIndex(i)
                conn.usb_combo.blockSignals(False)
                conn.set_address(guess)

    def scan_usb_instruments(self):
        """扫描 USB 资源：刷新下拉、自动按型号选中、并实测 *IDN?"""
        if not PYVISA_AVAILABLE:
            QMessageBox.critical(
                self, "PyVISA 不可用",
                f"无法使用 USB 通信，因为 PyVISA 未正确安装：\n{PYVISA_ERR}\n\n"
                "请执行：pip install pyvisa\n"
                "并确认已安装 NI-VISA Runtime（https://www.ni.com/downloads）。\n\n"
                "若仪器被识别为「USB 串口设备」，可直接将 USB 接口类型切换为"
                "「虚拟串口 (COM)」，用 pyserial 直连，完全不需要 VISA。"
            )
            return

        self.append_log("=== 扫描 USB 资源 ===", "DEBUG")
        resources = list_visa_resources()
        usb_list = [r for r in resources if is_usbtmc_resource(r)]
        self.append_log(f"VISA 全部资源：{resources}", "DEBUG")

        if not usb_list:
            msg = (
                "当前 VISA 未枚举到任何 USB 设备。\n\n"
                f"可见的全部资源：\n{resources if resources else '（空）'}\n\n"
                "排查步骤：\n"
                "1. 用普通 USB 数据线（不能是充电线）连接仪器后面板 USB Type-B 口\n"
                "2. 打开设备管理器，确认出现「USB Test and Measurement Device (IVI)」\n"
                "3. 若显示未知设备，需安装 NI-VISA 自带的 Keithley USBTMC 驱动\n"
                "4. 关闭占用该仪器的其他软件（Keithley KickStart、SecureCRT 等）"
            )
            self.append_log("未发现 USB 设备", "ERR")
            QMessageBox.warning(self, "未发现 USB 设备", msg)
            return

        for r in usb_list:
            self.append_log(f"发现 USB 设备：{r}  (PID {usb_model_of(r)})", "OK")

        # 自动按型号选中并切换到 USB 模式
        psu_guess = guess_usb_resource("2280")
        dmm_guess = guess_usb_resource("7510")
        if psu_guess:
            self.psu_conn.set_mode(MODE_USB)
            self.psu_conn.set_address(psu_guess)
            self.append_log(f"2280S 电源 → {psu_guess}", "OK")
        if dmm_guess:
            self.dmm_conn.set_mode(MODE_USB)
            self.dmm_conn.set_address(dmm_guess)
            self.append_log(f"DMM7510 万用表 → {dmm_guess}", "OK")

        if not psu_guess and not dmm_guess:
            self.append_log("未能按型号自动匹配，请手动从下拉框选择", "WARN")

        # 立即实测 *IDN?
        self.append_log("---- 实测 *IDN? ----", "DEBUG")
        for label, res_name in [("电源 2280S", psu_guess), ("万用表 DMM7510", dmm_guess)]:
            if not res_name:
                continue
            client = None
            try:
                client = ScpiVisaClient(res_name, timeout=3.0)
                client.connect()
                idn = client.query("*IDN?")
                self.append_log(f"{label} → {idn}", "OK")
            except Exception as e:
                self.append_log(f"{label} ({res_name}) → {e}", "ERR")
            finally:
                if client:
                    client.close()

        self.statusBar().showMessage(f"USB 扫描完成，共发现 {len(usb_list)} 台设备。")

    # ==========================================
    # 联机状态指示
    # ==========================================
    @staticmethod
    def _fmt_v(v: float) -> str:
        """电压显示：去掉多余的尾随 0，但 0.01 这类小数要保留。"""
        s = f"{float(v):.3f}".rstrip("0").rstrip(".")
        return s if s else "0"

    @staticmethod
    def _btn_style_disconnected() -> str:
        """未连接：灰色"""
        return ("background-color: #616161; color: white; font-weight: bold; "
                "padding: 6px 12px;")

    @staticmethod
    def _btn_style_connected() -> str:
        """已连接：蓝色"""
        return ("background-color: #1565C0; color: white; font-weight: bold; "
                "padding: 6px 12px;")

    @staticmethod
    def _btn_style_failed() -> str:
        """连接失败：红色"""
        return ("background-color: #C62828; color: white; font-weight: bold; "
                "padding: 6px 12px;")

    def _set_conn_state(self, state: str, tip: str = ""):
        """
        更新联机状态按钮：

        state: "none" 未连接 / "ok" 已连接 / "fail" 连接失败
        """
        self._conn_state = state
        text, style = {
            "none": ("⚪ 未连接", self._btn_style_disconnected()),
            "ok": ("🔵 已连接 ✓", self._btn_style_connected()),
            "fail": ("🔴 连接失败", self._btn_style_failed()),
        }[state]
        self.ping_inst_btn.setText(text)
        self.ping_inst_btn.setStyleSheet(style)
        if tip:
            self.ping_inst_btn.setToolTip(tip)
        elif state == "ok":
            self.ping_inst_btn.setToolTip(
                "两台仪器均已连接。\n再次点击本按钮可断开连接。"
            )

    def test_instrument_connection(self):
        """
        联机按钮：第一次点击 = 连接检测（*IDN?），
        第二次点击 = 断开（把状态重置为「未连接」并释放仪器会话）。
        """
        # 已经处于「已连接」状态 → 本次点击改为「断开」
        if getattr(self, "_conn_state", "none") == "ok":
            self.disconnect_instruments()
            return
        self._do_connect_test()

    def disconnect_instruments(self):
        """断开：重置联机状态（仪器会话由各自的 client 自行关闭）。"""
        self._set_conn_state("none", "已断开。点击按钮可重新连接检测")
        self.append_log("已断开仪器连接（联机状态已重置）", "INFO")
        self.statusBar().showMessage("已断开。点击「⚪ 未连接」可重新检测连接。")

    def _do_connect_test(self):
        """一次检查电源与万用表的 *IDN? 验证通信是否畅通（LAN / USB / 串口均可）。"""
        self.append_log("=== 仪器联机检测 (*IDN?) ===", "DEBUG")
        msgs = []
        targets = [
            ("电源 2280S", self.psu_conn),
            ("万用表 DMM7510", self.dmm_conn),
        ]
        ok_count = 0
        for label, conn in targets:
            mode = conn.mode
            addr = conn.address
            if not addr:
                msgs.append(f"⚠️ {label} [{mode}] 地址为空，请先填写")
                self.append_log(f"{label} [{mode}] 地址为空", "WARN")
                continue
            client = None
            try:
                client = create_instrument_client(
                    mode, addr, timeout=8.0,
                    usb_iface=conn.usb_iface, baudrate=conn.baudrate,
                )
                client.connect()
                idn = client.query("*IDN?")
                ok_count += 1
                msgs.append(f"✓ {label} [{mode}] 连接成功：\n    {addr}\n    {idn}")
                self.append_log(f"{label} [{mode}] {addr} → {idn}", "OK")
            except Exception as e:
                msgs.append(f"✗ {label} [{mode}] ({addr}) 连接失败：\n    {str(e)}")
                self.append_log(f"{label} [{mode}] {addr} → {e}", "ERR")
            finally:
                if client:
                    client.close()

        # 状态指示：两台都通 → 蓝；全不通 → 红；其余 → 灰（部分连接）
        total = len(targets)
        if ok_count == total:
            self._set_conn_state("ok", f"两台仪器均已连接（{total}/{total}）")
        elif ok_count == 0:
            self._set_conn_state("fail", "两台仪器均连接失败，请检查地址与通信方式")
        else:
            self._set_conn_state(
                "none", f"部分仪器已连接（{ok_count}/{total}），请查看检测结果")

        # ---- 采集卡：建立长连接（保持到切换待测件或退出程序）----
        # ⚠️ 板卡为主动应答型：不发 run 就没有数据流。
        #    所以这里【只建 TCP、不判断有没有数据】。
        #    采集的启停由测试流程在开始前 run、结束后 exit 控制。
        board_addr = self.brd_ip_edit.text().strip()
        if board_addr:
            try:
                self.board_session.ensure_connected(board_addr)
                msgs.append(f"✓ 采集卡 [{board_addr}] TCP 连接成功\n"
                            f"    （板卡为主动应答型，测试开始时自动发送 run 启动推流）")
                self.append_log(f"采集卡 {board_addr} 已连接", "OK")
            except Exception as e:
                msgs.append(f"✗ 采集卡 [{board_addr}] 连接失败：\n    {str(e)}")
                self.append_log(f"采集卡 {board_addr} → {e}", "ERR")

        QMessageBox.information(self, "仪器联机检测结果", "\n\n".join(msgs))

    def run_deep_diagnosis(self):
        """
        深度诊断：逐环节探测两台仪器，定位 VI_ERROR_TMO 的确切发生位置。

        与「联机检测」的区别：联机检测只查 *IDN?，
        而 TMO 往往发生在「能连上但读不到数据」的环节，
        这里额外探测真实读数耗时。
        """
        self.append_log("=== 深度诊断 ===", "DEBUG")
        try:
            report = diagnose_all(
                self.psu_conn.mode, self.psu_conn.address,
                self.dmm_conn.mode, self.dmm_conn.address,
                psu_usb_iface=self.psu_conn.usb_iface,
                dmm_usb_iface=self.dmm_conn.usb_iface,
                psu_baud=self.psu_conn.baudrate,
                dmm_baud=self.dmm_conn.baudrate,
            )
        except Exception as e:
            QMessageBox.critical(self, "诊断失败", f"诊断过程中出错：\n{e}")
            return

        text = format_diagnosis(report)
        self.append_log(text.replace("\n", " | "), "DEBUG")

        box = QMessageBox(self)
        box.setWindowTitle("仪器深度诊断报告")
        box.setText(text)
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        exec_qt(box)

    def _group_meta(self, group: str):
        """返回 (btn_groups, ch_configs, ch_states, buttons, status_labels, ch_prefix)。"""
        if group == GROUP_AO:
            return (
                self.ao_btn_groups, self.ao_ch_configs, self.ao_ch_states,
                self.ao_buttons, self.ao_status_labels, "AO通道",
            )
        return (
            self.ai_btn_groups, self.ch_configs, self.ai_ch_states,
            self.ch_buttons, self.ch_status_labels, "通道",
        )

    def _btn_group_for_ch(self, group: str, ch_id: int) -> str:
        """返回指定通道所属的合并按键分组 key。"""
        btn_groups, *_ = self._group_meta(group)
        for gkey, _glabel, g_cids in btn_groups:
            if ch_id in g_cids:
                return gkey
        return btn_groups[0][0]

    def _build_group_tooltip(self, group: str, gkey: str) -> str:
        """生成合并按键的鼠标悬停提示（列出包含的通道及各自状态）。"""
        btn_groups, cfgs, states_map, _, _, ch_prefix = self._group_meta(group)
        ch_by_id = {ch["id"]: ch for ch in cfgs}
        g_cids = next((cids for k, _, cids in btn_groups if k == gkey), [])
        header = (
            f"点击后按顺序依次执行以下 {len(g_cids)} 个通道："
            if len(g_cids) > 1 else "点击执行以下通道："
        )
        lines = [header]
        for cid in g_cids:
            ch = ch_by_id.get(cid)
            if not ch:
                continue
            rng = format_v_range(ch["start_v"], ch["stop_v"])
            st = states_map.get(cid, "未测试")
            lines.append(f"  • {ch_prefix}{cid+1}：{ch['name']} ({rng})  [{st}]")
        return "\n".join(lines)

    def _refresh_group_status(self, group: str, gkey: str):
        """根据组内各通道状态刷新合并按键右侧状态标签与悬停提示。"""
        btn_groups, _, states_map, buttons, labels, _ = self._group_meta(group)
        lbl = labels.get(gkey)
        btn = buttons.get(gkey)
        if btn is not None:
            btn.setToolTip(self._build_group_tooltip(group, gkey))
        if lbl is None:
            return

        g_cids = next((cids for k, _, cids in btn_groups if k == gkey), [])
        states = [states_map.get(cid, "未测试") for cid in g_cids]
        total = len(g_cids)
        suffix = f"\n({total}/{total})" if total > 1 else ""

        if any(s == "测试中" for s in states):
            cur_idx = next((i + 1 for i, s in enumerate(states) if s == "测试中"), 1)
            lbl.setText(f"测试中\n({cur_idx}/{total})" if total > 1 else "测试中...")
            lbl.setStyleSheet(
                "background-color: #FFF9C4; color: #F57F17; font-weight: bold; "
                "padding: 4px; border-radius: 3px; font-size: 11px;")
        elif any(s in ("FAIL", "校准失败", "通信错误", "连接失败") for s in states):
            fail_s = next(s for s in states if s in ("FAIL", "校准失败", "通信错误", "连接失败"))
            lbl.setText(fail_s)
            lbl.setStyleSheet(
                "background-color: #FFCDD2; color: #B71C1C; font-weight: bold; "
                "padding: 4px; border-radius: 3px; font-size: 11px;")
        elif all(s == "PASS" for s in states):
            lbl.setText(f"PASS{suffix}")
            lbl.setStyleSheet(
                "background-color: #C8E6C9; color: #1B5E20; font-weight: bold; "
                "padding: 4px; border-radius: 3px; font-size: 11px;")
        elif all(s == "校准完成" for s in states):
            lbl.setText(f"校准完成{suffix}")
            lbl.setStyleSheet(
                "background-color: #C8E6C9; color: #1B5E20; font-weight: bold; "
                "padding: 4px; border-radius: 3px; font-size: 11px;")
        elif any(s == "已中止" for s in states):
            lbl.setText("已中止")
            lbl.setStyleSheet(
                "background-color: #E0E0E0; font-weight: bold; "
                "padding: 4px; border-radius: 3px; font-size: 11px;")
        elif any(s != "未测试" for s in states):
            done_n = sum(1 for s in states if s != "未测试")
            lbl.setText(f"已完成\n({done_n}/{total})")
            lbl.setStyleSheet(
                "background-color: #FFF9C4; color: #F57F17; font-weight: bold; "
                "padding: 4px; border-radius: 3px; font-size: 11px;")
        else:
            lbl.setText("未测试")
            lbl.setStyleSheet(
                "background-color: #E0E0E0; font-weight: bold; "
                "padding: 4px; border-radius: 3px; font-size: 11px;")

    def refresh_channel_labels(self):
        # 按钮文案与悬停提示随测试模式变化，让操作员一眼看出当前点按钮会做什么
        # ⚠️ 校准只作用于 AI 组，AO 按钮始终只做普通精度测试
        mode = self.cal_panel.mode
        if mode == MODE_CAL_THEN_PREC:
            ai_action = "校准+测试"
        elif mode == MODE_CALIBRATE:
            ai_action = "🎯 校准"
        else:
            ai_action = "▶ 精度测试"

        ch_by_id = {ch["id"]: ch for ch in self.ch_configs}
        for gkey, glabel, g_cids in self.ai_btn_groups:
            first_ch = ch_by_id.get(g_cids[0])
            rng = format_v_range(first_ch["start_v"], first_ch["stop_v"]) if first_ch else glabel
            self.ch_buttons[gkey].setText(f"{glabel} {ai_action} ({rng})")
            self.ch_buttons[gkey].setToolTip(self._build_group_tooltip(GROUP_AI, gkey))

        for ch in self.ch_configs:
            cid = ch["id"]
            rng = format_v_range(ch["start_v"], ch["stop_v"])
            self.ch_tabs[cid].apply_config(ch)
            self.tab_widget.setTabText(cid, f"通道{cid+1}: {ch['name']} ({rng})")

        ao_by_id = {ch["id"]: ch for ch in self.ao_ch_configs}
        for gkey, glabel, g_cids in self.ao_btn_groups:
            first_ch = ao_by_id.get(g_cids[0])
            rng = format_v_range(first_ch["start_v"], first_ch["stop_v"]) if first_ch else ""
            if len(g_cids) > 1:
                self.ao_buttons[gkey].setText(f"▶ {glabel} 精度测试 ({rng})")
            else:
                self.ao_buttons[gkey].setText(f"▶ {glabel} ({rng})")
            self.ao_buttons[gkey].setToolTip(self._build_group_tooltip(GROUP_AO, gkey))

        for ch in self.ao_ch_configs:
            cid = ch["id"]
            rng = format_v_range(ch["start_v"], ch["stop_v"])
            self.ao_tabs[cid].apply_config(ch)
            self.ao_tab_widget.setTabText(cid, f"AO{cid+1}: {ch['name']} ({rng})")

    def open_config_dialog(self):
        if self.worker and self.worker.isRunning():
            QMessageBox.warning(self, "正在测试", "请先停止当前测试再修改通道参数！")
            return
        # 依据当前所在的分组页签，打开对应组的配置对话框
        group = (GROUP_AO if self.group_tab_widget.currentIndex() == 1
                 else GROUP_AI)
        cfg_list = (self.ao_ch_configs if group == GROUP_AO
                    else self.ch_configs)
        dlg = ChannelConfigDialog(cfg_list, self, group=group)
        # 判稳峰峰阈值随通道参数一起配置：进入对话框时带入当前值
        dlg.stab_tol_spin.setValue(self.stab_tol_mv)
        if exec_qt(dlg) == QDialog.Accepted:
            if group == GROUP_AO:
                self.ao_ch_configs = dlg.cfg_list
            else:
                self.ch_configs = dlg.cfg_list
            self.stab_tol_mv = dlg.stab_tol_spin.value()
            self.refresh_channel_labels()
            fname = ("ao_channels_config.json" if group == GROUP_AO
                     else "channels_config.json")
            self.statusBar().showMessage(
                f"通道参数已更新并保存至 {fname}。"
                f"判稳峰峰阈值 {self.stab_tol_mv:.2f} mV。")

    # ==========================================
    # 测试模式（精度测试 / 校准 / 校准+精度）
    # ==========================================
    def on_cal_mode_changed(self, mode: str):
        """模式切换。开始按钮仍是各通道原有按钮。"""
        if mode == MODE_CAL_THEN_PREC:
            self.cal_panel.set_status(
                f"校准+测试：AI 通道先校准，"
                f"校准完成 {CAL_TO_PRECISION_DELAY_S:g}s 后自动做精度测试。"
                f"AO 通道直接做精度测试", "INFO")
            self.append_log("测试模式切换为「校准+测试」（仅 AI 通道校准）", "INFO")
        elif mode == MODE_CALIBRATE:
            self.cal_panel.set_status(
                "校准模式：AI 通道执行校准；AO 通道仍做精度测试", "INFO")
            self.append_log("测试模式切换为「校准」（仅 AI 通道校准）", "INFO")
        else:
            self.cal_panel.set_status("精度模式：点击通道按钮执行精度测试", "INFO")
            self.append_log("测试模式切换为「精度」", "INFO")
        # 通道按钮文字跟着模式变
        self.refresh_channel_labels()

    def start_ai_group_test(self, gkey: str):
        """按顺序依次执行 AI 合并分组内的全部通道（10V 组: P1→P2；5V 组: 压力→速率→阀门开度）。"""
        g_cids = next((cids for k, _, cids in self.ai_btn_groups if k == gkey), [])
        if not g_cids:
            return
        self._pending_queue = [(GROUP_AI, cid) for cid in g_cids[1:]]
        self._start_test(GROUP_AI, g_cids[0])

    def start_ao_group_test(self, gkey: str):
        """按顺序依次执行 AO 合并分组内的全部通道（AO_10V: AO1→AO2；AO_5V: AO3）。"""
        g_cids = next((cids for k, _, cids in self.ao_btn_groups if k == gkey), [])
        if not g_cids:
            return
        self._pending_queue = [(GROUP_AO, cid) for cid in g_cids[1:]]
        self._start_test(GROUP_AO, g_cids[0])

    def start_channel_test(self, ch_id: int):
        """启动单个 AI（模拟量输入）通道测试"""
        self._pending_queue.clear()
        self._start_test(GROUP_AI, ch_id)

    def start_ao_test(self, ch_id: int):
        """启动单个 AO（模拟量输出）通道测试"""
        self._pending_queue.clear()
        self._start_test(GROUP_AO, ch_id)

    @staticmethod
    def _parse_scanned_barcode(raw: str) -> tuple[str, str]:
        """
        解析扫码枪输入的合并条码（如 CACB-080-182011226-0001）：
          • 前 12 位为设备名称（CACB-080-182）
          • 后 11 位为设备编号（011226-0001，格式 XXXXXX-XXXX）
        未匹配合并格式时原样作为设备编号返回。
        """
        s = (raw or "").strip()
        if not s:
            return "", ""
        m = re.match(r"^(.+?)(\d{6}-\d{4})$", s)
        if m and m.group(1):
            return m.group(1).strip(), m.group(2).strip()
        if len(s) == 23:
            return s[:12].strip(), s[12:].strip()
        return "", s

    def _try_split_scanned_sn(self) -> tuple[str, str]:
        """若设备编号框内是合并条码，自动拆分为「设备名称 + 设备编号」并回填界面。"""
        raw = self.sn_input.text().strip()
        dev_name, sn = self._parse_scanned_barcode(raw)
        if dev_name:
            self.dev_name_input.setText(dev_name)
            self.sn_input.setText(sn)
            self.append_log(f"扫码自动拆分：设备名称 = {dev_name}，设备编号 = {sn}", "OK")
        return self.dev_name_input.text().strip(), self.sn_input.text().strip()

    def _on_sn_scanned(self):
        """扫码枪回车触发：自动拆分设备名称与设备编号。"""
        self._try_split_scanned_sn()

    def _start_test(self, group: str, ch_id: int):
        device_name, sn = self._try_split_scanned_sn()
        if not sn:
            self._pending_queue.clear()
            QMessageBox.warning(self, "缺少设备编号", "请先输入或扫描待测件的【设备编号 (SN)】！")
            self.sn_input.setFocus()
            return
        if self.worker and self.worker.isRunning():
            return
        # 【已注释】手动校准窗口占用检查
        # if (self._manual_calib_window is not None
        #         and self._manual_calib_window.is_connected()):
        #     self._pending_queue.clear()
        #     QMessageBox.warning(
        #         self, "手动校准窗口正在占用仪器",
        #         "「手动校准」窗口当前已连接电源与万用表。\n"
        #         "请先在手动校准窗口点击「断开仪器」或关闭该窗口，再开始自动测试。")
        #     return

        is_ao = (group == GROUP_AO)
        cfg_list = self.ao_ch_configs if is_ao else self.ch_configs
        tabs = self.ao_tabs if is_ao else self.ch_tabs
        buttons = self.ao_buttons if is_ao else self.ch_buttons
        results_map = self.ao_results if is_ao else self.all_ch_results
        tab_widget = self.ao_tab_widget if is_ao else self.tab_widget

        self.group_tab_widget.setCurrentIndex(1 if is_ao else 0)
        tab_widget.setCurrentIndex(ch_id)
        tabs[ch_id].clear_data()
        results_map[ch_id] = []

        for btn in list(buttons.values()) + list(self.ch_buttons.values()) + list(self.ao_buttons.values()):
            btn.setEnabled(False)
        self.stop_btn.setEnabled(True)

        gkey = self._btn_group_for_ch(group, ch_id)
        states_map = self.ao_ch_states if is_ao else self.ai_ch_states
        states_map[ch_id] = "测试中"
        self._refresh_group_status(group, gkey)

        # 采集卡长连接：必须真实连接成功，绝不退回模拟假数据
        board_addr = self.brd_ip_edit.text().strip()
        if not board_addr:
            self._pending_queue.clear()
            for btn in list(self.ch_buttons.values()) + list(self.ao_buttons.values()):
                btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            states_map[ch_id] = "连接失败"
            self._refresh_group_status(group, gkey)
            QMessageBox.critical(self, "缺少采集卡地址", "请先填写采集卡 IP:端口，再开始测试。")
            return
        try:
            self.board_session.ensure_connected(board_addr)
        except Exception as e:
            self._pending_queue.clear()
            for btn in list(self.ch_buttons.values()) + list(self.ao_buttons.values()):
                btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            states_map[ch_id] = "连接失败"
            self._refresh_group_status(group, gkey)
            self.append_log(f"采集卡 {board_addr} 连接失败，已中止测试：{e}", "ERR")
            QMessageBox.critical(self, "采集卡连接失败", f"无法连接采集卡 {board_addr}：\n\n{e}")
            return

        common_params = {
            "sn": sn,
            "device_name": device_name,
            "group": group,
            "psu_mode": self.psu_conn.mode,
            "psu_addr": self.psu_conn.address,
            "psu_usb_iface": self.psu_conn.usb_iface,
            "psu_baudrate": self.psu_conn.baudrate,
            "dmm_mode": self.dmm_conn.mode,
            "dmm_addr": self.dmm_conn.address,
            "dmm_usb_iface": self.dmm_conn.usb_iface,
            "dmm_baudrate": self.dmm_conn.baudrate,
            "brd_ip": self.brd_ip_edit.text().strip(),
            "min_delay_ms": self.min_delay_spin.value(),
            "stab_tol_mv": self.stab_tol_mv,
            # ---- 测试模式相关 ----
            # cal_mode           : MODE_PRECISION / MODE_CALIBRATE / MODE_CAL_THEN_PREC
            #                      决定走哪条流程（校准走板卡协议 CALIB_START/POINT/ABORT）
            # do_calibrate        : 是否先做校准
            # cal_then_precision  : 校准完成后是否自动接着做精度测试
            "cal_mode": self.cal_panel.mode,
            "do_calibrate": self.cal_panel.is_calibrate,
            "cal_then_precision": (self.cal_panel.mode == MODE_CAL_THEN_PREC),
            "cal_to_precision_delay_s": CAL_TO_PRECISION_DELAY_S,
        }

        self.worker = ChannelTestWorker(cfg_list[ch_id], common_params,
                                        board_session=self.board_session)
        self.worker.point_measured.connect(self.on_point_measured)
        self.worker.channel_finished.connect(self.on_channel_finished)
        self.worker.log_msg.connect(self.append_log)
        self.worker.start()

    # 【已删除】「板卡校准 —— 请接线」弹窗
    #
    # 板卡校准不再需要人工确认：
    #   • 零点   → 电源电压自动归零（输出保持开启），板卡读 0V
    #   • 满量程 → 由电源供给，并用万用表整定到目标电压
    # 现场电压若需人工设置，只在日志里提示，不再弹窗打扰操作员。
    #
    # def on_operator_prompt(self, ch_id, point_name, target_v):
    #     ...  （原弹窗实现）

    def stop_test(self):
        self._pending_queue.clear()
        if self.worker:
            self.worker.stop()

    # 【已删除】on_calibration_done（旧的 K/D 校准回调）
    #   校准由板卡自己完成（板卡把参数写入 EEPROM），
    #   上位机不再拟合 k/b，也没有标定系数缓存。
    #   板卡校准的进度直接看日志。

    def on_point_measured(self, group, ch_id, idx, set_v, dmm_v, board_v, abs_err_mv, rel_err_pct, settle_ms, is_pass):
        tabs = self.ao_tabs if group == GROUP_AO else self.ch_tabs
        tabs[ch_id].append_point(idx, set_v, dmm_v, board_v, abs_err_mv, rel_err_pct, settle_ms, is_pass)

    def on_channel_finished(self, group, ch_id, results, stopped, err_msg):
        is_ao = (group == GROUP_AO)
        gkey = self._btn_group_for_ch(group, ch_id)
        states_map = self.ao_ch_states if is_ao else self.ai_ch_states
        cfg_list = self.ao_ch_configs if is_ao else self.ch_configs
        results_map = self.ao_results if is_ao else self.all_ch_results
        tab_widget = self.ao_tab_widget if is_ao else self.tab_widget
        ch_tag = f"AO通道{ch_id+1}" if is_ao else f"通道{ch_id+1}"

        def _unlock_buttons():
            for btn in list(self.ch_buttons.values()) + list(self.ao_buttons.values()):
                btn.setEnabled(True)
            self.stop_btn.setEnabled(False)

        def _continue_queue_or_unlock():
            if self._pending_queue:
                next_grp, next_cid = self._pending_queue.pop(0)
                next_cfgs = self.ao_ch_configs if next_grp == GROUP_AO else self.ch_configs
                next_tag = f"AO通道{next_cid+1}" if next_grp == GROUP_AO else f"通道{next_cid+1}"
                self.append_log(
                    f"自动继续同组下一个通道：{next_tag}【{next_cfgs[next_cid]['name']}】 …",
                    "INFO",
                )
                QTimer.singleShot(250, lambda g=next_grp, cid=next_cid: self._start_test(g, cid))
            else:
                _unlock_buttons()

        if err_msg:
            self._pending_queue.clear()
            _unlock_buttons()
            # ⚠️ 校准失败【不是】通信错误 —— 仪器通信是好的，
            #    而是板卡判定了「电压不符」。两种情况分开显示。
            if err_msg.startswith(CALIB_FAIL):
                states_map[ch_id] = "校准失败"
                self._refresh_group_status(group, gkey)
                self.append_log(
                    f"{ch_tag}【{cfg_list[ch_id]['name']}】{err_msg}"
                    f"（请查看日志中的诊断信息）",
                    "ERR",
                )
                return
            states_map[ch_id] = "通信错误"
            self._refresh_group_status(group, gkey)
            QMessageBox.critical(self, "仪器通信错误", f"{err_msg}\n\n已触发安全保护，电源输出已归零关闭。")
            return

        if stopped:
            self._pending_queue.clear()
            _unlock_buttons()
            states_map[ch_id] = "已中止"
            self._refresh_group_status(group, gkey)
            return

        if not results:
            # 没有精度数据、也没被中止 → 校准模式正常完成
            ch = cfg_list[ch_id]
            states_map[ch_id] = "校准完成"
            self._refresh_group_status(group, gkey)
            tab_widget.setTabText(ch_id, f"{ch_tag}: {ch['name']} [已校准]")
            self.append_log(
                f"{ch_tag}【{ch['name']}】板卡校准完成"
                f"（校准模式不产生精度测试数据）",
                "OK",
            )
            _continue_queue_or_unlock()
            return

        results_map[ch_id] = results
        ch_pass = all(r["pass"] for r in results)
        ch = cfg_list[ch_id]

        # 判定结果（只按最大误差阈值二分：PASS / FAIL），随状态标签一起显示
        acc = ChannelAccuracyEvaluator.evaluate(ch, results)
        max_err = acc["max_abs_err_mv"]

        if ch_pass:
            states_map[ch_id] = "PASS"
            self._refresh_group_status(group, gkey)
            tab_widget.setTabText(ch_id, f"{ch_tag}: {ch['name']} [PASS]")
            self.append_log(
                f"{ch_tag}【{ch['name']}】完成：PASS  "
                f"最大误差 {max_err:.3f}mV (阈值 ±{ch['tol_mv']}mV)  "
                f"相对误差 {acc['rel_err_pct']:.4f}%FS  INL {acc['lin_err_mv']:.3f}mV  "
                f"增益误差 {acc['gain_err_pct']:+.4f}%",
                "OK",
            )
        else:
            states_map[ch_id] = "FAIL"
            self._refresh_group_status(group, gkey)
            tab_widget.setTabText(ch_id, f"{ch_tag}: {ch['name']} [FAIL]")
            self.append_log(
                f"{ch_tag}【{ch['name']}】未通过：最大误差 {max_err:.3f}mV "
                f"超出阈值 ±{ch['tol_mv']}mV，超差点数 {acc['fail_points']} 个",
                "ERR",
            )

        # AI 10V + AI 5V（全部 5 路 AI）与 AO 10V（AO1、AO2，不含 AO3）都测完 → 自动出报告
        report_ao_configs = [c for c in self.ao_ch_configs if c["id"] != 2]
        ai_done = all(len(self.all_ch_results[c["id"]]) > 0 for c in self.ch_configs)
        ao_done = all(len(self.ao_results[c["id"]]) > 0 for c in report_ao_configs)
        should_auto_report = (
            ai_done and ao_done
            and not self._pending_queue
            and not (is_ao and ch_id == 2)
        )

        _continue_queue_or_unlock()

        if should_auto_report:
            self.export_full_report(auto_triggered=True)

    def export_full_report(self, auto_triggered=False):
        device_name, sn = self._try_split_scanned_sn()
        if not sn:
            QMessageBox.warning(self, "缺少设备编号", "请先填写设备编号 (SN) 再生成报告！")
            return

        # 报告包含 AI 全部 5 路 + AO1/AO2（不含 AO3）
        report_ao_configs = [c for c in self.ao_ch_configs if c["id"] != 2]
        ai_tested = sum(1 for c in self.ch_configs if len(self.all_ch_results[c["id"]]) > 0)
        ao_tested = sum(1 for c in report_ao_configs if len(self.ao_results[c["id"]]) > 0)
        total_channels = len(self.ch_configs) + len(report_ao_configs)
        tested_count = ai_tested + ao_tested
        if tested_count == 0:
            QMessageBox.warning(self, "无测试数据", "当前尚未测试任何通道。")
            return

        if not auto_triggered and tested_count < total_channels:
            reply = QMessageBox.question(
                self, "部分通道未测试",
                f"当前仅完成了 {tested_count}/{total_channels} 个通道的测试"
                f"（AI {ai_tested}/{len(self.ch_configs)}，AO {ao_tested}/{len(report_ao_configs)}），"
                "确定要提前生成报告吗？",
                QMessageBox.Yes | QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                return

        common_params = {
            "sn": sn,
            "device_name": device_name,
            "psu_mode": self.psu_conn.mode,
            "psu_addr": self.psu_conn.address,
            "dmm_mode": self.dmm_conn.mode,
            "dmm_addr": self.dmm_conn.address,
            "brd_ip": self.brd_ip_edit.text().strip(),
            "min_delay_ms": self.min_delay_spin.value(),
            "stab_tol_mv": self.stab_tol_mv,
        }
        report_path = MultiChannelReportGenerator.generate(
            common_params, self.ch_configs, self.all_ch_results, self.log_buffer,
            ao_ch_configs=report_ao_configs, ao_results=self.ao_results,
        )
        self.last_report_path = report_path
        self.append_log(f"汇总报告已生成：{report_path.name}", "OK")

        if auto_triggered:
            # 无论用户选「是」还是「否」，报告此时都已经生成并保存
            self.statusBar().showMessage(f"全部通道测试完成，报告已保存：{report_path.name}")
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Question)
            box.setWindowTitle("报告已自动生成")
            box.setText(
                f"AI 10V、AI 5V、AO 10V 已全部检测完成，报告已生成：\n\n"
                f"文件：{report_path.name}\n"
                f"路径：{report_path.parent.resolve()}\n\n"
                f"是否切换下一个待测件？"
            )
            yes_btn = box.addButton("是", QMessageBox.YesRole)
            box.addButton("否", QMessageBox.NoRole)
            box.setDefaultButton(yes_btn)
            exec_qt(box)
            if box.clickedButton() == yes_btn:
                self.reset_for_next_device()
            return

        self.statusBar().showMessage(f"报告已保存，正在打开: {report_path.resolve()}")

        # 手动导出：生成后立即打开报告
        opened = self.open_report_file(report_path)

        msg = (
            f"设备 [{sn}] 的报告已生成。\n\n"
            f"文件：{report_path.name}\n"
            f"路径：{report_path.parent.resolve()}"
        )
        if opened:
            msg += "\n\n已在 Excel 中打开报告。"
        QMessageBox.information(self, "报告已生成", msg)

    # ==========================================
    # 历史报告查看窗口
    # ==========================================
    def open_history_window(self):
        """打开独立的历史报告查看窗口（可重复打开多个）"""
        win = HistoryViewerWindow()
        win.setAttribute(Qt.WA_DeleteOnClose, True)
        self._history_windows.append(win)
        win.show()
        win.raise_()
        win.activateWindow()
        self.append_log("已打开历史报告查看窗口", "INFO")
        return win

    # ==========================================
    # 实时日志窗口（调试用）
    # ==========================================
    def open_log_window(self):
        """打开独立的实时日志窗口（可重复打开多个）"""
        win = LogWindow()
        win.setAttribute(Qt.WA_DeleteOnClose, True)
        self._log_windows.append(win)

        # 把已有的历史日志回灌进去（避免刚打开时是空的）
        for ts, level, msg in self.log_buffer:
            # log_buffer 的 ts 是 "YYYY-MM-DD HH:MM:SS"，日志窗口只显示时分秒
            win.append(msg, level, ts=ts[11:] if len(ts) >= 19 else None)

        win.show()
        win.raise_()
        win.activateWindow()
        self.append_log("已打开实时日志窗口", "INFO")
        return win

    # 【已注释】手动校准窗口（暂不启用）
    # def open_manual_calib_window(self):
    #     """打开手动校准窗口（0V / 5V / 10V 万用表闭环反馈输出 + 手动板卡校准）。"""
    #     if self.worker and self.worker.isRunning():
    #         QMessageBox.warning(self, "正在测试", "请先停止当前通道测试，再打开手动校准窗口！")
    #         return
    #
    #     if self._manual_calib_window is not None:
    #         self._manual_calib_window.show()
    #         self._manual_calib_window.raise_()
    #         self._manual_calib_window.activateWindow()
    #         return self._manual_calib_window
    #
    #     def _get_inst_params():
    #         return {
    #             "psu_mode": self.psu_conn.mode,
    #             "psu_addr": self.psu_conn.address,
    #             "psu_usb_iface": self.psu_conn.usb_iface,
    #             "psu_baudrate": self.psu_conn.baudrate,
    #             "dmm_mode": self.dmm_conn.mode,
    #             "dmm_addr": self.dmm_conn.address,
    #             "dmm_usb_iface": self.dmm_conn.usb_iface,
    #             "dmm_baudrate": self.dmm_conn.baudrate,
    #         }
    #
    #     win = ManualCalibWindow(
    #         get_inst_params=_get_inst_params,
    #         board_session=self.board_session,
    #         get_board_addr=lambda: self.brd_ip_edit.text().strip(),
    #         ch_configs=self.ch_configs,
    #     )
    #     win.setAttribute(Qt.WA_DeleteOnClose, True)
    #     win.destroyed.connect(lambda: setattr(self, "_manual_calib_window", None))
    #     self._manual_calib_window = win
    #     win.show()
    #     win.raise_()
    #     win.activateWindow()
    #     self.append_log("已打开手动校准窗口", "INFO")
    #     return win

    # ==========================================
    # 板卡通信调试窗口（调试用）
    # ==========================================
    # ==========================================
    # 【已注释】板卡通信调试窗口（调试用）
    #
    # 通信已调通，功能已并入主窗口：
    #   • 板卡校准 → 「测试模式」里的「校准」/「校准+测试」
    #   • 十六进制帧 → 校准日志里输出实际发送/应答字节
    #
    # 需要时把下面的注释打开，并恢复 __init__ 里的按钮创建代码。
    # ==========================================
    # def open_board_debug_window(self):
    #     """打开独立的板卡通信调试窗口（不需要电源 / 万用表）"""
    #     # 板卡只允许单客户端：主窗口若已连着采集卡，先提示用户断开
    #     if self.board_session.is_alive():
    #         QMessageBox.warning(
    #             self, "采集卡已占用",
    #             "主窗口当前已连接采集卡，而板卡只允许单客户端。\n\n"
    #             "请先在主窗口断开采集卡（点「🔄 切换下一台待测件」或重启程序），"
    #             "再打开板卡通信调试窗口。")
    #
    #     win = BoardCommTestWindow()
    #     win.setAttribute(Qt.WA_DeleteOnClose, True)
    #     self._board_debug_windows.append(win)
    #     win.show()
    #     win.raise_()
    #     win.activateWindow()
    #     self.append_log("已打开板卡通信调试窗口", "INFO")
    #     return win

    def reset_for_next_device(self):
        if self.worker and self.worker.isRunning():
            return
        self.sn_input.clear()
        self.dev_name_input.clear()
        self.sn_input.setFocus()
        # 换待测件 → 采集卡重连（采集卡只允许单客户端，必须先断开旧的）
        self.board_session.close()
        self.append_log("采集卡连接已断开（切换待测件，将重新连接）", "DEBUG")
        self._pending_queue.clear()
        for ch in self.ch_configs:
            cid = ch["id"]
            self.all_ch_results[cid] = []
            self.ch_tabs[cid].clear_data()
            self.ai_ch_states[cid] = "未测试"
        for gkey, _, _ in self.ai_btn_groups:
            self._refresh_group_status(GROUP_AI, gkey)
        for ch in self.ao_ch_configs:
            cid = ch["id"]
            self.ao_results[cid] = []
            self.ao_tabs[cid].clear_data()
            self.ao_ch_states[cid] = "未测试"
        for gkey, _, _ in self.ao_btn_groups:
            self._refresh_group_status(GROUP_AO, gkey)
        self.refresh_channel_labels()
        # 清空日志缓冲，保证下一台待测件的报告不混入上次日志
        self.log_buffer.clear()
        self.append_log("已切换到下一台待测件，所有通道数据与日志已重置", "INFO")

    def closeEvent(self, event):
        """关闭窗口时释放采集卡连接与后台线程。"""
        # if self._manual_calib_window is not None:
        #     self._manual_calib_window.close()
        self.board_session.close()
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.worker.wait(3000)
        super().closeEvent(event)

    @staticmethod
    def _open_path_in_os(path: Path) -> None:
        """跨平台用系统默认程序打开文件（Windows / macOS / Linux）。"""
        s = str(path.resolve())
        if sys.platform.startswith("win"):
            os.startfile(s)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", s])
        else:
            subprocess.Popen(["xdg-open", s])

    def open_report_file(self, path: Path) -> bool:
        """用系统默认程序（Excel / Numbers）打开报告文件，返回是否成功打开"""
        try:
            path = Path(path).resolve()
            if not path.exists():
                self.append_log(f"报告文件不存在：{path}", "ERR")
                return False
            self._open_path_in_os(path)
            self.append_log(f"已在默认程序中打开报告：{path.name}", "OK")
            return True
        except Exception as e:
            self.append_log(f"打开报告失败：{e}", "ERR")
            QMessageBox.warning(
                self, "打开报告失败",
                f"无法自动打开报告文件：\n{e}\n\n请手动打开：\n{path}"
            )
            return False

    def open_last_report(self):
        """（保留备用）手动打开最近一次生成的报告"""
        if self.last_report_path and self.last_report_path.exists():
            self._open_path_in_os(self.last_report_path)