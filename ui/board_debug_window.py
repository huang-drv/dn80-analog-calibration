"""
板卡通信调试窗口（独立窗口，不依赖电源 / 万用表）。

【用途】
单独调试采集卡（板卡）的通信能力：
  • 只连板卡的 TCP，不连 Keithley 电源、不连万用表
  • 按新协议逐条发送校准命令，实时看到每条的发送状态与应答
  • 可以手动构造二进制帧（十六进制）直接发出去
  • 可以开关 ASCII 推流（run / exit），实时看到报文

【协议要点 —— 上位机不发送任何电压值】
    0x20 CALIB_START  数据域：通道号（1 字节）
    0x21 CALIB_POINT  数据域：通道号 + 点类型（各 1 字节）
    0x22 CALIB_ABORT  数据域：空
    板卡自己知道各通道量程（通道1/2 → 10V，通道3/4/5 → 5V），
    自己采样校验并写 EEPROM。

【与主程序的关系】
完全独立：不共享主窗口的任何状态，自带板卡连接。
板卡只允许单客户端，因此本窗口连上板卡期间，
主窗口若也要连板卡会冲突 —— 调试时建议先关掉主窗口的采集卡连接。

本模块不依赖主窗口，可单独运行。
"""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QGroupBox, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from core.board import BoardClient, parse_board_addr
from core.board_proto import (
    CAL_POINT_FULL, CAL_POINT_ZERO, CAL_RESULT_OK, CAL_STATE_TEXT,
    CHANNEL_FULL_SCALE_V, CMD_CALIB_ABORT, CMD_CALIB_POINT, CMD_CALIB_START,
    CalibSession,
)
from core.constants import (
    DEFAULT_BOARD_ADDR, MODE_LAN, MODE_SERIAL, MODE_USB,
    USB_IFACE_CDC, USB_IFACE_USBTMC,
)
from core.drivers import Keithley2280SDriver
from core.transport import (
    create_instrument_client, list_serial_ports, list_visa_resources,
)

# ---- 发送状态常量（表格「状态」列）----
ST_IDLE = "待发送"
ST_SENDING = "发送中"
ST_OK = "✓ 成功"
ST_FAIL = "✗ 失败"

# 状态配色
STATUS_COLOR = {
    ST_IDLE: "#616161",
    ST_SENDING: "#B8860B",
    ST_OK: "#1B5E20",
    ST_FAIL: "#B71C1C",
}

# 板卡通道 1~5
CHANNELS = (1, 2, 3, 4, 5)

# 命令名 → 说明
CMD_LABEL = {
    CMD_CALIB_START: "CALIB_START(0x20)",
    CMD_CALIB_POINT: "CALIB_POINT(0x21)",
    CMD_CALIB_ABORT: "CALIB_ABORT(0x22)",
}


