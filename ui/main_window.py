"""主窗口：模拟量采集精度测试系统的界面装配与交互。"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDoubleSpinBox, QFileDialog, QGridLayout, QGroupBox,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton, QSizePolicy,
    QSpinBox, QTabWidget, QVBoxLayout, QHBoxLayout, QWidget,
)

from core.config import load_channels_config
from core.constants import MODE_LAN, MODE_USB, USB_IFACE_CDC
from core.diagnostics import diagnose_all, format_diagnosis
from core.evaluator import ChannelAccuracyEvaluator
from core.report import MultiChannelReportGenerator
from core.transport import (
    PYVISA_AVAILABLE, PYVISA_ERR, ScpiVisaClient, create_instrument_client,
    guess_usb_resource, guess_usb_serial_port, is_usbtmc_resource,
    list_visa_resources, _new_resource_manager,
)
from core.worker import ChannelTestWorker

from .channel_dialog import ChannelConfigDialog
from .channel_tab import ChannelViewTab
from .connection_widget import InstrumentConnectionWidget
from .history_window import HistoryViewerWindow


class FiveChannelAIMainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("模拟量精度测试系统")
        self.resize(1380, 840)

        self.ch_configs = load_channels_config()
        self.worker = None
        self.all_ch_results = {ch["id"]: [] for ch in self.ch_configs}
        self.ch_buttons = {}
        self.ch_status_labels = {}
        self.ch_tabs = {}
        self.last_report_path = None
        self.log_buffer: list[tuple[str, str, str]] = []
        self._history_windows: list[HistoryViewerWindow] = []
        # 联机状态：none 未连接 / ok 已连接 / fail 连接失败
        # 按钮在「已连接」状态下再次点击即视为断开
        self._conn_state = "none"

        pg.setConfigOption("background", "#1E1E1E")
        pg.setConfigOption("foreground", "#D4D4D4")
        self.init_ui()

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)

        # 顶部仪器连接配置栏（支持 LAN / USB / RS-232，按方式动态切换输入项）
        net_group = QGroupBox("仪器连接（Keithley 2280S / DMM7510 · LAN / USB / 串口）")
        net_layout = QHBoxLayout(net_group)

        self.psu_conn = InstrumentConnectionWidget(MODE_LAN, "169.254.103.10", self)
        self.dmm_conn = InstrumentConnectionWidget(MODE_LAN, "192.168.1.102", self)

        self.brd_ip_edit = QLineEdit("192.168.1.103:8080")
        self.brd_ip_edit.setFixedWidth(140)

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
            "逐环节探测两台仪器（环境→资源→会话→*IDN?→读电压），\n"
            "精确定位 VI_ERROR_TMO 发生在哪一步"
        )
        self.diag_btn.clicked.connect(self.run_deep_diagnosis)

        self.cfg_btn = QPushButton("⚙️ 通道参数配置")
        self.cfg_btn.setStyleSheet("background-color: #455A64; color: white; font-weight: bold; padding: 6px 12px;")
        self.cfg_btn.clicked.connect(self.open_config_dialog)

        net_layout.addWidget(QLabel("激励源:"))
        net_layout.addWidget(self.psu_conn, 1)
        net_layout.addWidget(QLabel("基准表:"))
        net_layout.addWidget(self.dmm_conn, 1)
        net_layout.addWidget(QLabel("板卡:"))
        net_layout.addWidget(self.brd_ip_edit)
        net_layout.addWidget(self.ping_inst_btn)
        net_layout.addWidget(self.diag_btn)
        net_layout.addWidget(self.cfg_btn)
        net_layout.setStretch(1, 1)
        net_layout.setStretch(3, 1)
        root_layout.addWidget(net_group, 0)

        body_layout = QHBoxLayout()
        body_layout.setSpacing(8)

        # 左侧操作面板：宽度固定，不随窗口拉伸变形
        left_panel = QVBoxLayout()
        left_panel.setSpacing(10)
        left_panel.setContentsMargins(0, 0, 0, 0)

        sn_group = QGroupBox("1. 设备编号 (SN)")
        sn_layout = QVBoxLayout(sn_group)
        self.sn_input = QLineEdit()
        self.sn_input.setPlaceholderText("扫描或输入设备编号（如 SN2026001）...")
        self.sn_input.setStyleSheet("font-size: 14px; font-weight: bold; padding: 6px; border: 2px solid #1976D2;")
        new_dut_btn = QPushButton("🔄 切换下一台设备（清空数据）")
        new_dut_btn.setMinimumHeight(38)
        new_dut_btn.setStyleSheet("font-size: 13px; font-weight: bold; padding: 8px 12px;")
        new_dut_btn.clicked.connect(self.reset_for_next_device)
        sn_layout.addWidget(self.sn_input)
        sn_layout.addWidget(new_dut_btn)
        sn_group.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        left_panel.addWidget(sn_group, 0)

        ch_group = QGroupBox("2. 分路测试")
        ch_grid = QGridLayout(ch_group)
        ch_grid.setVerticalSpacing(8)
        for ch in self.ch_configs:
            ch_id = ch["id"]
            btn = QPushButton()
            btn.setStyleSheet("text-align: left; font-size: 13px; font-weight: bold; padding: 9px 12px; background-color: #1565C0; color: white;")
            btn.clicked.connect(lambda checked=False, cid=ch_id: self.start_channel_test(cid))

            lbl = QLabel("未测试")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setMinimumWidth(96)
            lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
            lbl.setStyleSheet("background-color: #E0E0E0; font-weight: bold; padding: 4px; border-radius: 3px; font-size: 11px;")

            ch_grid.addWidget(btn, ch_id, 0)
            ch_grid.addWidget(lbl, ch_id, 1)
            self.ch_buttons[ch_id] = btn
            self.ch_status_labels[ch_id] = lbl

        self.stop_btn = QPushButton("■ 紧急停止当前测试（电源归零）")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setMinimumHeight(38)
        self.stop_btn.setStyleSheet("background-color: #C62828; color: white; font-size: 13px; font-weight: bold; padding: 8px 12px;")
        self.stop_btn.clicked.connect(self.stop_test)
        ch_grid.addWidget(self.stop_btn, len(self.ch_configs), 0, 1, 2)
        # 通道按钮行保持自然高度，不抢占多余空间
        for r in range(len(self.ch_configs)):
            ch_grid.setRowStretch(r, 0)
        left_panel.addWidget(ch_group, 1)

        rep_group = QGroupBox("3. 判稳设置与报告导出")
        rep_layout = QGridLayout(rep_group)

        self.min_delay_spin = QSpinBox()
        self.min_delay_spin.setRange(20, 5000)
        self.min_delay_spin.setSingleStep(20)
        self.min_delay_spin.setValue(100)
        self.min_delay_spin.setSuffix(" ms")

        self.stab_tol_spin = QDoubleSpinBox()
        self.stab_tol_spin.setRange(0.01, 10.0)
        self.stab_tol_spin.setDecimals(2)
        self.stab_tol_spin.setSingleStep(0.05)
        self.stab_tol_spin.setValue(0.20)
        self.stab_tol_spin.setSuffix(" mV")

        self.sim_inst_chk = QCheckBox("离线仿真模式（未接仪器时勾选）")
        self.sim_fault_chk = QCheckBox("模拟通道 2 超差（演示 FAIL）")

        self.export_btn = QPushButton("📄 生成汇总报告 (Excel)")
        self.export_btn.setStyleSheet("background-color: #2E7D32; color: white; font-size: 13px; font-weight: bold; padding: 10px;")
        self.export_btn.setToolTip("含精度评定总览、逐点明细、运行日志，生成后自动打开")
        self.export_btn.clicked.connect(self.export_full_report)

        self.import_btn = QPushButton("📂 历史报告查看")
        self.import_btn.setStyleSheet("background-color: #00695C; color: white; font-size: 13px; font-weight: bold; padding: 10px;")
        self.import_btn.setToolTip("打开独立窗口，查看/对比历史报告曲线")
        self.import_btn.clicked.connect(self.open_history_window)

        rep_layout.addWidget(QLabel("最小建立延时:"), 0, 0)
        rep_layout.addWidget(self.min_delay_spin, 0, 1)
        rep_layout.addWidget(QLabel("判稳峰峰阈值:"), 1, 0)
        rep_layout.addWidget(self.stab_tol_spin, 1, 1)
        rep_layout.addWidget(self.sim_inst_chk, 2, 0, 1, 2)
        rep_layout.addWidget(self.sim_fault_chk, 3, 0, 1, 2)
        rep_layout.addWidget(self.export_btn, 4, 0, 1, 2)
        rep_layout.addWidget(self.import_btn, 5, 0, 1, 2)
        rep_layout.setRowStretch(6, 1)
        rep_group.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        left_panel.addWidget(rep_group, 2)

        # 左栏宽度锁定：窗口缩放时只拉伸右侧图表区，左侧控件保持原尺寸
        left_panel_w = QWidget()
        left_panel_w.setLayout(left_panel)
        left_panel_w.setFixedWidth(340)
        left_panel_w.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        left_panel_w.setMinimumWidth(340)
        left_panel_w.setMaximumWidth(340)

        # 右侧标签页
        self.tab_widget = QTabWidget()
        self.tab_widget.setStyleSheet("QTabBar::tab { font-size: 12px; font-weight: bold; padding: 8px 14px; }")
        for ch in self.ch_configs:
            tab = ChannelViewTab(ch)
            self.ch_tabs[ch["id"]] = tab
            self.tab_widget.addTab(tab, "")

        self.refresh_channel_labels()

        body_layout.addWidget(left_panel_w, 0)
        body_layout.addWidget(self.tab_widget, 1)
        root_layout.addLayout(body_layout, 1)

        # 把两个连接控件的日志转发到状态栏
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
            lambda: self._set_conn_state("none", "连接参数已变更，请重新检测")
        )
        self.dmm_conn.addr_changed.connect(
            lambda: self._set_conn_state("none", "连接参数已变更，请重新检测")
        )

        self.statusBar().showMessage(
            "就绪：顶部每台仪器可独立选择 LAN / USB / 串口，界面会自动切换对应的地址输入项。"
        )
        self.append_log("程序启动完成", "OK")
        if PYVISA_AVAILABLE:
            res = list_visa_resources()
            usb = [r for r in res if is_usbtmc_resource(r)]
            self.append_log(f"PyVISA 就绪，VISA 库：{self._visalib_name()}", "DEBUG")
            self.append_log(f"USB 仪器：{usb if usb else '（无）'}", "INFO")
        else:
            self.append_log(f"PyVISA 不可用：{PYVISA_ERR}", "ERR")

    @staticmethod
    def _visalib_name() -> str:
        """读取当前 VISA 后端名；无可用后端时不应导致启动失败"""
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
        self._set_conn_state("none", "连接参数已变更，请重新检测")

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
        """扫描 USB 仪器：刷新下拉、自动按型号选中、并实测 *IDN?"""
        if not PYVISA_AVAILABLE:
            QMessageBox.critical(
                self, "PyVISA 不可用",
                f"无法使用 USB 通信，因为 PyVISA 未正确安装：\n{PYVISA_ERR}\n\n"
                "请执行：pip install pyvisa\n"
                "并确认已安装 NI-VISA Runtime（https://www.ni.com/downloads）。\n\n"
                "若仪器被识别为「USB 串口设备」，可直接把 USB 接口类型切换为"
                "「虚拟串口 (COM)」，用 pyserial 直连，完全不需要 VISA。"
            )
            return

        self.append_log("=== 扫描 USB 仪器 ===", "DEBUG")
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
            QMessageBox.warning(self, "未发现 USB 仪器", msg)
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

        self.statusBar().showMessage(f"USB 扫描完成，共发现 {len(usb_list)} 个设备。")

    # ==========================================
    # 联机状态指示
    # ==========================================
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
        更新联机状态按钮。

        state: "none" 未连接 / "ok" 已连接 / "fail" 连接失败
        """
        self._conn_state = state
        text, style = {
            "none": ("⚪ 未连接", self._btn_style_disconnected()),
            "ok": ("🔵 已连接 ▾", self._btn_style_connected()),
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
        # 已经是「已连接」状态 → 本次点击视为「断开」
        if getattr(self, "_conn_state", "none") == "ok":
            self.disconnect_instruments()
            return
        self._do_connect_test()

    def disconnect_instruments(self):
        """断开：重置联机状态（仪器会话由各自的 client 自行关闭）"""
        self._set_conn_state("none", "已断开。点击按钮可重新连接检测")
        self.append_log("已断开仪器连接（联机状态已重置）", "INFO")
        self.statusBar().showMessage("已断开。点击「⚪ 未连接」可重新检测连接。")

    def _do_connect_test(self):
        """一键查询电源与万用表的 *IDN? 验证通信是否畅通（LAN / USB / 串口均可）"""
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
                msgs.append(f"✅ {label} [{mode}] 连接成功：\n    {addr}\n    {idn}")
                self.append_log(f"{label} [{mode}] {addr} → {idn}", "OK")
            except Exception as e:
                msgs.append(f"❌ {label} [{mode}] ({addr}) 连接失败：\n    {str(e)}")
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

        QMessageBox.information(self, "仪器联机检测结果", "\n\n".join(msgs))

    def run_deep_diagnosis(self):
        """
        深度诊断：逐环节探测两台仪器，定位 VI_ERROR_TMO 的确切发生位置。

        与「联机检测」的区别：联机检测只查 *IDN?，
        而 TMO 往往发生在「能连上但读数据慢」的环节，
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
            QMessageBox.critical(self, "诊断失败", f"诊断过程本身出错：\n{e}")
            return

        text = format_diagnosis(report)
        self.append_log(text.replace("\n", " | "), "DEBUG")

        box = QMessageBox(self)
        box.setWindowTitle("仪器深度诊断报告")
        box.setText(text)
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.exec()

    def refresh_channel_labels(self):
        for ch in self.ch_configs:
            cid = ch["id"]
            self.ch_buttons[cid].setText(f"▶ 通道{cid+1}: {ch['name']} ({ch['start_v']:.0f}~{ch['stop_v']:.0f}V)")
            self.ch_tabs[cid].apply_config(ch)
            self.tab_widget.setTabText(cid, f"通道{cid+1}: {ch['name']} ({ch['stop_v']:.0f}V)")

    def open_config_dialog(self):
        if self.worker and self.worker.isRunning():
            QMessageBox.warning(self, "正在测试", "请先停止当前测试再修改通道参数！")
            return
        dlg = ChannelConfigDialog(self.ch_configs, self)
        if dlg.exec() == QDialog.Accepted:
            self.ch_configs = dlg.cfg_list
            self.refresh_channel_labels()
            self.statusBar().showMessage("通道参数已更新并保存至 channels_config.json。")

    def start_channel_test(self, ch_id: int):
        sn = self.sn_input.text().strip()
        if not sn:
            QMessageBox.warning(self, "缺少设备编号", "请先输入或扫描待测设备的【设备编号 (SN)】！")
            self.sn_input.setFocus()
            return
        if self.worker and self.worker.isRunning():
            return

        self.tab_widget.setCurrentIndex(ch_id)
        self.ch_tabs[ch_id].clear_data()
        self.all_ch_results[ch_id] = []

        for btn in self.ch_buttons.values():
            btn.setEnabled(False)
        self.stop_btn.setEnabled(True)

        self.ch_status_labels[ch_id].setText("测试中...")
        self.ch_status_labels[ch_id].setStyleSheet("background-color: #FFF9C4; color: #F57F17; font-weight: bold; padding: 6px; border-radius: 3px;")

        common_params = {
            "sn": sn,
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
            "stab_tol_mv": self.stab_tol_spin.value(),
            "sim_instruments": self.sim_inst_chk.isChecked(),
            "sim_fault": self.sim_fault_chk.isChecked(),
        }

        self.worker = ChannelTestWorker(self.ch_configs[ch_id], common_params)
        self.worker.point_measured.connect(self.on_point_measured)
        self.worker.channel_finished.connect(self.on_channel_finished)
        self.worker.log_msg.connect(self.append_log)
        self.worker.start()

    def stop_test(self):
        if self.worker:
            self.worker.stop()

    def on_point_measured(self, ch_id, idx, set_v, dmm_v, board_v, abs_err_mv, rel_err_pct, settle_ms, is_pass):
        self.ch_tabs[ch_id].append_point(idx, set_v, dmm_v, board_v, abs_err_mv, rel_err_pct, settle_ms, is_pass)

    def on_channel_finished(self, ch_id, results, stopped, err_msg):
        for btn in self.ch_buttons.values():
            btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

        if err_msg:
            self.ch_status_labels[ch_id].setText("通信错误")
            self.ch_status_labels[ch_id].setStyleSheet("background-color: #FFCDD2; color: #B71C1C; font-weight: bold; padding: 6px; border-radius: 3px;")
            QMessageBox.critical(self, "仪器通信错误", f"{err_msg}\n\n已触发安全保护，电源输出已归零关闭。")
            return

        if stopped or not results:
            self.ch_status_labels[ch_id].setText("已中断")
            self.ch_status_labels[ch_id].setStyleSheet("background-color: #E0E0E0; font-weight: bold; padding: 6px; border-radius: 3px;")
            return

        self.all_ch_results[ch_id] = results
        ch_pass = all(r["pass"] for r in results)
        lbl = self.ch_status_labels[ch_id]
        ch = self.ch_configs[ch_id]

        # 计算该通道精度等级，随状态标签一起显示
        acc = ChannelAccuracyEvaluator.evaluate(ch, results)
        max_err = acc["max_abs_err_mv"]
        grade = acc["grade"]
        status_text = f"{grade}" if ch_pass else "FAIL"
        if max_err is not None:
            status_text += f"\n{max_err:.2f}mV"

        if ch_pass:
            lbl.setText(status_text)
            lbl.setStyleSheet("background-color: #C8E6C9; color: #1B5E20; font-weight: bold; padding: 4px; border-radius: 3px; font-size: 11px;")
            self.tab_widget.setTabText(ch_id, f"通道{ch_id+1}: {ch['name']} [{grade}]")
            self.append_log(
                f"通道{ch_id+1}【{ch['name']}】完成：{grade} / PASS  "
                f"最大误差 {max_err:.3f}mV (阈值 ±{ch['tol_mv']}mV)  "
                f"相对误差 {acc['rel_err_pct']:.4f}%FS  INL {acc['lin_err_mv']:.3f}mV  "
                f"增益误差 {acc['gain_err_pct']:+.4f}%",
                "OK",
            )
        else:
            lbl.setText(status_text)
            lbl.setStyleSheet("background-color: #FFCDD2; color: #B71C1C; font-weight: bold; padding: 4px; border-radius: 3px; font-size: 11px;")
            self.tab_widget.setTabText(ch_id, f"通道{ch_id+1}: {ch['name']} [FAIL]")
            self.append_log(
                f"通道{ch_id+1}【{ch['name']}】未通过：最大误差 {max_err:.3f}mV "
                f"超出阈值 ±{ch['tol_mv']}mV，超差点 {acc['fail_points']} 个",
                "ERR",
            )

        if all(len(self.all_ch_results[c["id"]]) > 0 for c in self.ch_configs):
            self.export_full_report(auto_triggered=True)

    def export_full_report(self, auto_triggered=False):
        sn = self.sn_input.text().strip()
        if not sn:
            QMessageBox.warning(self, "缺少设备编号", "请先填写设备编号 (SN) 再生成报告！")
            return

        tested_count = sum(1 for c in self.ch_configs if len(self.all_ch_results[c["id"]]) > 0)
        if tested_count == 0:
            QMessageBox.warning(self, "无测试数据", "当前尚未测试任何通道！")
            return

        if not auto_triggered and tested_count < len(self.ch_configs):
            reply = QMessageBox.question(
                self, "部分通道未测试",
                f"当前仅完成了 {tested_count}/{len(self.ch_configs)} 个通道的测试，确定要提前生成报告吗？",
                QMessageBox.Yes | QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                return

        common_params = {
            "sn": sn,
            "psu_mode": self.psu_conn.mode,
            "psu_addr": self.psu_conn.address,
            "dmm_mode": self.dmm_conn.mode,
            "dmm_addr": self.dmm_conn.address,
            "brd_ip": self.brd_ip_edit.text().strip(),
            "min_delay_ms": self.min_delay_spin.value(),
            "stab_tol_mv": self.stab_tol_spin.value(),
        }
        report_path = MultiChannelReportGenerator.generate(
            common_params, self.ch_configs, self.all_ch_results, self.log_buffer
        )
        self.last_report_path = report_path
        self.append_log(f"汇总报告已生成：{report_path.name}", "OK")

        if auto_triggered:
            # 全部通道测完：静默保存，不弹窗、不抢占焦点打开 Excel
            self.statusBar().showMessage(f"全部通道测试完成，报告已保存：{report_path.name}")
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

    def reset_for_next_device(self):
        if self.worker and self.worker.isRunning():
            return
        self.sn_input.clear()
        self.sn_input.setFocus()
        for ch in self.ch_configs:
            cid = ch["id"]
            self.all_ch_results[cid] = []
            self.ch_tabs[cid].clear_data()
            self.ch_status_labels[cid].setText("未测试")
            self.ch_status_labels[cid].setStyleSheet("background-color: #E0E0E0; font-weight: bold; padding: 6px; border-radius: 3px;")
        self.refresh_channel_labels()
        # 清空日志缓冲，保证下一台设备的报告只含本次日志
        self.log_buffer.clear()
        self.append_log("已切换到下一台设备，所有通道数据与日志已重置", "INFO")

    def open_report_file(self, path: Path) -> bool:
        """用系统默认程序（Excel）打开报告文件，返回是否成功打开"""
        try:
            path = Path(path).resolve()
            if not path.exists():
                self.append_log(f"报告文件不存在：{path}", "ERR")
                return False
            os.startfile(str(path))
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
            os.startfile(str(self.last_report_path.resolve()))
