"""仪器连接配置控件：按 LAN / USB / 串口动态切换地址输入项。"""
from __future__ import annotations

from core.qt_compat import QtCore, QtWidgets
Signal = QtCore.Signal
QComboBox = QtWidgets.QComboBox
QHBoxLayout = QtWidgets.QHBoxLayout
QLabel = QtWidgets.QLabel
QLineEdit = QtWidgets.QLineEdit
QPushButton = QtWidgets.QPushButton
QSizePolicy = QtWidgets.QSizePolicy
QSpinBox = QtWidgets.QSpinBox
QStackedWidget = QtWidgets.QStackedWidget
QWidget = QtWidgets.QWidget

from core.constants import (
    DEFAULT_INSTRUMENT_MODE, DEFAULT_SERIAL_BAUDRATE, MODE_LAN, MODE_LABEL,
    MODE_SERIAL, MODE_USB,
    SERIAL_BAUDRATES, USB_IFACE_CDC, USB_IFACE_LABEL, USB_IFACE_TOOLTIP,
    USB_IFACE_USBTMC,
)
from core.transport import (
    describe_serial_port, is_usbtmc_resource, list_serial_ports,
    list_visa_resources, usb_model_of,
)


class InstrumentConnectionWidget(QWidget):
    """
    单台仪器的连接配置控件。

    界面按通信方式动态切换，切换到 USB 时不再显示网口 IP，
    切换到 LAN 时不再显示 USB 资源名，切换到串口时只显示 COM 口。

    USB 模式下还提供【接口类型】选择，因为仪器 USB 口有两种接法：
        • USBTMC     —— VISA 资源 (IVI 设备)，需要 VISA 后端
        • 虚拟串口   —— COM 口，用 pyserial 直连，不需要 VISA

    对外接口：
        .mode       -> 当前通信方式 ("LAN" / "USB" / "SERIAL")
        .address    -> 当前对应的地址字符串
        .usb_iface  -> 当前 USB 接口类型 ("USBTMC" / "CDC")
        .baudrate   -> 当前串口波特率
        .set_mode(mode) / .set_address(addr)
    """

    mode_changed = Signal(str)
    log_msg = Signal(str)
    usb_refreshed = Signal(list)
    addr_changed = Signal()

    def __init__(self, default_mode: str = DEFAULT_INSTRUMENT_MODE, default_addr: str = "",
                 default_usb_iface: str = USB_IFACE_USBTMC,
                 default_baudrate: int = DEFAULT_SERIAL_BAUDRATE, parent=None,
                 defer_scan: bool = False):
        super().__init__(parent)
        self._mode = default_mode
        self._usb_resources: list[str] = []
        self._usb_iface = default_usb_iface
        self._baudrate = default_baudrate

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        # --- 通信方式下拉 ---
        self.mode_combo = QComboBox()
        for m in (MODE_USB, MODE_LAN, MODE_SERIAL):
            self.mode_combo.addItem(MODE_LABEL[m], m)
        self.mode_combo.setFixedWidth(88)
        self.mode_combo.setToolTip(
            "通信方式：\n"
            "🔌 USB    —— 后面板 USB Type-B，USBTMC 协议（默认）\n"
            "🌐 LAN    —— 网口 + Raw SCPI over TCP（默认 5025 端口）\n"
            "🔗 串口  —— RS-232 (COM 口)"
        )
        lay.addWidget(self.mode_combo)

        # --- 分方式输入区（堆叠，切换时只显示当前方式的输入项）---
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

        # 0) LAN: IP:端口
        self.lan_page = QWidget()
        lan_lay = QHBoxLayout(self.lan_page)
        lan_lay.setContentsMargins(0, 0, 0, 0)
        self.lan_ip_edit = QLineEdit(default_addr if default_mode == MODE_LAN else "")
        self.lan_ip_edit.setPlaceholderText("IP:端口，例如 192.168.1.102:5025")
        self.lan_ip_edit.setMinimumWidth(120)
        self.lan_ip_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.lan_port_spin = QSpinBox()
        self.lan_port_spin.setRange(1, 65535)
        self.lan_port_spin.setValue(5025)
        self.lan_port_spin.setPrefix("端口 ")
        self.lan_port_spin.setFixedWidth(110)
        lan_lay.addWidget(self.lan_ip_edit)
        lan_lay.addWidget(self.lan_port_spin)
        self.stack.addWidget(self.lan_page)

        # 1) USB: 接口类型 + 资源下拉 + 扫描按钮
        self.usb_page = QWidget()
        usb_lay = QHBoxLayout(self.usb_page)
        usb_lay.setContentsMargins(0, 0, 0, 0)

        self.usb_iface_combo = QComboBox()
        self.usb_iface_combo.addItem(USB_IFACE_LABEL[USB_IFACE_USBTMC], USB_IFACE_USBTMC)
        self.usb_iface_combo.addItem(USB_IFACE_LABEL[USB_IFACE_CDC], USB_IFACE_CDC)
        self.usb_iface_combo.setFixedWidth(128)
        self.usb_iface_combo.setToolTip(USB_IFACE_TOOLTIP)
        usb_lay.addWidget(self.usb_iface_combo)

        self.usb_combo = QComboBox()
        self.usb_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.usb_combo.setToolTip("VISA USBTMC 资源，点击右侧「刷新」重新枚举")
        self.usb_scan_btn = QPushButton("⟳ 刷新")
        self.usb_scan_btn.setFixedWidth(70)
        usb_lay.addWidget(self.usb_combo)
        usb_lay.addWidget(self.usb_scan_btn)
        self.stack.addWidget(self.usb_page)

        # 2) SERIAL: COM 口下拉 + 波特率
        self.serial_page = QWidget()
        ser_lay = QHBoxLayout(self.serial_page)
        ser_lay.setContentsMargins(0, 0, 0, 0)
        self.serial_combo = QComboBox()
        self.serial_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.serial_combo.setToolTip("RS-232 串口号，默认 9600 8N1")
        self.serial_baud_combo = QComboBox()
        for b in SERIAL_BAUDRATES:
            self.serial_baud_combo.addItem(str(b), b)
        self.serial_baud_combo.setCurrentIndex(
            SERIAL_BAUDRATES.index(default_baudrate)
            if default_baudrate in SERIAL_BAUDRATES else 0)
        self.serial_baud_combo.setFixedWidth(88)
        self.serial_baud_combo.setToolTip("波特率，默认 9600（Keithley 默认 9600, 8N1）")
        ser_lay.addWidget(self.serial_combo)
        ser_lay.addWidget(self.serial_baud_combo)
        self.stack.addWidget(self.serial_page)

        lay.addWidget(self.stack)

        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.usb_scan_btn.clicked.connect(self.refresh_usb_resources)
        self.usb_iface_combo.currentIndexChanged.connect(self._on_usb_iface_changed)
        self.serial_baud_combo.currentIndexChanged.connect(self._on_baud_changed)

        # 地址变更通知（用于重置联机状态指示）
        self.lan_ip_edit.textChanged.connect(lambda _t: self.addr_changed.emit())
        self.lan_port_spin.valueChanged.connect(lambda _v: self.addr_changed.emit())
        self.usb_combo.currentIndexChanged.connect(
            lambda _i: self.addr_changed.emit())
        self.serial_combo.currentIndexChanged.connect(
            lambda _i: self.addr_changed.emit())

        # 初始化串口列表（pyserial 毫秒级完成）；USB/VISA 扫描支持延后到后台执行
        self.refresh_serial_ports()

        self.mode_combo.setCurrentIndex(self.mode_combo.findData(default_mode))
        self._apply_mode(default_mode)
        if defer_scan:
            self._usb_iface = default_usb_iface
            i = self.usb_iface_combo.findData(default_usb_iface)
            if i >= 0:
                self.usb_iface_combo.blockSignals(True)
                self.usb_iface_combo.setCurrentIndex(i)
                self.usb_iface_combo.blockSignals(False)
        else:
            self._apply_usb_iface(default_usb_iface)

    # ---------------- 模式切换 ----------------
    def _on_mode_changed(self, _idx: int):
        mode = self.mode_combo.currentData()
        self._apply_mode(mode)
        self.mode_changed.emit(mode)

    def _apply_mode(self, mode: str):
        """切换堆叠页 + 同步内部状态"""
        idx = {MODE_LAN: 0, MODE_USB: 1, MODE_SERIAL: 2}.get(mode, 0)
        self.stack.setCurrentIndex(idx)
        self._mode = mode

    # ---------------- USB 接口类型切换 ----------------
    def _on_usb_iface_changed(self, _idx: int):
        iface = self.usb_iface_combo.currentData()
        self._apply_usb_iface(iface)
        self.addr_changed.emit()

    def _on_baud_changed(self, _idx: int):
        """波特率变更：地址没变，但连接参数变了，通知外部重置联机状态"""
        self._baudrate = self.baudrate
        self.addr_changed.emit()

    def _apply_usb_iface(self, iface: str):
        """切换 USB 接口类型，并刷新对应资源列表"""
        self._usb_iface = iface
        i = self.usb_iface_combo.findData(iface)
        if i >= 0:
            self.usb_iface_combo.blockSignals(True)
            self.usb_iface_combo.setCurrentIndex(i)
            self.usb_iface_combo.blockSignals(False)
        if iface == USB_IFACE_CDC:
            self.refresh_usb_resources(silent=True)
        else:
            self.refresh_usb_resources(silent=True)

    # ---------------- 属性 ----------------
    @property
    def mode(self) -> str:
        return self.mode_combo.currentData()

    @property
    def usb_iface(self) -> str:
        """当前 USB 接口类型：USBTMC / CDC"""
        return self.usb_iface_combo.currentData() or USB_IFACE_USBTMC

    @property
    def baudrate(self) -> int:
        """当前串口波特率"""
        try:
            return int(self.serial_baud_combo.currentData())
        except Exception:
            return DEFAULT_SERIAL_BAUDRATE

    @property
    def address(self) -> str:
        """返回当前模式对应的地址字符串（供连接时使用）"""
        m = self.mode
        if m == MODE_LAN:
            ip = self.lan_ip_edit.text().strip()
            if not ip:
                return ""
            if ":" in ip:
                ip = ip.split(":", 1)[0]
            return f"{ip}:{self.lan_port_spin.value()}"
        if m == MODE_USB:
            if self.usb_combo.currentData():
                return self.usb_combo.currentData()
            return self.usb_combo.currentText().strip()
        if m == MODE_SERIAL:
            return self.serial_combo.currentText().strip()
        return ""

    def set_mode(self, mode: str):
        i = self.mode_combo.findData(mode)
        if i >= 0:
            self.mode_combo.setCurrentIndex(i)

    def set_usb_iface(self, iface: str):
        i = self.usb_iface_combo.findData(iface)
        if i >= 0:
            self.usb_iface_combo.setCurrentIndex(i)

    def set_baudrate(self, baud: int):
        i = self.serial_baud_combo.findData(int(baud))
        if i >= 0:
            self.serial_baud_combo.setCurrentIndex(i)

    def set_address(self, addr: str):
        """按当前模式写入地址"""
        addr = (addr or "").strip()
        m = self.mode
        if m == MODE_LAN:
            if ":" in addr:
                ip, port = addr.rsplit(":", 1)
                self.lan_ip_edit.setText(ip)
                try:
                    self.lan_port_spin.setValue(int(port))
                except ValueError:
                    pass
            else:
                self.lan_ip_edit.setText(addr)
        elif m == MODE_USB:
            i = self.usb_combo.findData(addr)
            if i >= 0:
                self.usb_combo.setCurrentIndex(i)
            else:
                self.usb_combo.setEditable(True)
                self.usb_combo.setCurrentText(addr)
        elif m == MODE_SERIAL:
            i = self.serial_combo.findText(addr)
            if i >= 0:
                self.serial_combo.setCurrentIndex(i)
            else:
                self.serial_combo.setEditable(True)
                self.serial_combo.setCurrentText(addr)

    # ---------------- 资源枚举 ----------------
    def refresh_usb_resources(self, silent: bool = False) -> list[str]:
        """
        重新枚举当前 USB 接口类型对应的资源。

        USBTMC → VISA USBTMC 资源
        CDC    → USB 虚拟串口 (COMx)
        """
        if self.usb_iface == USB_IFACE_CDC:
            return self._refresh_cdc_ports(silent=silent)

        current = self.usb_combo.currentData() if self.usb_combo.count() else None
        resources = [r for r in list_visa_resources() if is_usbtmc_resource(r)]
        self._usb_resources = resources

        self.usb_combo.blockSignals(True)
        self.usb_combo.clear()
        self.usb_combo.setEditable(True)
        if resources:
            for r in resources:
                pid = usb_model_of(r)
                self.usb_combo.addItem(f"{r}   [PID {pid}]", r)
        else:
            self.usb_combo.addItem("（未发现 USBTMC 设备，点击 ⟳ 刷新）", "")
        # 尽量保持原选中项
        if current:
            i = self.usb_combo.findData(current)
            if i >= 0:
                self.usb_combo.setCurrentIndex(i)
        self.usb_combo.blockSignals(False)

        if not silent:
            if resources:
                self.log_msg.emit(f"USB 资源刷新：发现 {len(resources)} 个 USBTMC 设备")
                for r in resources:
                    self.log_msg.emit(f"    {r}  (PID {usb_model_of(r)})")
            else:
                self.log_msg.emit(
                    "USB 资源刷新：未发现任何 USBTMC 设备。"
                    "若设备管理器显示的是「USB 串口设备」，请把接口类型改成「虚拟串口 (COM)」。"
                )
        self.usb_refreshed.emit(resources)
        return resources

    def _refresh_cdc_ports(self, silent: bool = False) -> list[str]:
        """枚举 USB 虚拟串口"""
        current = self.usb_combo.currentData() if self.usb_combo.count() else None
        ports = list_serial_ports()

        self.usb_combo.blockSignals(True)
        self.usb_combo.clear()
        self.usb_combo.setEditable(True)
        if ports:
            for p in ports:
                desc = describe_serial_port(p)
                self.usb_combo.addItem(f"{p}" + (f"  [{desc}]" if desc else ""), p)
        else:
            self.usb_combo.addItem("（未发现 USB 虚拟串口，点击 ⟳ 刷新）", "")
        if current:
            i = self.usb_combo.findData(current)
            if i >= 0:
                self.usb_combo.setCurrentIndex(i)
        self.usb_combo.blockSignals(False)

        if not silent:
            if ports:
                self.log_msg.emit(f"USB 虚拟串口刷新：发现 {len(ports)} 个端口")
                for p in ports:
                    self.log_msg.emit(f"    {p}  {describe_serial_port(p)}")
            else:
                self.log_msg.emit(
                    "USB 虚拟串口刷新：未发现 COM 端口。"
                    "若设备管理器显示的是「USB 测试与测量设备 (IVI)」，"
                    "请把接口类型改成 USBTMC。"
                )
        self.usb_refreshed.emit(ports)
        return ports

    def refresh_serial_ports(self) -> list[str]:
        """枚举串口 (ASRL 资源 + pyserial 端口)"""
        current = self.serial_combo.currentText() if self.serial_combo.count() else None
        ports = list_serial_ports()

        self.serial_combo.blockSignals(True)
        self.serial_combo.clear()
        self.serial_combo.setEditable(True)
        for p in ports:
            desc = describe_serial_port(p)
            self.serial_combo.addItem(f"{p}" + (f"  [{desc}]" if desc else ""), p)
        if not ports:
            self.serial_combo.addItem("（未发现串口）", "")
        if current:
            i = self.serial_combo.findText(current)
            if i >= 0:
                self.serial_combo.setCurrentIndex(i)
        self.serial_combo.blockSignals(False)
        return ports
