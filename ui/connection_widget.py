"""仪器连接配置控件：按 LAN / USB / 串口动态切换地址输入项。"""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLineEdit, QPushButton, QSizePolicy,
    QSpinBox, QStackedWidget, QWidget,
)

from core.constants import MODE_LAN, MODE_LABEL, MODE_SERIAL, MODE_USB
from core.transport import is_usbtmc_resource, list_visa_resources, usb_model_of


class InstrumentConnectionWidget(QWidget):
    """
    单台仪器的连接配置控件。

    界面按通信方式动态切换，切换到 USB 时不再显示网口 IP，
    切换到 LAN 时不再显示 USB 资源名，切换到串口时只显示 COM 口。

    对外接口：
        .mode     -> 当前通信方式 ("LAN" / "USB" / "SERIAL")
        .address  -> 当前对应的地址字符串
        .set_mode(mode) / .set_address(addr)
    """

    mode_changed = Signal(str)
    log_msg = Signal(str)
    usb_refreshed = Signal(list)
    addr_changed = Signal()

    def __init__(self, default_mode: str = MODE_LAN, default_addr: str = "", parent=None):
        super().__init__(parent)
        self._mode = default_mode
        self._usb_resources: list[str] = []

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        # --- 通信方式下拉 ---
        self.mode_combo = QComboBox()
        for m in (MODE_LAN, MODE_USB, MODE_SERIAL):
            self.mode_combo.addItem(MODE_LABEL[m], m)
        self.mode_combo.setFixedWidth(88)
        self.mode_combo.setToolTip(
            "通信方式：\n"
            "🌐 LAN    —— 网口 + Raw SCPI over TCP（默认 5025 端口）\n"
            "🔌 USB    —— 后面板 USB Type-B，USBTMC 协议\n"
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

        # 1) USB: VISA 资源下拉 + 扫描按钮
        self.usb_page = QWidget()
        usb_lay = QHBoxLayout(self.usb_page)
        usb_lay.setContentsMargins(0, 0, 0, 0)
        self.usb_combo = QComboBox()
        self.usb_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.usb_combo.setToolTip("VISA USBTMC 资源，点击右侧「刷新」重新枚举")
        self.usb_scan_btn = QPushButton("⟳ 刷新")
        self.usb_scan_btn.setFixedWidth(70)
        usb_lay.addWidget(self.usb_combo)
        usb_lay.addWidget(self.usb_scan_btn)
        self.stack.addWidget(self.usb_page)

        # 2) SERIAL: COM 口下拉
        self.serial_page = QWidget()
        ser_lay = QHBoxLayout(self.serial_page)
        ser_lay.setContentsMargins(0, 0, 0, 0)
        self.serial_combo = QComboBox()
        self.serial_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.serial_combo.setToolTip("RS-232 串口号，默认 9600 8N1")
        ser_lay.addWidget(self.serial_combo)
        self.stack.addWidget(self.serial_page)

        lay.addWidget(self.stack)

        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.usb_scan_btn.clicked.connect(self.refresh_usb_resources)

        # 地址变更通知（用于重置联机状态指示）
        self.lan_ip_edit.textChanged.connect(lambda _t: self.addr_changed.emit())
        self.lan_port_spin.valueChanged.connect(lambda _v: self.addr_changed.emit())
        self.usb_combo.currentIndexChanged.connect(
            lambda _i: self.addr_changed.emit())
        self.serial_combo.currentIndexChanged.connect(
            lambda _i: self.addr_changed.emit())

        # 初始化串口列表与 USB 列表
        self.refresh_serial_ports()
        self.refresh_usb_resources(silent=True)

        self.mode_combo.setCurrentIndex(self.mode_combo.findData(default_mode))
        self._apply_mode(default_mode)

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

    # ---------------- 属性 ----------------
    @property
    def mode(self) -> str:
        return self.mode_combo.currentData()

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
        """重新枚举 VISA USBTMC 资源"""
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
            self.usb_combo.addItem("（未发现 USB 仪器，点击 ⟳ 刷新）", "")
        # 尽量保持原选中项
        if current:
            i = self.usb_combo.findData(current)
            if i >= 0:
                self.usb_combo.setCurrentIndex(i)
        self.usb_combo.blockSignals(False)

        if not silent:
            if resources:
                self.log_msg.emit(f"USB 资源刷新：发现 {len(resources)} 个设备")
                for r in resources:
                    self.log_msg.emit(f"    {r}  (PID {usb_model_of(r)})")
            else:
                self.log_msg.emit("USB 资源刷新：未发现任何 USBTMC 设备")
        self.usb_refreshed.emit(resources)
        return resources

    def refresh_serial_ports(self) -> list[str]:
        """枚举串口 (ASRL 资源 + pyserial 端口)"""
        current = self.serial_combo.currentText() if self.serial_combo.count() else None
        ports: list[str] = []
        for r in list_visa_resources():
            if r.upper().startswith("ASRL"):
                ports.append(r)

        self.serial_combo.blockSignals(True)
        self.serial_combo.clear()
        self.serial_combo.setEditable(True)
        for p in ports:
            self.serial_combo.addItem(p, p)
        if not ports:
            self.serial_combo.addItem("（未发现串口）", "")
        if current:
            i = self.serial_combo.findText(current)
            if i >= 0:
                self.serial_combo.setCurrentIndex(i)
        self.serial_combo.blockSignals(False)
        return ports