class BoardCommTestWindow(QWidget):
    """板卡通信调试窗口"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("板卡通信调试（电源可选 · 支持 USB）")
        self.resize(1240, 900)

        # 板卡客户端（独立于主窗口）
        self._client: BoardClient | None = None
        # 板卡返回的状态码（0~3）
        self._calib_state = -1
        # 电源驱动（可选，用于给板卡输入信号）
        self._psu: Keithley2280SDriver | None = None

        self._init_ui()

        self._push_timer = QTimer(self)
        self._push_timer.timeout.connect(self._refresh_stream)
        self._push_timer.start(500)

    # ==========================================
    # UI
    # ==========================================
    def _init_ui(self):
        layout = QVBoxLayout(self)

        # ---- 顶部：连接栏 ----
        conn_group = QGroupBox("1. 板卡连接（TCP）")
        conn_lay = QHBoxLayout(conn_group)

        self.addr_edit = QLineEdit(DEFAULT_BOARD_ADDR)
        self.addr_edit.setFixedWidth(180)
        self.addr_edit.setToolTip("板卡地址，格式 IP:端口（默认端口 6200）")

        self.connect_btn = QPushButton("🔌 连接")
        self.connect_btn.setStyleSheet(
            "background-color: #1565C0; color: white; font-weight: bold; padding: 6px 12px;")
        self.connect_btn.clicked.connect(self.toggle_connection)

        self.state_lbl = QLabel("● 未连接")
        self.state_lbl.setAlignment(Qt.AlignCenter)
        self.state_lbl.setMinimumWidth(110)
        self.state_lbl.setStyleSheet(
            "background-color: #616161; color: white; font-weight: bold; "
            "padding: 5px; border-radius: 3px;")

        self.stream_chk = QCheckBox("推流 (run)")
        self.stream_chk.setToolTip("勾选后发送 run 让板卡开始推 ASCII 数据")
        self.stream_chk.stateChanged.connect(self._on_stream_toggled)

        conn_lay.addWidget(QLabel("地址:"))
        conn_lay.addWidget(self.addr_edit)
        conn_lay.addWidget(self.connect_btn)
        conn_lay.addWidget(self.state_lbl)
        conn_lay.addWidget(self.stream_chk)
        conn_lay.addStretch()
        layout.addWidget(conn_group)

        # ---- 电源连接栏（可选，USB / LAN / 串口）----
        psu_group = QGroupBox("2. 激励源（ Keithley 2280S 电源，可选 —— USB / LAN / 串口）")
        psu_lay = QVBoxLayout(psu_group)

        psu_row = QHBoxLayout()
        self.psu_mode_combo = QComboBox()
        self.psu_mode_combo.addItem("USB", MODE_USB)
        self.psu_mode_combo.addItem("LAN", MODE_LAN)
        self.psu_mode_combo.addItem("串口", MODE_SERIAL)
        self.psu_mode_combo.currentIndexChanged.connect(self._on_psu_mode_changed)

        self.psu_iface_combo = QComboBox()
        self.psu_iface_combo.addItem("USBTMC (VISA)", USB_IFACE_USBTMC)
        self.psu_iface_combo.addItem("虚拟串口 (COM)", USB_IFACE_CDC)

        self.psu_addr_edit = QLineEdit()
        self.psu_addr_edit.setPlaceholderText(
            "USB: 2280 或 USB0::0x05E6::0x2280::...   |   LAN: 192.168.1.102:5025")
        self.psu_addr_edit.setFixedWidth(340)

        self.psu_connect_btn = QPushButton("🔌 连接电源")
        self.psu_connect_btn.clicked.connect(self.toggle_psu)

        self.psu_state_lbl = QLabel("● 未连接")
        self.psu_state_lbl.setAlignment(Qt.AlignCenter)
        self.psu_state_lbl.setMinimumWidth(110)
        self.psu_state_lbl.setStyleSheet(
            "background-color: #616161; color: white; font-weight: bold; "
            "padding: 5px; border-radius: 3px;")

        self.psu_refresh_btn = QPushButton("⟳ 扫描 USB")
        self.psu_refresh_btn.setToolTip("扫描 USBTMC 资源与 COM 口")
        self.psu_refresh_btn.clicked.connect(self.scan_usb)

        psu_row.addWidget(QLabel("方式:"))
        psu_row.addWidget(self.psu_mode_combo)
        psu_row.addWidget(self.psu_iface_combo)
        psu_row.addWidget(QLabel("地址:"))
        psu_row.addWidget(self.psu_addr_edit)
        psu_row.addWidget(self.psu_refresh_btn)
        psu_row.addWidget(self.psu_connect_btn)
        psu_row.addWidget(self.psu_state_lbl)
        psu_row.addStretch()
        psu_lay.addLayout(psu_row)

        # 电压设定行
        volt_row = QHBoxLayout()
        volt_row.addWidget(QLabel("设定电压 (V):"))
        self.psu_volt_spin = QDoubleSpinBox()
        self.psu_volt_spin.setRange(-60.0, 60.0)
        self.psu_volt_spin.setDecimals(4)
        self.psu_volt_spin.setValue(10.0)
        self.psu_volt_spin.setFixedWidth(110)

        volt_row.addWidget(QLabel("限流 (A):"))
        self.psu_curr_spin = QDoubleSpinBox()
        self.psu_curr_spin.setRange(0.001, 10.0)
        self.psu_curr_spin.setDecimals(3)
        self.psu_curr_spin.setValue(0.5)
        self.psu_curr_spin.setFixedWidth(100)

        self.psu_on_btn = QPushButton("⚡ 输出 ON")
        self.psu_on_btn.setStyleSheet(
            "background-color: #EF6C00; color: white; font-weight: bold; padding: 6px 12px;")
        self.psu_on_btn.clicked.connect(lambda: self.psu_set_output(True))

        self.psu_off_btn = QPushButton("■ 输出 OFF")
        self.psu_off_btn.setStyleSheet(
            "background-color: #455A64; color: white; font-weight: bold; padding: 6px 12px;")
        self.psu_off_btn.clicked.connect(lambda: self.psu_set_output(False))

        self.psu_zero_btn = QPushButton("↺ 归零")
        self.psu_zero_btn.clicked.connect(self.psu_zero)

        # 未连接电源时禁用
        for b in (self.psu_on_btn, self.psu_off_btn, self.psu_zero_btn):
            b.setEnabled(False)

        volt_row.addWidget(self.psu_volt_spin)
        volt_row.addWidget(self.psu_curr_spin)
        volt_row.addWidget(self.psu_on_btn)
        volt_row.addWidget(self.psu_off_btn)
        volt_row.addWidget(self.psu_zero_btn)
        volt_row.addStretch()
        psu_lay.addLayout(volt_row)

        layout.addWidget(psu_group)

        # ---- 主体 ----
        body = QHBoxLayout()
        left = QVBoxLayout()

        # ---- 校准命令区 ----
        cal_group = QGroupBox("2. 校准命令（新协议：上位机不发电压值）")
        cal_lay = QVBoxLayout(cal_group)

        info = QLabel(
            "① 发 0x20 带通道号 → 通道在这一刻定死\n"
            "② 现场接 0V，信号稳定后发 0x21（点类型 0）采零点\n"
            "③ 现场接满量程电压（通道1/2→10V，通道3/4/5→5V），"
            "稳定后发 0x21（点类型 1）采满量程\n"
            "④ 换通道就重新发 0x20（零点要重采）")
        info.setWordWrap(True)
        info.setStyleSheet(
            "font-size: 10px; color: #616161; background-color: #FAFAFA; "
            "padding: 6px; border-radius: 3px;")
        cal_lay.addWidget(info)

        # 通道选择 + 命令按钮
        cmd_lay = QHBoxLayout()
        cmd_lay.addWidget(QLabel("校准通道:"))
        self.ch_combo = QComboBox()
        for ch in CHANNELS:
            fs = CHANNEL_FULL_SCALE_V.get(ch)
            self.ch_combo.addItem(
                f"通道{ch}" + (f" ({fs:g}V 量程)" if fs else ""), ch)
        self.ch_combo.setFixedWidth(130)
        self.ch_combo.currentIndexChanged.connect(self._on_ch_changed)

        self.cal_start_btn = QPushButton("① CALIB_START")
        self.cal_start_btn.setToolTip("0x20：数据域 = 通道号（1 字节）")
        self.cal_start_btn.clicked.connect(self.calib_start)

        self.cal_zero_btn = QPushButton("② CALIB_POINT 零点")
        self.cal_zero_btn.setToolTip("0x21：数据域 = 通道号 + 点类型0（各 1 字节）")
        self.cal_zero_btn.clicked.connect(lambda: self.calib_point(CAL_POINT_ZERO))

        self.cal_full_btn = QPushButton("③ CALIB_POINT 满量程")
        self.cal_full_btn.setToolTip("0x21：数据域 = 通道号 + 点类型1（各 1 字节）")
        self.cal_full_btn.clicked.connect(lambda: self.calib_point(CAL_POINT_FULL))

        self.cal_abort_btn = QPushButton("■ CALIB_ABORT")
        self.cal_abort_btn.setToolTip("0x22：数据域为空，回到空闲")
        self.cal_abort_btn.clicked.connect(self.calib_abort)

        for b in (self.cal_start_btn, self.cal_zero_btn,
                  self.cal_full_btn, self.cal_abort_btn):
            b.setStyleSheet(
                "background-color: #6A1B9A; color: white; font-weight: bold; padding: 6px 10px;")
            cmd_lay.addWidget(b)
        cmd_lay.addStretch()
        cal_lay.addLayout(cmd_lay)

        # ---- 当前校准通道（大字显示，一眼看清在哪个通道）----
        # ⚠️ 应答数据域里【没有】通道号，设备只认通道号不认「第几次」，
        #    所以「当前在校准哪个通道」必须由上位机自己记住并显式展示。
        cur_group = QGroupBox("★ 当前校准通道（板卡已锁定）")
        cur_lay = QVBoxLayout(cur_group)
        cur_lay.setSpacing(4)

        self.cur_ch_lbl = QLabel("—— 空闲，未开始校准 ——")
        self.cur_ch_lbl.setAlignment(Qt.AlignCenter)
        self.cur_ch_lbl.setMinimumHeight(42)
        self.cur_ch_lbl.setStyleSheet(
            "background-color: #616161; color: white; font-size: 20px; "
            "font-weight: bold; border-radius: 4px;")

        self.cur_stage_lbl = QLabel("阶段：—")
        self.cur_stage_lbl.setAlignment(Qt.AlignCenter)
        self.cur_stage_lbl.setStyleSheet(
            "font-size: 12px; font-weight: bold; color: #616161; padding: 2px;")

        self.cur_hint_lbl = QLabel("")
        self.cur_hint_lbl.setWordWrap(True)
        self.cur_hint_lbl.setAlignment(Qt.AlignCenter)
        self.cur_hint_lbl.setStyleSheet(
            "font-size: 11px; color: #B71C1C; padding: 2px;")

        cur_lay.addWidget(self.cur_ch_lbl)
        cur_lay.addWidget(self.cur_stage_lbl)
        cur_lay.addWidget(self.cur_hint_lbl)
        cal_lay.addWidget(cur_group)

        self.cal_state_lbl = QLabel("板卡状态：空闲")
        self.cal_state_lbl.setStyleSheet(
            "font-size: 12px; font-weight: bold; color: #616161; padding: 4px;")
        cal_lay.addWidget(self.cal_state_lbl)

        # ---- 命令发送记录表 ----
        rec_group = QGroupBox("3. 命令发送记录")
        rec_lay = QVBoxLayout(rec_group)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["#", "命令", "实际发送 (十六进制)", "实际应答 (十六进制)", "状态"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(20)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setColumnWidth(0, 40)
        rec_lay.addWidget(self.table, 1)

        tbl_btn_lay = QHBoxLayout()
        self.clear_tbl_btn = QPushButton("🗑 清空记录")
        self.clear_tbl_btn.clicked.connect(self.clear_table)
        tbl_btn_lay.addWidget(self.clear_tbl_btn)
        tbl_btn_lay.addStretch()
        rec_lay.addLayout(tbl_btn_lay)

        left.addWidget(cal_group, 0)
        left.addWidget(rec_group, 3)

        # ---- 原始帧 ----
        raw_group = QGroupBox("4. 原始帧发送（十六进制）")
        raw_lay = QVBoxLayout(raw_group)
        raw_hint = QLabel(
            "手工构造帧直接发给板卡。示例：\n"
            "  CALIB_START 通道1 = 55 AA 01 00 01 01 20 01\n"
            "  CALIB_POINT 通道1 零点 = 55 AA 01 00 02 02 21 01 00")
        raw_hint.setStyleSheet("font-size: 10px; color: #616161;")
        raw_lay.addWidget(raw_hint)

        raw_row = QHBoxLayout()
        self.raw_edit = QLineEdit()
        self.raw_edit.setPlaceholderText("如：55 AA 01 00 01 01 20 01")
        self.raw_edit.returnPressed.connect(self.send_raw)
        self.raw_send_btn = QPushButton("发送原始帧")
        self.raw_send_btn.clicked.connect(self.send_raw)
        raw_row.addWidget(self.raw_edit, 1)
        raw_row.addWidget(self.raw_send_btn)
        raw_lay.addLayout(raw_row)

        left.addWidget(raw_group, 0)
        body.addLayout(left, 3)

        # ---- 右侧：报文 + 日志 ----
        right = QVBoxLayout()

        stream_group = QGroupBox("5. 板卡推流报文（ASCII data:）")
        stream_lay = QVBoxLayout(stream_group)
        self.stream_text = QPlainTextEdit()
        self.stream_text.setReadOnly(True)
        self.stream_text.setFont(QFont("Consolas", 9))
        self.stream_text.setMaximumBlockCount(500)
        self.stream_text.setStyleSheet(
            "QPlainTextEdit { background-color: #1E1E1E; color: #D4D4D4; }")
        stream_lay.addWidget(self.stream_text)
        right.addWidget(stream_group, 2)

        log_group = QGroupBox("6. 通信日志")
        log_lay = QVBoxLayout(log_group)
        self.log_text = QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 9))
        self.log_text.setMaximumBlockCount(1000)
        self.log_text.setStyleSheet(
            "QPlainTextEdit { background-color: #1E1E1E; color: #D4D4D4; }")
        log_lay.addWidget(self.log_text)
        right.addWidget(log_group, 3)

        body.addLayout(right, 2)
        layout.addLayout(body, 1)

        self._set_connected_ui(False)

    # ==========================================
    # 日志
    # ==========================================
    def append_log(self, msg: str, level: str = "INFO"):
        ts = datetime.now().strftime("%H:%M:%S")
        prefix = {"OK": "[OK]", "WARN": "[WARN]", "ERR": "[ERR]", "DBG": "[DBG]"}.get(level, "")
        color = {"OK": "#69F0AE", "WARN": "#FFD740",
                 "ERR": "#FF5252", "DBG": "#9E9E9E"}.get(level, "#D4D4D4")

        self.log_text.moveCursor(QTextCursor.End)
        cur = self.log_text.textCursor()
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        cur.insertText(f"[{ts}] {prefix} {msg}\n", fmt)
        self.log_text.setTextCursor(cur)
        self.log_text.verticalScrollBar().setValue(
            self.log_text.verticalScrollBar().maximum())

    # ==========================================
    # 连接管理
    # ==========================================
    def _set_connected_ui(self, connected: bool):
        self.connect_btn.setText("⏻ 断开" if connected else "🔌 连接")
        self.state_lbl.setText("● 已连接" if connected else "● 未连接")
        self.state_lbl.setStyleSheet(
            ("background-color: #2E7D32; color: white; font-weight: bold; "
             "padding: 5px; border-radius: 3px;") if connected else
            ("background-color: #616161; color: white; font-weight: bold; "
             "padding: 5px; border-radius: 3px;"))
        for b in (self.cal_start_btn, self.cal_zero_btn,
                  self.cal_full_btn, self.cal_abort_btn, self.raw_send_btn):
            b.setEnabled(connected)

    def toggle_connection(self):
        if self._client is not None:
            self.disconnect_board()
        else:
            self.connect_board()

    def connect_board(self):
        addr = self.addr_edit.text().strip()
        if not addr:
            QMessageBox.warning(self, "地址为空", "请先填写板卡地址。")
            return
        try:
            host, port = parse_board_addr(addr)
        except Exception as e:
            QMessageBox.warning(self, "地址无效", str(e))
            return

        try:
            client = BoardClient(host, port)
            client.connect()
        except Exception as e:
            self.append_log(f"连接失败：{e}", "ERR")
            QMessageBox.critical(self, "连接失败", str(e))
            return

        self._client = client
        self._set_connected_ui(True)
        self.append_log(f"已连接板卡 {host}:{port}", "OK")
        self.append_log(
            "提示：新协议下上位机不发电压值 —— 只发「通道号 + 点类型」，"
            "现场电压由操作员手动设置。", "DBG")

    def disconnect_board(self):
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None
        self.stream_chk.setChecked(False)
        self._set_connected_ui(False)
        self._refresh_current_ch()
        self.append_log("已断开板卡连接", "INFO")

    # ==========================================
    # 电源（Keithley 2280S）连接与操作
    # ==========================================
    def _on_psu_mode_changed(self, _idx):
        """按通信方式切换界面元素"""
        mode = self.psu_mode_combo.currentData()
        # 只有 USB 模式才有「接口类型」（USBTMC / 虚拟串口）
        self.psu_iface_combo.setVisible(mode == MODE_USB)
        if mode == MODE_USB:
            self.psu_addr_edit.setPlaceholderText(
                "USB: 填 2280 自动匹配，或 USB0::0x05E6::0x2280::...   |   "
                "虚拟串口: COM7")
        elif mode == MODE_LAN:
            self.psu_addr_edit.setPlaceholderText("LAN: 192.168.1.102:5025")
        else:
            self.psu_addr_edit.setPlaceholderText("串口: COM5 或 ASRL5::INSTR")

    def scan_usb(self):
        """扫描 USBTMC 资源与 COM 口，填进地址框"""
        try:
            visa = list_visa_resources()
            ports = list_serial_ports()
        except Exception as e:
            self.append_log(f"扫描失败：{e}", "ERR")
            return

        if visa:
            self.psu_addr_edit.setText(visa[0])
            self.append_log(f"发现 {len(visa)} 个 VISA 资源，已填入：{visa[0]}", "OK")
            self.append_log(f"  全部资源：{visa}", "DBG")
        elif ports:
            self.psu_addr_edit.setText(ports[0])
            self.append_log(f"发现 {len(ports)} 个串口，已填入：{ports[0]}", "OK")
            self.append_log(f"  全部端口：{ports}", "DBG")
        else:
            self.append_log("未发现 USB 资源或串口", "WARN")

        # 用弹窗列出，方便直接选
        items = [f"USBTMC: {r}" for r in visa] + [f"串口: {p}" for p in ports]
        if items:
            QMessageBox.information(self, "扫描到的 USB 设备",
                                    "\n".join(items) +
                                    "\n\n（已把第一项填入地址框，可直接改）")

    def toggle_psu(self):
        if self._psu is not None:
            self.disconnect_psu()
        else:
            self.connect_psu()

    def connect_psu(self):
        mode = self.psu_mode_combo.currentData()
        addr = self.psu_addr_edit.text().strip()
        iface = self.psu_iface_combo.currentData()

        if not addr:
            QMessageBox.warning(self, "地址为空", "请先填写电源地址或点「⟳ 扫描 USB」。")
            return

        try:
            transport = create_instrument_client(mode, addr, timeout=5.0,
                                                 usb_iface=iface)
            psu = Keithley2280SDriver(transport)
            psu.connect()
        except Exception as e:
            self.append_log(f"电源连接失败：{e}", "ERR")
            QMessageBox.critical(self, "电源连接失败", str(e))
            return

        self._psu = psu
        self.psu_connect_btn.setText("⏻ 断开")
        self.psu_state_lbl.setText("● 已连接")
        self.psu_state_lbl.setStyleSheet(
            "background-color: #2E7D32; color: white; font-weight: bold; "
            "padding: 5px; border-radius: 3px;")
        for b in (self.psu_on_btn, self.psu_off_btn, self.psu_zero_btn):
            b.setEnabled(True)

        self.append_log(f"已连接电源：{psu.describe()}", "OK")

        # 连上后先读一下 IDN 确认
        try:
            idn = psu.query("*IDN?").strip()
            self.append_log(f"  *IDN? → {idn}", "OK")
        except Exception as e:
            self.append_log(f"  读 *IDN? 失败：{e}", "WARN")

    def disconnect_psu(self):
        if self._psu is not None:
            try:
                self._psu.safe_shutdown()
            except Exception:
                pass
            try:
                self._psu.close()
            except Exception:
                pass
            self._psu = None
        self.psu_connect_btn.setText("🔌 连接电源")
        self.psu_state_lbl.setText("● 未连接")
        self.psu_state_lbl.setStyleSheet(
            "background-color: #616161; color: white; font-weight: bold; "
            "padding: 5px; border-radius: 3px;")
        for b in (self.psu_on_btn, self.psu_off_btn, self.psu_zero_btn):
            b.setEnabled(False)
        self.append_log("已断开电源连接", "INFO")

    def psu_set_output(self, on: bool):
        """设置输出电压并开关输出"""
        if self._psu is None:
            QMessageBox.warning(self, "电源未连接", "请先连接电源。")
            return
        v = float(self.psu_volt_spin.value())
        curr = float(self.psu_curr_spin.value())
        try:
            if on:
                # 先设值再开通：输出开启的瞬间电压就已经是目标值，
                # 不会出现「先开 0V 再冲到目标电压」的跳变。
                self._psu.output_on_at(v, curr)
            else:
                # 关输出：先归零再关，避免输出瞬间断在被测件上
                self._psu.write(":SOUR:VOLT 0.0")
                self._psu.write(":OUTP OFF")
        except Exception as e:
            self.append_log(f"电源操作失败：{e}", "ERR")
            QMessageBox.critical(self, "电源操作失败", str(e))
            return
        self.append_log(
            f"电源：输出 {'ON' if on else 'OFF'}，设定 {v:g}V / 限流 {curr:g}A", "OK")

    def psu_zero(self):
        """电压归零（输出保持开启）"""
        if self._psu is None:
            QMessageBox.warning(self, "电源未连接", "请先连接电源。")
            return
        try:
            self._psu.zero_voltage()
        except Exception as e:
            self.append_log(f"归零失败：{e}", "ERR")
            return
        self.psu_volt_spin.setValue(0.0)
        self.append_log("电源电压已归零（输出保持开启）", "OK")

    def _on_stream_toggled(self, _state):
        """推流复选框 → 发 run / exit"""
        if self._client is None:
            return
        if self.stream_chk.isChecked():
            ok = self._client.start_stream()
            self.append_log(
                "已发送 run，板卡开始推流" if ok else "发送 run 失败", "OK" if ok else "ERR")
        else:
            ok = self._client.stop_stream()
            self.append_log(
                "已发送 exit，板卡停止推流" if ok else "发送 exit 失败", "OK" if ok else "ERR")

    def _on_ch_changed(self, _idx):
        """切换通道选择：提示与板卡锁定通道的差异"""
        ch = int(self.ch_combo.currentData())
        fs = CHANNEL_FULL_SCALE_V.get(ch)
        fs_txt = f"{fs:g}V" if fs else "?"
        locked = self._locked_channel()

        if locked and locked != ch:
            self.append_log(
                f"[WARN] 下拉框切到通道{ch}（{fs_txt}），但板卡仍锁定【通道{locked}】。"
                f"要校通道{ch} 必须先发 CALIB_START(通道{ch})，否则设备按通道{locked}处理 → 状态错乱。",
                "WARN")
        else:
            self.append_log(
                f"已选择通道{ch}（量程 {fs_txt}）"
                + (f" —— 与板卡锁定通道一致" if locked else
                   "：如需校准该通道，请先发 CALIB_START(通道{ch})"), "DBG")
        self._refresh_current_ch()

    # ==========================================
    # 表格
    # ==========================================
    def _append_row(self, cmd: int) -> int:
        """在表格里加一行，返回行号（发送帧在发送后回填）"""
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(str(r + 1)))
        self.table.setItem(r, 1, QTableWidgetItem(CMD_LABEL.get(cmd, f"0x{cmd:02X}")))
        self.table.setItem(r, 2, QTableWidgetItem(""))
        self.table.setItem(r, 3, QTableWidgetItem(""))
        item = QTableWidgetItem(ST_SENDING)
        item.setForeground(QColor(STATUS_COLOR[ST_SENDING]))
        item.setFont(QFont("微软雅黑", 9, QFont.Bold))
        self.table.setItem(r, 4, item)
        self.table.scrollToBottom()
        return r

    def _set_row_tx(self, row: int, frame: bytes):
        """把【实际发送的线上字节】写进表格（十六进制）"""
        if row < 0 or row >= self.table.rowCount() or not frame:
            return
        item = self.table.item(row, 2)
        if item is None:
            item = QTableWidgetItem()
            self.table.setItem(row, 2, item)
        item.setText(frame.hex(" ").upper())
        item.setFont(QFont("Consolas", 9))
        item.setForeground(QColor("#0D47A1"))

    def _set_row_result(self, row: int, status: str, text: str):
        """回填状态列，并把实际收到的应答帧（十六进制）写进「应答」列"""
        if row < 0 or row >= self.table.rowCount():
            return
        item = self.table.item(row, 4)
        if item is None:
            item = QTableWidgetItem()
            self.table.setItem(row, 4, item)
        item.setText(f"{status}  {text}".strip())
        item.setForeground(QColor(STATUS_COLOR.get(status, "#D4D4D4")))
        item.setFont(QFont("微软雅黑", 9, QFont.Bold))

        # 应答的原始字节
        rx = self._client.last_rx if self._client else b""
        rx_item = self.table.item(row, 3)
        if rx_item is None:
            rx_item = QTableWidgetItem()
            self.table.setItem(row, 3, rx_item)
        if rx:
            rx_item.setText(rx.hex(" ").upper())
            rx_item.setFont(QFont("Consolas", 9))

    def clear_table(self):
        self.table.setRowCount(0)

    # ==========================================
    # 校准协议
    # ==========================================
    def calib_start(self):
        if self._client is None:
            QMessageBox.warning(self, "未连接", "请先连接板卡。")
            return
        ch = int(self.ch_combo.currentData())
        row = self._append_row(CMD_CALIB_START)
        try:
            ack = self._client.calib_start(ch)
        except Exception as e:
            self._set_row_result(row, ST_FAIL, str(e)[:40])
            self.append_log(f"CALIB_START 失败：{e}", "ERR")
            QMessageBox.critical(self, "CALIB_START 失败", str(e))
            return

        # 回填实际线上字节
        self._set_row_tx(row, self._client.last_tx)
        self._show_calib_state(ack.state)
        self._refresh_current_ch()
        if ack.ok:
            self._set_row_result(row, ST_OK, ack.state_text)
            self.append_log(
                f"CALIB_START 通道{ch} → OK（{ack.state_text}）"
                f" —— 现在板卡锁定在【通道{ch}】", "OK")
            fs = CHANNEL_FULL_SCALE_V.get(ch)
            self.append_log(
                f"  下一步：把信号源接到 0V，稳定后发「② CALIB_POINT 零点」"
                f"（通道号必须还是 {ch}）"
                + (f"，满量程 {fs:g}V" if fs else ""), "INFO")
        else:
            self._set_row_result(row, ST_FAIL, ack.result_text)
            self.append_log(f"CALIB_START 被拒绝：{ack.describe()}", "ERR")

    def calib_point(self, point_type: int):
        if self._client is None:
            QMessageBox.warning(self, "未连接", "请先连接板卡。")
            return
        ch = int(self.ch_combo.currentData())
        name = "零点" if point_type == CAL_POINT_ZERO else "满量程"

        # ⚠️ 通道必须与 CALIB_START 锁定的一致，否则设备按通道号处理
        #    但状态机停在另一个通道上 → 状态错乱。这里先拦一道。
        locked = self._locked_channel()
        if locked and ch != locked:
            self.append_log(
                f"[WARN] 下拉框选的是通道{ch}，但板卡当前锁定的是【通道{locked}】。"
                f"设备只认通道号 —— 请先发 CALIB_START(通道{ch}) 再采点。", "WARN")

        row = self._append_row(CMD_CALIB_POINT)
        try:
            ack = self._client.calib_point(ch, point_type)
        except Exception as e:
            self._set_row_result(row, ST_FAIL, str(e)[:40])
            self.append_log(f"CALIB_POINT({name}) 失败：{e}", "ERR")
            QMessageBox.critical(self, "CALIB_POINT 失败", str(e))
            return

        # 回填实际线上字节
        self._set_row_tx(row, self._client.last_tx)
        self._show_calib_state(ack.state)
        self._refresh_current_ch()
        if ack.ok and not ack.channel_mismatch:
            self._set_row_result(row, ST_OK, ack.describe())
            self.append_log(f"CALIB_POINT({name}) 通道{ch} → OK（{ack.describe()}）", "OK")
        elif ack.channel_mismatch:
            self._set_row_result(row, ST_FAIL, "通道与 CALIB_START 不一致")
            self.append_log(
                f"CALIB_POINT({name}) 通道{ch} → 通道错乱！"
                f"板卡锁定的是通道{locked}，请重新发 CALIB_START(通道{ch})。", "ERR")
        else:
            self._set_row_result(row, ST_FAIL, ack.result_text)
            self.append_log(f"CALIB_POINT({name}) 失败：{ack.describe()}", "ERR")

    def calib_abort(self):
        if self._client is None:
            return
        row = self._append_row(CMD_CALIB_ABORT)
        try:
            ack = self._client.calib_abort()
        except Exception as e:
            self._set_row_result(row, ST_FAIL, str(e)[:40])
            self.append_log(f"CALIB_ABORT 失败：{e}", "ERR")
            return
        # 回填实际线上字节
        self._set_row_tx(row, self._client.last_tx)
        self._show_calib_state(ack.state)
        self._refresh_current_ch()
        self._set_row_result(row, ST_OK, ack.state_text)
        self.append_log(f"CALIB_ABORT → {ack.describe()}（已写入的参数不回滚）", "INFO")

    def _show_calib_state(self, state: int):
        self._calib_state = state
        text = CAL_STATE_TEXT.get(state, f"未知状态 {state}")
        colors = {0: "#616161", 1: "#B8860B", 2: "#B8860B", 3: "#2E7D32"}
        self.cal_state_lbl.setText(f"板卡状态：{text}")
        self.cal_state_lbl.setStyleSheet(
            f"font-size: 12px; font-weight: bold; color: {colors.get(state, '#616161')}; "
            "padding: 4px;")

    # ==========================================
    # 当前校准通道指示
    # ==========================================
    def _locked_channel(self) -> int:
        """板卡当前锁定的校准通道（0 = 空闲）"""
        if self._client is None:
            return 0
        sess = getattr(self._client, "calib", None)
        return sess.channel if sess else 0

    def _refresh_current_ch(self):
        """
        刷新「★ 当前校准通道」指示。

        这是调试时最关键的信息：板卡的应答里【没有】通道号，
        设备只认通道号不认「第几次」，所以必须由上位机自己记住并显式展示。
        """
        sess = getattr(self._client, "calib", None) if self._client else None
        ch = sess.channel if sess else 0
        stage = sess.stage if sess else CalibSession.STAGE_IDLE

        if not ch:
            self.cur_ch_lbl.setText("—— 空闲，未开始校准 ——")
            self.cur_ch_lbl.setStyleSheet(
                "background-color: #616161; color: white; font-size: 20px; "
                "font-weight: bold; border-radius: 4px;")
            self.cur_stage_lbl.setText("阶段：—")
            self.cur_stage_lbl.setStyleSheet(
                "font-size: 12px; font-weight: bold; color: #616161; padding: 2px;")
            self.cur_hint_lbl.setText("")
            return

        # 通道名（对应板卡的物理含义）
        names = {1: "传感器 P1", 2: "传感器 P2", 3: "压力给定",
                 4: "速率给定", 5: "阀门开度"}
        fs = CHANNEL_FULL_SCALE_V.get(ch)
        fs_txt = f"，满量程 {fs:g}V" if fs else ""

        self.cur_ch_lbl.setText(f"通道 {ch} · {names.get(ch, '')}{fs_txt}")
        color = {CalibSession.STAGE_WAIT_ZERO: "#B8860B",
                 CalibSession.STAGE_WAIT_FULL: "#EF6C00",
                 CalibSession.STAGE_DONE: "#2E7D32"}.get(stage, "#6A1B9A")
        self.cur_ch_lbl.setStyleSheet(
            f"background-color: {color}; color: white; font-size: 20px; "
            "font-weight: bold; border-radius: 4px;")

        self.cur_stage_lbl.setText(f"阶段：{sess.stage_text}")
        self.cur_stage_lbl.setStyleSheet(
            f"font-size: 12px; font-weight: bold; color: {color}; padding: 2px;")

        # 提示下一步该做什么
        if stage == CalibSession.STAGE_WAIT_ZERO:
            self.cur_hint_lbl.setText("请把信号源接到 0V，稳定后点「② CALIB_POINT 零点」")
            self.cur_hint_lbl.setStyleSheet(
                "font-size: 11px; color: #B8860B; padding: 2px;")
        elif stage == CalibSession.STAGE_WAIT_FULL:
            full = f"{fs:g}V" if fs else "满量程电压"
            self.cur_hint_lbl.setText(
                f"零点已采。请把信号源接到 {full}，稳定后点「③ CALIB_POINT 满量程」")
            self.cur_hint_lbl.setStyleSheet(
                "font-size: 11px; color: #EF6C00; padding: 2px;")
        elif stage == CalibSession.STAGE_DONE:
            self.cur_hint_lbl.setText(
                f"通道{ch} 校准完成。要校别的通道请重新点「① CALIB_START」（零点要重采）")
            self.cur_hint_lbl.setStyleSheet(
                "font-size: 11px; color: #1B5E20; padding: 2px;")
        else:
            self.cur_hint_lbl.setText("")

    # ==========================================
    # 原始帧发送
    # ==========================================
    def send_raw(self):
        """手工构造二进制帧并发送（十六进制，空格分隔）"""
        if self._client is None:
            QMessageBox.warning(self, "未连接", "请先连接板卡。")
            return
        raw = self.raw_edit.text().strip()
        if not raw:
            return
        try:
            data = bytes.fromhex(raw.replace(" ", "").replace(",", ""))
        except ValueError as e:
            QMessageBox.warning(self, "十六进制格式错误", str(e))
            return
        try:
            self._client._sock.sendall(data)
            self.append_log(f"已发送原始帧 {len(data)} 字节：{data.hex(' ')}", "DBG")
        except Exception as e:
            self.append_log(f"发送原始帧失败：{e}", "ERR")

    # ==========================================
    # 推流刷新
    # ==========================================
    def _refresh_stream(self):
        """定时把板卡最新一帧写进报文区"""
        if self._client is None:
            return
        try:
            frame = self._client.latest()
        except Exception:
            frame = None
        if not frame:
            return
        # ⚠️ 显示【原始报文】：板卡推上来的原样内容，不做任何美化。
        #    不用 f"{v:8.5f}" 重新拼 —— 那会改掉分隔符和补零格式，
        #    显示出来的就不是板卡真正发的数据了。
        raw = self._client.latest_raw()
        if raw:
            text = raw.decode("utf-8", errors="replace")
        else:
            # 兜底：没有原始字节时（理论上不会发生）才用数值拼
            text = "  ".join(f"{v:8.5f}" for v in frame)
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {text}"
        self.stream_text.moveCursor(QTextCursor.End)
        cur = self.stream_text.textCursor()
        fmt = QTextCharFormat()
        fmt.setForeground(QColor("#69F0AE"))
        cur.insertText(line + "\n", fmt)
        self.stream_text.setTextCursor(cur)
        self.stream_text.verticalScrollBar().setValue(
            self.stream_text.verticalScrollBar().maximum())

    # ==========================================
    def closeEvent(self, event):
        try:
            if self._client is not None:
                self._client.close()
        except Exception:
            pass
        # 电源要先归零再断开，避免输出残留在仪器上
        try:
            if self._psu is not None:
                self._psu.safe_shutdown()
                self._psu.close()
        except Exception:
            pass
        super().closeEvent(event)
