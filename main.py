from __future__ import annotations
import sys
import os
import csv
import json
import time
import socket
import random
from datetime import datetime
from pathlib import Path

import numpy as np
import openpyxl
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QGroupBox, QLabel, QLineEdit, QDoubleSpinBox, QSpinBox, QPushButton, QDialog,
    QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox, QCheckBox, QTabWidget,
    QComboBox, QStackedWidget, QSizePolicy
)
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont
import pyqtgraph as pg

# PyVISA（USB USBTMC / 串口 / GPIB 等 VISA 资源通信）
try:
    import pyvisa
    PYVISA_AVAILABLE = True
    PYVISA_ERR = ""
except Exception as _e:  # pragma: no cover
    pyvisa = None
    PYVISA_AVAILABLE = False
    PYVISA_ERR = str(_e)


CONFIG_FILE = Path("channels_config.json")

DEFAULT_CHANNELS_CONFIG = [
    {"id": 0, "name": "P1传感器", "start_v": 0.0, "stop_v": 10.0, "step_v": 1.0, "tol_mv": 10.0, "curr_limit": 0.05, "parse_key": "AI1"},
    {"id": 1, "name": "P2传感器", "start_v": 0.0, "stop_v": 10.0, "step_v": 1.0, "tol_mv": 10.0, "curr_limit": 0.05, "parse_key": "AI2"},
    {"id": 2, "name": "阀门开度", "start_v": 0.0, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 5.0,  "curr_limit": 0.05, "parse_key": "AI3"},
    {"id": 3, "name": "速率设定", "start_v": 0.0, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 5.0,  "curr_limit": 0.05, "parse_key": "AI4"},
    {"id": 4, "name": "压力设定", "start_v": 0.0, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 5.0,  "curr_limit": 0.05, "parse_key": "AI5"},
]


def load_channels_config() -> list:
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list) and len(data) == 5:
                    return data
        except Exception:
            pass
    return [dict(item) for item in DEFAULT_CHANNELS_CONFIG]


def save_channels_config(cfg_list: list):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg_list, f, ensure_ascii=False, indent=2)


def parse_ip_port(addr_str: str, default_port: int = 5025) -> tuple[str, int]:
    addr_str = addr_str.strip()
    if ":" in addr_str:
        ip, port_s = addr_str.split(":", 1)
        return ip.strip(), int(port_s.strip())
    return addr_str, default_port


# ==========================================
# 1. 真实仪器 SCPI 通信驱动层
#    支持三种传输方式：LAN(TCP Raw) / USB(USBTMC via VISA) / RS-232(Serial)
#    驱动层只依赖统一的 write/query/close 接口，切换物理链路不影响 SCPI 指令
# ==========================================
class ScpiClientBase:
    """所有 SCPI 传输层的统一接口（LAN / USB / 串口）"""

    transport_name = "BASE"

    def connect(self):
        raise NotImplementedError

    def write(self, cmd: str):
        raise NotImplementedError

    def query(self, cmd: str) -> str:
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

    def describe(self) -> str:
        return self.transport_name


class ScpiSocketClient(ScpiClientBase):
    """通用 TCP Raw Socket SCPI 客户端（适用于 Keithley 2280S & DMM7510）"""
    transport_name = "LAN"

    def __init__(self, ip: str, port: int = 5025, timeout: float = 3.0):
        self.ip = ip
        self.port = port
        self.timeout = timeout
        self.sock: socket.socket | None = None

    def connect(self):
        self.close()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect((self.ip, self.port))
        self.sock = s

    def write(self, cmd: str):
        if not self.sock:
            raise ConnectionError(f"仪器 {self.ip}:{self.port} 未连接")
        msg = (cmd.strip() + "\n").encode("ascii")
        self.sock.sendall(msg)

    def query(self, cmd: str) -> str:
        self.write(cmd)
        chunks = []
        while True:
            data = self.sock.recv(1024)
            if not data:
                break
            chunks.append(data)
            if b"\n" in data:
                break
        return b"".join(chunks).decode("ascii", errors="ignore").strip()

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

    def describe(self) -> str:
        return f"LAN {self.ip}:{self.port}"


class ScpiVisaClient(ScpiClientBase):
    """PyVISA USBTMC / 串口 SCPI 客户端（Keithley 后面板 USB 口即 USBTMC）"""

    transport_name = "USB"

    def __init__(self, resource: str, timeout: float = 5000, baudrate: int | None = None):
        self.resource = resource.strip()
        self.timeout_ms = int(timeout * 1000) if timeout <= 60 else int(timeout)
        self.baudrate = baudrate
        self.inst = None

    def connect(self):
        if not PYVISA_AVAILABLE:
            raise ConnectionError(
                f"PyVISA 不可用，无法使用 USB 通信：{PYVISA_ERR}\n"
                "请执行：pip install pyvisa，并安装 NI-VISA Runtime。"
            )
        self.close()
        rm = pyvisa.ResourceManager()
        all_resources = list(rm.list_resources())

        # 1) 精确匹配（资源名完全一致）
        res = self.resource
        try:
            self.inst = rm.open_resource(res)
        except Exception as e:
            # 2) 前缀模糊匹配：允许只填到 "USB0::0x05E6::0x7510" 这种程度
            matched = None
            if res:
                for cand in all_resources:
                    if cand.upper().startswith(res.upper()):
                        matched = cand
                        break
            if not matched:
                rm.close()
                raise ConnectionError(
                    f"未找到 VISA 资源 '{self.resource}'。\n"
                    f"当前可用资源：{all_resources}\n"
                    f"打开失败原因：{e}\n"
                    "请用「扫描 USB 仪器」按钮自动选择正确的资源名。"
                )
            self.inst = rm.open_resource(matched)

        self.inst.timeout = self.timeout_ms
        # 串口资源需要设置波特率；USB 资源则不需要
        if self.baudrate and self.inst.resource_name.upper().startswith("ASRL"):
            try:
                self.inst.baud_rate = self.baudrate
            except Exception:
                pass
        try:
            self.inst.read_termination = "\n"
            self.inst.write_termination = "\n"
        except Exception:
            pass
        # 打开后立即复位，保证状态干净
        try:
            self.inst.clear()
        except Exception:
            pass

    def write(self, cmd: str):
        if self.inst is None:
            raise ConnectionError(f"VISA 资源 {self.resource} 未连接")
        self.inst.write(cmd.strip())

    def query(self, cmd: str) -> str:
        if self.inst is None:
            raise ConnectionError(f"VISA 资源 {self.resource} 未连接")
        return self.inst.query(cmd.strip()).strip()

    def close(self):
        if self.inst is not None:
            try:
                self.inst.close()
            except Exception:
                pass
            self.inst = None

    def describe(self) -> str:
        return f"USB/VISA {self.resource}"


class Keithley2280SDriver(ScpiClientBase):
    """Keithley 2280S-32-6 程控直流电源驱动（LAN/USB/串口通用）"""

    def __init__(self, transport: ScpiClientBase):
        self.transport = transport
        self.timeout = getattr(transport, "timeout", 3.0)

    def connect(self):
        self.transport.connect()

    def write(self, cmd: str):
        self.transport.write(cmd)

    def query(self, cmd: str) -> str:
        return self.transport.query(cmd)

    def close(self):
        self.transport.close()

    def describe(self) -> str:
        return self.transport.describe()

    def init_output(self, curr_limit: float):
        self.write(":OUTP OFF")
        self.write(":SOUR:FUNC VOLT")
        self.write(":SOUR:VOLT 0.0")
        self.write(f":SOUR:CURR {curr_limit:.4f}")
        self.write(":OUTP ON")

    def set_voltage(self, volt: float):
        self.write(f":SOUR:VOLT {volt:.5f}")

    def safe_shutdown(self):
        try:
            self.write(":SOUR:VOLT 0.0")
            self.write(":OUTP OFF")
        except Exception:
            pass


class KeithleyDMM7510Driver(ScpiClientBase):
    """Keithley DMM7510 七位半数字万用表驱动（LAN/USB/串口通用）"""

    def __init__(self, transport: ScpiClientBase):
        self.transport = transport
        self.timeout = getattr(transport, "timeout", 3.0)

    def connect(self):
        self.transport.connect()

    def write(self, cmd: str):
        self.transport.write(cmd)

    def query(self, cmd: str) -> str:
        return self.transport.query(cmd)

    def close(self):
        self.transport.close()

    def describe(self) -> str:
        return self.transport.describe()

    def init_dcv(self):
        # 设置为直流电压测量模式，自动量程，1 NPLC（20ms积分抗工频干扰）
        self.write(':SENS:FUNC "VOLT:DC"')
        self.write(":SENS:VOLT:RANG:AUTO ON")
        self.write(":SENS:VOLT:NPLC 1")

    def read_voltage(self) -> float:
        resp = self.query(":READ?")
        # DMM7510 默认返回科学计数法电压值，若包含逗号则取第一项
        first_val = resp.split(",")[0].strip()
        return float(first_val)


# ==========================================
# 1.1 仪器连接工厂：根据 UI 配置创建对应的传输层实例
# ==========================================
# USBTMC 资源名格式为 "USB<bus>::0xVID::0xPID::<serial>::INSTR"
# 注意：前缀是 "USB0::"（带总线号），不是 "USB::"（那是 GPIB-over-USB 的写法）
USBTMC_PREFIXES = ("USB0::", "USB1::", "USB2::", "USB3::", "USB4::", "USB5::")


def is_usbtmc_resource(name: str) -> bool:
    """判断一个 VISA 资源名是否为 USBTMC 仪器资源"""
    if not name:
        return False
    up = name.upper()
    if up.startswith("USB::"):
        return True
    return any(up.startswith(p) for p in USBTMC_PREFIXES)


def usb_model_of(resource: str) -> str:
    """
    从 USBTMC 资源名中提取【产品 ID】(PID) 十六进制串（不含 0x）。
    资源名格式：USB<bus>::0x<VID>::0x<PID>::<serial>::INSTR
    例如 'USB0::0x05E6::0x2280::4344351::INSTR' -> '2280'
    """
    parts = resource.split("::")
    # parts[0]=USB0, parts[1]=VID, parts[2]=PID, parts[3]=序列号
    if len(parts) >= 3 and parts[2].lower().startswith("0x"):
        return parts[2][2:].upper()
    # 容错：取第一个非厂商ID的 0x 字段
    for p in parts[1:]:
        if p.lower().startswith("0x"):
            return p[2:].upper()
    return ""


def list_visa_resources() -> list[str]:
    """枚举当前 VISA 可见资源（USB 仪器 / 串口 / 网口）"""
    if not PYVISA_AVAILABLE:
        return []
    try:
        rm = pyvisa.ResourceManager()
        res = list(rm.list_resources())
        rm.close()
        return res
    except Exception:
        return []


def guess_usb_resource(model_keyword: str) -> str | None:
    """
    按型号关键字猜测 USB 仪器资源名。
    支持 '2280'、'0x2280'、'DMM7510'、'2280S' 等写法。

    匹配优先级：
      1. 产品 ID(PID) 精确匹配
      2. 关键字中的数字部分与 PID 相同（如 DMM7510 -> 7510）
      3. 资源名整串包含关键字
    """
    resources = list_visa_resources()
    usb_list = [r for r in resources if is_usbtmc_resource(r)]
    if not usb_list:
        return None

    kw = (model_keyword or "").upper().strip()
    if kw:
        kw_clean = kw.replace("0X", "")

        # 1) PID 精确匹配
        for r in usb_list:
            if usb_model_of(r) == kw_clean:
                return r

        # 2) 提取关键字里的数字串，与 PID 比较（如 'DMM7510' -> '7510'）
        digits = "".join(ch for ch in kw if ch.isdigit())
        if digits:
            for r in usb_list:
                if usb_model_of(r) == digits:
                    return r

        # 3) 整串包含匹配
        for r in usb_list:
            if kw in r.upper():
                return r

    # 只有一个 USB 设备时直接返回
    return usb_list[0] if len(usb_list) == 1 else None


def create_instrument_client(mode: str, addr: str, timeout: float = 3.0) -> ScpiClientBase:
    """
    根据 mode 与 addr 创建对应的 SCPI 传输层实例。

    mode:
      - "LAN"    : addr 形如 "192.168.1.102:5025"
      - "USB"    : addr 形如 "USB0::0x05E6::0x2280::4344351::INSTR"
                   （也可只填 '2280' 之类的型号关键字，程序会自动匹配）
      - "SERIAL" : addr 形如 "COM5" 或 "ASRL5::INSTR"
    """
    mode = (mode or "LAN").upper()
    addr = (addr or "").strip()

    if not addr:
        raise ConnectionError(f"通信方式 [{mode}] 下的地址为空，请先在界面上填写地址。")

    if mode == "LAN":
        ip, port = parse_ip_port(addr, 5025)
        return ScpiSocketClient(ip, port, timeout=timeout)

    if mode == "USB":
        if not is_usbtmc_resource(addr):
            # 地址不是合法 USBTMC 资源名，当作型号关键字去自动匹配
            guessed = guess_usb_resource(addr)
            if not guessed:
                raise ConnectionError(
                    f"无法自动匹配 USB 资源 '{addr}'。\n"
                    f"当前可用资源：{list_visa_resources()}"
                )
            addr = guessed
        return ScpiVisaClient(addr, timeout=timeout)

    if mode == "SERIAL":
        if not addr.upper().startswith("ASRL"):
            # 允许填 COMx
            if addr.upper().startswith("COM"):
                idx = addr[3:]
                addr = f"ASRL{idx}::INSTR"
            else:
                raise ConnectionError(f"串口地址无效：{addr}（应为 COMx 或 ASRLx::INSTR）")
        return ScpiVisaClient(addr, timeout=timeout, baudrate=9600)

    raise ValueError(f"未知的通信方式：{mode}")


# ==========================================
# 2. 通道参数配置弹窗
# ==========================================
class ChannelConfigDialog(QDialog):
    def __init__(self, cfg_list: list, parent=None):
        super().__init__(parent)
        self.setWindowTitle("5路模拟量输入 (AI) 通道参数配置")
        self.resize(820, 320)
        self.cfg_list = [dict(c) for c in cfg_list]

        layout = QVBoxLayout(self)
        tip = QLabel("提示：双击单元格修改参数。设定电源限流保护可防止接线短路烧毁电路板 AI 端口。")
        tip.setStyleSheet("color: #1565C0; font-weight: bold;")
        layout.addWidget(tip)

        self.table = QTableWidget(5, 7)
        self.table.setHorizontalHeaderLabels([
            "通道号", "AI 通道名称", "起始电压 (V)", "终止电压 (V)",
            "步进增量 (V)", "误差阈值 (±mV)", "电源限流保护 (A)"
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.load_to_table()
        layout.addWidget(self.table)

        btn_bar = QHBoxLayout()
        reset_btn = QPushButton("恢复默认参数")
        reset_btn.clicked.connect(self.reset_defaults)
        save_btn = QPushButton("💾 保存并应用配置")
        save_btn.setStyleSheet("background-color: #2E7D32; color: white; font-weight: bold; padding: 6px 16px;")
        save_btn.clicked.connect(self.validate_and_accept)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)

        btn_bar.addWidget(reset_btn)
        btn_bar.addStretch()
        btn_bar.addWidget(cancel_btn)
        btn_bar.addWidget(save_btn)
        layout.addLayout(btn_bar)

    def load_to_table(self):
        for row, ch in enumerate(self.cfg_list):
            id_item = QTableWidgetItem(f"AI{row + 1}")
            id_item.setFlags(id_item.flags() & ~Qt.ItemIsEditable)
            id_item.setTextAlignment(Qt.AlignCenter)
            id_item.setBackground(QColor("#EEEEEE"))

            vals = [
                ch["name"],
                f"{ch['start_v']:.2f}",
                f"{ch['stop_v']:.2f}",
                f"{ch['step_v']:.2f}",
                f"{ch['tol_mv']:.2f}",
                f"{ch['curr_limit']:.3f}",
            ]
            self.table.setItem(row, 0, id_item)
            for col, text in enumerate(vals, start=1):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, col, item)

    def reset_defaults(self):
        self.cfg_list = [dict(c) for c in DEFAULT_CHANNELS_CONFIG]
        self.load_to_table()

    def validate_and_accept(self):
        new_list = []
        try:
            for row in range(5):
                name = self.table.item(row, 1).text().strip()
                start_v = float(self.table.item(row, 2).text())
                stop_v = float(self.table.item(row, 3).text())
                step_v = float(self.table.item(row, 4).text())
                tol_mv = float(self.table.item(row, 5).text())
                curr_limit = float(self.table.item(row, 6).text())

                if not name:
                    raise ValueError(f"AI{row+1} 名称不能为空")
                if start_v < 0 or stop_v <= start_v or stop_v > 12.0:
                    raise ValueError(f"AI{row+1} ({name}) 电压范围非法（需满足 0 <= 起始 < 终止 <= 12V）")
                if step_v <= 0 or step_v > (stop_v - start_v):
                    raise ValueError(f"AI{row+1} ({name}) 步进值不合理")
                if tol_mv <= 0 or curr_limit <= 0 or curr_limit > 1.0:
                    raise ValueError(f"AI{row+1} ({name}) 阈值或限流保护值超出安全范围")

                updated = dict(self.cfg_list[row])
                updated.update({
                    "name": name, "start_v": start_v, "stop_v": stop_v,
                    "step_v": step_v, "tol_mv": tol_mv, "curr_limit": curr_limit,
                })
                new_list.append(updated)
        except ValueError as e:
            QMessageBox.warning(self, "参数校验失败", str(e))
            return

        self.cfg_list = new_list
        save_channels_config(self.cfg_list)
        self.accept()


# ==========================================
# 3. 后台测试线程（真实电源+万用表 + 闭环判稳 + 模拟电路板）
# ==========================================
class ChannelTestWorker(QThread):
    # 信号：(通道id, 序号, 设定V, DMM真值V, 板载值V, 绝对误差mV, 相对误差%, 稳定耗时ms, 是否通过)
    point_measured = Signal(int, int, float, float, float, float, float, int, bool)
    channel_finished = Signal(int, list, bool, str)
    log_msg = Signal(str)

    def __init__(self, ch_cfg: dict, common_params: dict):
        super().__init__()
        self.ch_cfg = ch_cfg
        self.params = common_params
        self._is_running = True

    def stop(self):
        self._is_running = False

    def read_board_ai_voltage_sim(self, ch_id: int, true_v: float, sim_fault: bool) -> float:
        """
        【模拟电路板读数接口】
        晚点拿到电路板纯文本协议后，直接把这里替换为 Socket 读取并解析文本字符串即可。
        """
        if sim_fault and ch_id == 1 and true_v >= 6.0:
            return round(true_v * 1.0016 + 0.0045 + random.uniform(-0.0003, 0.0003), 4)
        return round(true_v * 0.9998 + 0.0010 + random.uniform(-0.0002, 0.0002), 4)

    def wait_until_stable(
        self,
        dmm: KeithleyDMM7510Driver | None,
        target_v: float,
        min_delay_ms: int,
        stab_tol_mv: float,
        timeout_ms: int = 3000
    ) -> tuple[bool, float, int]:
        """
        闭环判稳引擎：
        1. 先等待最小物理建立延时
        2. 连续读取 DMM7510，直到连续 3 次峰峰值波动 <= stab_tol_mv 且到位
        """
        start_t = time.perf_counter()
        time.sleep(min_delay_ms / 1000.0)

        recent_readings = []
        required_samples = 3

        while self._is_running:
            elapsed_ms = int((time.perf_counter() - start_t) * 1000)

            if dmm is not None:
                # 真实 DMM7510 采样
                curr_v = dmm.read_voltage()
            else:
                # 纯离线演示模式下的指数收敛仿真
                tau_ms = 60.0
                transient = -0.05 * np.exp(-elapsed_ms / tau_ms) if target_v > 0 else 0.0
                curr_v = target_v + transient + random.uniform(-0.00004, 0.00004)

            recent_readings.append(curr_v)
            if len(recent_readings) > required_samples:
                recent_readings.pop(0)

            if len(recent_readings) == required_samples:
                span_mv = (max(recent_readings) - min(recent_readings)) * 1000.0
                offset_mv = abs(curr_v - target_v) * 1000.0
                # 波动收敛在阈值内，且确认电源输出未因过流保护跌落（偏差 < 80mV）
                if span_mv <= stab_tol_mv and offset_mv < 80.0:
                    return True, round(curr_v, 6), elapsed_ms

            if elapsed_ms >= timeout_ms:
                return False, round(curr_v, 6), elapsed_ms

            time.sleep(0.03)

        return False, 0.0, int((time.perf_counter() - start_t) * 1000)

    def run(self):
        ch_id = self.ch_cfg["id"]
        ch_name = self.ch_cfg["name"]
        start_v = self.ch_cfg["start_v"]
        stop_v = self.ch_cfg["stop_v"]
        step_v = self.ch_cfg["step_v"]
        tol_mv = self.ch_cfg["tol_mv"]
        curr_limit = self.ch_cfg["curr_limit"]

        min_delay_ms = self.params["min_delay_ms"]
        stab_tol_mv = self.params["stab_tol_mv"]
        sim_fault = self.params["sim_fault"]
        sim_instruments = self.params["sim_instruments"]

        psu: Keithley2280SDriver | None = None
        dmm: KeithleyDMM7510Driver | None = None
        results = []

        try:
            # 1. 建立真实仪器连接与初始化（除非勾选了纯离线演示）
            if not sim_instruments:
                psu_mode = self.params["psu_mode"]
                dmm_mode = self.params["dmm_mode"]
                psu_addr = self.params["psu_addr"]
                dmm_addr = self.params["dmm_addr"]

                self.log_msg.emit(f"正在连接电源 [{psu_mode}] {psu_addr} 与万用表 [{dmm_mode}] {dmm_addr}...")
                psu = Keithley2280SDriver(create_instrument_client(psu_mode, psu_addr, timeout=5.0))
                psu.connect()
                self.log_msg.emit(f"  电源已连接: {psu.describe()} | {psu.query('*IDN?')}")
                psu.init_output(curr_limit)

                dmm = KeithleyDMM7510Driver(create_instrument_client(dmm_mode, dmm_addr, timeout=5.0))
                dmm.connect()
                self.log_msg.emit(f"  万用表已连接: {dmm.describe()} | {dmm.query('*IDN?')}")
                dmm.init_dcv()

            # 2. 生成扫描序列
            voltages = []
            curr = start_v
            while curr <= stop_v + 1e-6:
                voltages.append(round(curr, 4))
                curr += step_v

            self.log_msg.emit(f"开始测试 [{self.params['sn']}] -> AI{ch_id+1}【{ch_name}】({start_v}~{stop_v}V)...")

            for idx, set_v in enumerate(voltages, start=1):
                if not self._is_running:
                    self.log_msg.emit(f"AI{ch_id+1}【{ch_name}】已手动停止！")
                    self.channel_finished.emit(ch_id, results, True, "")
                    return

                # 3. 电源设置新电压
                if psu is not None:
                    psu.set_voltage(set_v)

                # 4. 闭环等待电源与万用表完全稳定
                is_stable, dmm_v, settle_ms = self.wait_until_stable(
                    dmm=dmm,
                    target_v=set_v,
                    min_delay_ms=min_delay_ms,
                    stab_tol_mv=stab_tol_mv,
                    timeout_ms=3000
                )

                if not self._is_running:
                    self.channel_finished.emit(ch_id, results, True, "")
                    return

                # 5. 稳定后读取电路板 AI 值（当前为模拟读取）
                board_v = self.read_board_ai_voltage_sim(ch_id, dmm_v, sim_fault)

                # 6. 误差与单点判定（必须稳定且误差在阈值内才算 PASS）
                abs_err_mv = round((board_v - dmm_v) * 1000.0, 3)
                rel_err_pct = round(((board_v - dmm_v) / dmm_v * 100.0), 3) if abs(dmm_v) > 1e-4 else 0.0
                is_pass = is_stable and (abs(abs_err_mv) <= tol_mv)

                row_data = {
                    "idx": idx,
                    "set_v": set_v,
                    "dmm_v": dmm_v,
                    "board_v": board_v,
                    "abs_err_mv": abs_err_mv,
                    "rel_err_pct": rel_err_pct,
                    "settle_ms": settle_ms,
                    "stable": is_stable,
                    "pass": is_pass
                }
                results.append(row_data)

                self.log_msg.emit(
                    f"AI{ch_id+1} 点 {idx}/{len(voltages)}: 设定 {set_v:.2f}V | DMM {dmm_v:.5f}V | "
                    f"板载 {board_v:.4f}V | 误差 {abs_err_mv:+.2f}mV | 稳定耗时 {settle_ms}ms"
                )
                self.point_measured.emit(ch_id, idx, set_v, dmm_v, board_v, abs_err_mv, rel_err_pct, settle_ms, is_pass)

            self.log_msg.emit(f"AI{ch_id+1}【{ch_name}】测试完成，电源已安全归零断电。")
            self.channel_finished.emit(ch_id, results, False, "")

        except Exception as e:
            err_msg = f"仪器通信或采集异常：{str(e)}"
            self.log_msg.emit(err_msg)
            self.channel_finished.emit(ch_id, results, True, err_msg)

        finally:
            # 无论正常结束、用户停止还是网络异常，强制把电源归零并关闭输出！
            if psu is not None:
                psu.safe_shutdown()
                psu.close()
            if dmm is not None:
                dmm.close()


# ==========================================
# 4. 整机 5 路 AI 报告生成器（含稳定耗时列）
# ==========================================
class ChannelAccuracyEvaluator:
    """
    通道精度评定器。

    依据校准/检定惯例，从逐点采集数据计算每个模拟量输入通道的精度指标：

      1. 最大绝对误差  (mV)      —— 全部测试点中 |误差| 的最大值
      2. 平均绝对误差  (mV)      —— 全部测试点 |误差| 的算术平均
      3. 均方根误差    (mV)      —— sqrt(mean(err^2))，含随机噪声成分
      4. 相对误差      (%)      —— 最大绝对误差 / 量程上限 × 100%
      5. 线性度误差    (mV)      —— 相对最佳拟合直线的最大偏离（INL）
      6. 增益误差      (%)      —— 拟合斜率相对 1.0 的偏差
      7. 零点偏置      (mV)      —— 拟合截距（0V 处引入的固定误差）
      8. 满量程误差    (mV)      —— 终点处相对理想值的偏差
      9. 噪声水平      (mV)      —— 拟合残差标准差(1σ)，表征随机噪声/重复性
     10. 精度等级判定            —— 按最大绝对误差与阈值之比给出等级
    """

    # 精度等级：(阈值占比上限, 等级名称, 颜色)
    GRADES = [
        (0.30, "A级 (优)", "C6EFCE"),
        (0.60, "B级 (良)", "E2EFDA"),
        (0.85, "C级 (合格)", "FFEB9C"),
        (1.00, "D级 (临界)", "FCE4D6"),
    ]

    @staticmethod
    def evaluate(ch: dict, res: list) -> dict:
        """计算单通道的全部精度指标"""
        n = len(res)
        out = {
            "tested": n > 0,
            "n_points": n,
            "status": "未测试",
            "grade": "—",
            "grade_fill": "EDEDED",
            "max_abs_err_mv": None,
            "avg_abs_err_mv": None,
            "rms_err_mv": None,
            "rel_err_pct": None,
            "lin_err_mv": None,
            "gain_err_pct": None,
            "zero_offset_mv": None,
            "fs_err_mv": None,
            "repeat_mv": None,
            "repeat_label": "噪声水平 (1σ)",
            "slope": None,
            "intercept": None,
            "fit_r2": None,
            "fit_txt": "—",
            "pass": False,
            "fail_points": 0,
        }
        if not res:
            return out

        errs = np.array([r["abs_err_mv"] for r in res], dtype=float)
        dmm = np.array([r["dmm_v"] for r in res], dtype=float)
        board = np.array([r["board_v"] for r in res], dtype=float)

        max_abs = float(np.max(np.abs(errs)))
        avg_abs = float(np.mean(np.abs(errs)))
        rms = float(np.sqrt(np.mean(errs ** 2)))

        out["max_abs_err_mv"] = max_abs
        out["avg_abs_err_mv"] = avg_abs
        out["rms_err_mv"] = rms
        out["fail_points"] = int(sum(1 for r in res if not r["pass"]))
        out["pass"] = all(r["pass"] for r in res)
        out["status"] = "PASS" if out["pass"] else "FAIL"

        # 相对误差：按量程上限（stop_v）折算 FS
        fs = float(ch.get("stop_v", 0.0)) or 1.0
        out["rel_err_pct"] = max_abs / fs * 100.0

        # 线性度 / 增益 / 零点偏置（最小二乘拟合 dmm = k*board + b）
        if n >= 2 and float(np.ptp(board)) > 1e-9:
            k, b = np.polyfit(board, dmm, 1)
            fit = k * board + b
            resid = dmm - fit
            out["slope"] = float(k)
            out["intercept"] = float(b)
            out["lin_err_mv"] = float(np.max(np.abs(resid))) * 1000.0
            out["gain_err_pct"] = (k - 1.0) * 100.0
            out["zero_offset_mv"] = float(b) * 1000.0
            out["fit_txt"] = f"y = {k:.6f}x {b:+.6f}"
            # 决定系数 R²
            ss_res = float(np.sum(resid ** 2))
            ss_tot = float(np.sum((dmm - np.mean(dmm)) ** 2))
            out["fit_r2"] = 1.0 - ss_res / ss_tot if ss_tot > 1e-18 else 1.0
        else:
            out["fit_txt"] = "点数不足"

        # 满量程误差：最高测试点处 板载 - DMM
        top = max(res, key=lambda r: r["dmm_v"])
        out["fs_err_mv"] = (top["board_v"] - top["dmm_v"]) * 1000.0

        # 噪声水平（残差标准差）：单向扫描无重复测点，用拟合残差的 1σ 近似随机噪声/重复性
        if n >= 2 and out["lin_err_mv"] is not None:
            out["repeat_mv"] = float(np.std(resid)) * 1000.0
            out["repeat_label"] = "噪声水平 (1σ)"
        else:
            out["repeat_mv"] = None
            out["repeat_label"] = "噪声水平 (1σ)"

        # 精度等级
        tol = float(ch.get("tol_mv", 0.0)) or 1e-9
        ratio = max_abs / tol
        for limit, name, fill in ChannelAccuracyEvaluator.GRADES:
            if ratio <= limit:
                out["grade"] = name
                out["grade_fill"] = fill
                break
        else:
            out["grade"] = "不合格"
            out["grade_fill"] = "FFC7CE"

        return out

    @staticmethod
    def evaluate_all(ch_configs: list, all_ch_results: dict) -> dict:
        """批量评定所有通道"""
        return {
            ch["id"]: ChannelAccuracyEvaluator.evaluate(ch, all_ch_results.get(ch["id"], []))
            for ch in ch_configs
        }


class MultiChannelReportGenerator:
    @staticmethod
    def generate(common_params: dict, ch_configs: list, all_ch_results: dict,
                 log_entries: list | None = None) -> Path:
        now = datetime.now()
        date_str = now.strftime("%Y-%m-%d")
        time_str = now.strftime("%Y-%m-%d %H:%M:%S")
        file_ts = now.strftime("%Y%m%d_%H%M%S")

        report_dir = Path("TestReports") / date_str
        report_dir.mkdir(parents=True, exist_ok=True)

        tested_channels = [ch for ch in ch_configs if len(all_ch_results.get(ch["id"], [])) > 0]
        all_tested = (len(tested_channels) == len(ch_configs))
        all_pass = all_tested and all(
            all(r["pass"] for r in all_ch_results[ch["id"]])
            for ch in ch_configs
        )
        overall_status = "PASS" if all_pass else ("INCOMPLETE" if not all_tested else "FAIL")

        safe_sn = "".join(c for c in common_params["sn"] if c.isalnum() or c in "-_")
        xlsx_path = report_dir / f"{safe_sn}_{file_ts}_{overall_status}.xlsx"

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "模拟量输入(AI)测试报告"

        font_title = Font(name="微软雅黑", size=14, bold=True, color="FFFFFF")
        font_sec = Font(name="微软雅黑", size=11, bold=True, color="1F4E78")
        font_bold = Font(name="微软雅黑", size=10, bold=True)
        font_norm = Font(name="微软雅黑", size=10)
        font_pass = Font(name="微软雅黑", size=10, bold=True, color="006100")
        font_fail = Font(name="微软雅黑", size=10, bold=True, color="9C0006")
        font_warn = Font(name="微软雅黑", size=10, bold=True, color="9C6500")

        fill_header = PatternFill("solid", fgColor="1F4E78")
        fill_sub = PatternFill("solid", fgColor="D9E1F2")
        fill_sec = PatternFill("solid", fgColor="EDEDED")
        fill_pass = PatternFill("solid", fgColor="C6EFCE")
        fill_fail = PatternFill("solid", fgColor="FFC7CE")
        fill_warn = PatternFill("solid", fgColor="FFEB9C")

        thin_side = Side(style="thin", color="BFBFBF")
        border_all = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
        align_center = Alignment(horizontal="center", vertical="center")

        ws.merge_cells("A1:N1")
        ws["A1"] = "电路板 5 路模拟量输入（AI）采集精度整机测试报告"
        ws["A1"].font = font_title
        ws["A1"].fill = fill_header
        ws["A1"].alignment = align_center
        ws.row_dimensions[1].height = 30

        meta_rows = [
            ("设备编号 (SN):", common_params["sn"], "整机总判定:", overall_status),
            ("报告生成时间:", time_str, "完成测试通道:", f"{len(tested_channels)} / 5 路"),
            ("激励源程控电源:", f"Keithley 2280S [{common_params.get('psu_mode', 'LAN')}] {common_params.get('psu_addr', '')}", "标准基准万用表:", f"Keithley DMM7510 [{common_params.get('dmm_mode', 'LAN')}] {common_params.get('dmm_addr', '')}"),
            ("判稳策略参数:", f"最小建立 {common_params['min_delay_ms']}ms / 峰峰收敛 <= {common_params['stab_tol_mv']}mV", "电路板数据源:", "模拟量输入文本协议 (仿真)")
        ]
        for idx, (k1, v1, k2, v2) in enumerate(meta_rows, start=2):
            ws.row_dimensions[idx].height = 22
            ws.cell(idx, 1, k1).font = font_bold
            ws.cell(idx, 1).fill = fill_sub
            ws.merge_cells(start_row=idx, start_column=2, end_row=idx, end_column=7)
            ws.cell(idx, 2, v1).font = font_norm

            ws.cell(idx, 8, k2).font = font_bold
            ws.cell(idx, 8).fill = fill_sub
            ws.merge_cells(start_row=idx, start_column=9, end_row=idx, end_column=14)
            c_val = ws.cell(idx, 9, v2)
            c_val.font = font_norm
            if k2 == "整机总判定:":
                c_val.alignment = align_center
                if overall_status == "PASS":
                    c_val.font, c_val.fill = font_pass, fill_pass
                elif overall_status == "FAIL":
                    c_val.font, c_val.fill = font_fail, fill_fail
                else:
                    c_val.font, c_val.fill = font_warn, fill_warn

            for c in range(1, 15):
                ws.cell(idx, c).border = border_all

        cur_row = 7
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
        ws.cell(cur_row, 1, "一、 5路模拟量输入（AI）通道精度评定总览").font = font_sec
        ws.cell(cur_row, 1).fill = fill_sec
        ws.row_dimensions[cur_row].height = 24
        cur_row += 1

        # ---- 精度评定总览表（14 列）----
        sum_headers = [
            "AI 通道", "输入信号名称", "测试电压范围", "允许误差阈值",
            "最大绝对误差 (mV)", "平均绝对误差 (mV)", "均方根误差 (mV)", "相对误差 (%FS)",
            "线性度误差 (mV)", "增益误差 (%)", "零点偏置 (mV)", "满量程误差 (mV)",
            "拟合公式 (R²)", "精度等级 / 判定",
        ]
        ws.row_dimensions[cur_row].height = 34
        for c_idx, h in enumerate(sum_headers, start=1):
            cell = ws.cell(cur_row, c_idx, h)
            cell.font = font_bold
            cell.fill = fill_sub
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border_all
        cur_row += 1

        accuracy = ChannelAccuracyEvaluator.evaluate_all(ch_configs, all_ch_results)

        for ch in ch_configs:
            ch_id = ch["id"]
            res = all_ch_results.get(ch_id, [])
            acc = accuracy[ch_id]
            ws.row_dimensions[cur_row].height = 26

            if not res:
                row_vals = [
                    f"AI{ch_id + 1}", ch["name"], f"{ch['start_v']:.1f} ~ {ch['stop_v']:.1f} V",
                    f"±{ch['tol_mv']:.1f} mV", "—", "—", "—", "—",
                    "—", "—", "—", "—", "—", "未测试",
                ]
            else:
                avg_ms = int(sum(r["settle_ms"] for r in res) / len(res))
                fit_txt = acc["fit_txt"]
                if acc["fit_r2"] is not None:
                    fit_txt = f"{fit_txt}  (R²={acc['fit_r2']:.6f})"
                row_vals = [
                    f"AI{ch_id + 1}", ch["name"], f"{ch['start_v']:.1f} ~ {ch['stop_v']:.1f} V",
                    f"±{ch['tol_mv']:.1f} mV",
                    f"{acc['max_abs_err_mv']:.3f}",
                    f"{acc['avg_abs_err_mv']:.3f}",
                    f"{acc['rms_err_mv']:.3f}",
                    f"{acc['rel_err_pct']:.4f}",
                    f"{acc['lin_err_mv']:.3f}",
                    f"{acc['gain_err_pct']:+.4f}",
                    f"{acc['zero_offset_mv']:+.3f}",
                    f"{acc['fs_err_mv']:+.3f}",
                    fit_txt,
                    f"{acc['grade']} / {acc['status']}",
                ]

            for c_idx, val in enumerate(row_vals, start=1):
                cell = ws.cell(cur_row, c_idx, val)
                cell.font = font_norm
                cell.alignment = Alignment(horizontal="center", vertical="center")
                cell.border = border_all
                # 最大误差超阈值时标红
                if c_idx in (5, 6, 7, 9, 12) and res:
                    if acc["max_abs_err_mv"] is not None and acc["max_abs_err_mv"] > ch["tol_mv"]:
                        cell.font = font_fail
                        cell.fill = fill_fail
            # 精度等级单元格
            grade_cell = ws.cell(cur_row, 14)
            if res:
                grade_cell.fill = PatternFill("solid", fgColor=acc["grade_fill"])
                grade_cell.font = font_bold
                if acc["status"] == "FAIL":
                    grade_cell.font = font_fail
                elif acc["status"] == "PASS":
                    grade_cell.font = font_pass
            else:
                grade_cell.fill = fill_warn
            cur_row += 1

        # ---- 精度指标说明 ----
        cur_row += 1
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
        ws.cell(cur_row, 1, "精度指标说明").font = font_sec
        ws.cell(cur_row, 1).fill = fill_sec
        ws.row_dimensions[cur_row].height = 22
        cur_row += 1

        notes = [
            "最大绝对误差：全部测试点中 |板载读数 - DMM真值| 的最大值，是判定 PASS/FAIL 的直接依据。",
            "平均绝对误差：全部测试点 |误差| 的算术平均，反映整体误差水平。",
            "均方根误差 RMS：sqrt(mean(err²))，对大误差敏感，可看作含噪声的有效误差。",
            "相对误差 (%FS)：最大绝对误差 ÷ 满量程(测试上限) × 100%，即满量程相对误差。",
            "线性度误差 INL：相对最小二乘最佳拟合直线的最大偏离量，表征非线性成分。",
            "增益误差：拟合斜率相对 1.0 的偏差百分比，表征比例误差(量程缩放)。",
            "零点偏置：拟合截距换算成 mV，表征 0V 处的固定偏差。",
            "满量程误差：最高测试点处板载读数与 DMM 真值的差值。",
            "噪声水平 (1σ)：拟合残差的标准差，表征随机噪声与重复性（单向扫描无重复测点时的近似）。",
            "拟合公式：以板载读数为自变量、DMM 真值为因变量的最小二乘直线 y = kx + b，R² 为决定系数(越接近 1 越线性)。",
            "精度等级：按 最大绝对误差/允许阈值 的比值划分 —— ≤30% 为 A 级，≤60% 为 B 级，≤85% 为 C 级，≤100% 为 D 级(临界)，>100% 判不合格。",
        ]
        for note in notes:
            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
            ws.cell(cur_row, 1, f"· {note}").font = font_norm
            ws.cell(cur_row, 1).alignment = Alignment(horizontal="left", vertical="center")
            ws.row_dimensions[cur_row].height = 16
            cur_row += 1

        cur_row += 1
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
        ws.cell(cur_row, 1, "二、 各模拟量输入通道逐点采集明细").font = font_sec
        ws.cell(cur_row, 1).fill = fill_sec
        ws.row_dimensions[cur_row].height = 24
        cur_row += 1

        detail_headers = ["测试点", "电源设定 (V)", "DMM7510 真值 (V)", "电路板 AI 读数 (V)", "绝对误差 (mV)", "相对误差 (%)", "稳定耗时 (ms)", "单点判定"]

        for ch in ch_configs:
            ch_id = ch["id"]
            res = all_ch_results.get(ch_id, [])
            acc = accuracy[ch_id]

            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
            sub_title = (
                f"▶ AI{ch_id + 1}：{ch['name']} "
                f"（范围 {ch['start_v']}~{ch['stop_v']}V，步进 {ch['step_v']}V，阈值 ±{ch['tol_mv']}mV，限流 {ch['curr_limit']}A）"
            )
            ws.cell(cur_row, 1, sub_title).font = font_bold
            ws.cell(cur_row, 1).fill = PatternFill("solid", fgColor="E9EDF4")
            ws.row_dimensions[cur_row].height = 22
            for c in range(1, 15):
                ws.cell(cur_row, c).border = border_all
            cur_row += 1

            if not res:
                ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
                ws.cell(cur_row, 1, "（该模拟量输入通道尚未执行测试）").font = font_norm
                ws.cell(cur_row, 1).alignment = align_center
                ws.row_dimensions[cur_row].height = 20
                for c in range(1, 15):
                    ws.cell(cur_row, c).border = border_all
                cur_row += 2
                continue

            ws.row_dimensions[cur_row].height = 21
            for c_idx, h in enumerate(detail_headers, start=1):
                cell = ws.cell(cur_row, c_idx, h)
                cell.font = font_bold
                cell.fill = fill_sub
                cell.alignment = align_center
                cell.border = border_all
            cur_row += 1

            for r in res:
                ws.row_dimensions[cur_row].height = 19
                vals = [
                    r["idx"], f"{r['set_v']:.3f}", f"{r['dmm_v']:.5f}", f"{r['board_v']:.4f}",
                    f"{r['abs_err_mv']:+.3f}", f"{r['rel_err_pct']:+.3f}%" if abs(r["dmm_v"]) > 1e-4 else "—",
                    f"{r['settle_ms']}" if r["stable"] else f"{r['settle_ms']}(超时)",
                    "PASS" if r["pass"] else "FAIL"
                ]
                for c_idx, val in enumerate(vals, start=1):
                    cell = ws.cell(cur_row, c_idx, val)
                    cell.font = font_norm
                    cell.alignment = align_center
                    cell.border = border_all
                    if c_idx == 8:
                        cell.font = font_pass if r["pass"] else font_fail
                        cell.fill = fill_pass if r["pass"] else fill_fail
                cur_row += 1

            # ---- 本通道精度小结 ----
            avg_ms = int(sum(r["settle_ms"] for r in res) / len(res))
            summary_items = [
                ("测试点数", f"{acc['n_points']} 点"),
                ("最大绝对误差", f"{acc['max_abs_err_mv']:.3f} mV"),
                ("平均绝对误差", f"{acc['avg_abs_err_mv']:.3f} mV"),
                ("均方根误差", f"{acc['rms_err_mv']:.3f} mV"),
                ("相对误差", f"{acc['rel_err_pct']:.4f} %FS"),
                ("线性度误差", f"{acc['lin_err_mv']:.3f} mV"),
                ("增益误差", f"{acc['gain_err_pct']:+.4f} %"),
                ("零点偏置", f"{acc['zero_offset_mv']:+.3f} mV"),
                ("满量程误差", f"{acc['fs_err_mv']:+.3f} mV"),
                ("噪声水平 (1σ)", f"{acc['repeat_mv']:.3f} mV" if acc["repeat_mv"] is not None else "—"),
                ("拟合公式", acc["fit_txt"] + (f"  R²={acc['fit_r2']:.6f}" if acc["fit_r2"] is not None else "")),
                ("平均稳定耗时", f"{avg_ms} ms"),
                ("超差点数", f"{acc['fail_points']} 点"),
            ]
            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
            ws.cell(cur_row, 1, f"▌AI{ch_id + 1} {ch['name']} —— 精度小结").font = font_bold
            ws.cell(cur_row, 1).fill = PatternFill("solid", fgColor="F2F2F2")
            ws.row_dimensions[cur_row].height = 20
            for c in range(1, 15):
                ws.cell(cur_row, c).border = border_all
            cur_row += 1

            # 用 2 行 x 7 列的紧凑布局展示
            for i in range(0, len(summary_items), 7):
                chunk = summary_items[i:i + 7]
                for j, (k, v) in enumerate(chunk):
                    kc = ws.cell(cur_row, j * 2 + 1, k)
                    kc.font = font_bold
                    kc.fill = fill_sub
                    kc.alignment = Alignment(horizontal="center", vertical="center")
                    kc.border = border_all
                    vc = ws.cell(cur_row, j * 2 + 2, v)
                    vc.font = font_norm
                    vc.alignment = Alignment(horizontal="center", vertical="center")
                    vc.border = border_all
                for c in range(len(chunk) * 2 + 1, 15):
                    ws.cell(cur_row, c).border = border_all
                ws.row_dimensions[cur_row].height = 20
                cur_row += 1

            # 精度等级横幅
            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
            grade_cell = ws.cell(cur_row, 1)
            tol_ratio = acc["max_abs_err_mv"] / ch["tol_mv"] * 100.0 if ch["tol_mv"] else 0.0
            grade_cell.value = (
                f"精度等级：{acc['grade']}    通道判定：{acc['status']}    "
                f"最大误差占阈值 {tol_ratio:.1f}%"
            )
            grade_cell.font = font_bold
            grade_cell.fill = PatternFill("solid", fgColor=acc["grade_fill"])
            grade_cell.alignment = Alignment(horizontal="center", vertical="center")
            ws.row_dimensions[cur_row].height = 22
            for c in range(1, 15):
                ws.cell(cur_row, c).border = border_all
            cur_row += 2

        col_widths = [11, 16, 17, 15, 15, 15, 15, 14, 14, 13, 14, 14, 26, 18]
        for idx, width in enumerate(col_widths, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = width

        # 运行日志页
        if log_entries:
            MultiChannelReportGenerator._build_log_sheet(wb, log_entries)

        wb.save(xlsx_path)

        summary_csv = report_dir / f"Daily_Summary_{now.strftime('%Y%m%d')}.csv"
        file_exists = summary_csv.exists()
        with open(summary_csv, mode="a", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            if not file_exists:
                writer.writerow(["测试时间", "设备编号(SN)", "整机判定"] + [f"AI{c['id']+1}_{c['name']}" for c in ch_configs] + ["报告文件名"])
            ch_states = []
            for ch in ch_configs:
                r_list = all_ch_results.get(ch["id"], [])
                ch_states.append("未测" if not r_list else ("PASS" if all(x["pass"] for x in r_list) else "FAIL"))
            writer.writerow([time_str, common_params["sn"], overall_status] + ch_states + [xlsx_path.name])

        return xlsx_path

    # ==========================================
    # 运行日志页
    # ==========================================
    @staticmethod
    def _build_log_sheet(wb, log_entries: list):
        """把运行日志写入独立工作表"""
        ls = wb.create_sheet("运行日志")
        ls.sheet_view.showGridLines = False

        font_title = Font(name="微软雅黑", size=13, bold=True, color="FFFFFF")
        font_bold = Font(name="微软雅黑", size=10, bold=True)
        font_norm = Font(name="微软雅黑", size=9)
        fill_header = PatternFill("solid", fgColor="1F4E78")
        fill_sub = PatternFill("solid", fgColor="D9E1F2")
        level_fill = {
            "OK": PatternFill("solid", fgColor="E2EFDA"),
            "WARN": PatternFill("solid", fgColor="FFF2CC"),
            "ERR": PatternFill("solid", fgColor="FCE4EC"),
            "DEBUG": PatternFill("solid", fgColor="F2F2F2"),
            "INFO": PatternFill("solid", fgColor="FFFFFF"),
        }
        level_font = {
            "OK": Font(name="微软雅黑", size=9, bold=True, color="2E7D32"),
            "WARN": Font(name="微软雅黑", size=9, bold=True, color="B8860B"),
            "ERR": Font(name="微软雅黑", size=9, bold=True, color="C62828"),
            "DEBUG": Font(name="微软雅黑", size=9, color="808080"),
            "INFO": Font(name="微软雅黑", size=9),
        }

        ls.merge_cells("A1:C1")
        ls["A1"] = "运行日志（测试过程记录）"
        ls["A1"].font = font_title
        ls["A1"].fill = fill_header
        ls["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ls.row_dimensions[1].height = 28

        for c_idx, h in enumerate(["时间", "级别", "内容"], start=1):
            cell = ls.cell(2, c_idx, h)
            cell.font = font_bold
            cell.fill = fill_sub
            cell.alignment = Alignment(horizontal="center", vertical="center")

        row = 3
        for ts, level, msg in log_entries:
            ls.cell(row, 1, ts).font = font_norm
            c = ls.cell(row, 2, level)
            c.font = level_font.get(level, font_norm)
            c.fill = level_fill.get(level, level_fill["INFO"])
            c.alignment = Alignment(horizontal="center", vertical="center")
            ls.cell(row, 3, msg).font = font_norm
            row += 1

        ls.column_dimensions["A"].width = 21
        ls.column_dimensions["B"].width = 9
        ls.column_dimensions["C"].width = 110
        ls.freeze_panes = "A3"


# ==========================================
# 5. 单通道图表+表格页签
# ==========================================
class ChannelViewTab(QWidget):
    def __init__(self, ch_cfg: dict):
        super().__init__()
        self.x_set, self.y_dmm, self.y_brd, self.y_err = [], [], [], []
        layout = QVBoxLayout(self)

        charts = QHBoxLayout()
        self.vol_plot = pg.PlotWidget()
        self.vol_plot.addLegend()
        self.vol_plot.showGrid(x=True, y=True)
        self.curve_dmm = self.vol_plot.plot(pen=pg.mkPen("#00E676", width=2), symbol="o", symbolSize=6, name="DMM7510 标准值")
        self.curve_brd = self.vol_plot.plot(pen=pg.mkPen("#FF9100", width=2, style=Qt.DashLine), symbol="x", symbolSize=7, name="电路板 AI 读数")

        self.err_plot = pg.PlotWidget()
        self.err_plot.showGrid(x=True, y=True)
        self.curve_err = self.err_plot.plot(pen=pg.mkPen("#29B6F6", width=2), symbol="s", symbolSize=6)
        self.limit_pos = pg.InfiniteLine(pos=ch_cfg["tol_mv"], angle=0, pen=pg.mkPen("#FF5252", style=Qt.DashLine))
        self.limit_neg = pg.InfiniteLine(pos=-ch_cfg["tol_mv"], angle=0, pen=pg.mkPen("#FF5252", style=Qt.DashLine))
        self.err_plot.addItem(self.limit_pos)
        self.err_plot.addItem(self.limit_neg)

        charts.addWidget(self.vol_plot)
        charts.addWidget(self.err_plot)
        layout.addLayout(charts, stretch=5)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "序号", "电源设定 (V)", "DMM7510 真值 (V)", "电路板 AI 读数 (V)",
            "绝对误差 (mV)", "相对误差 (%)", "稳定耗时 (ms)", "单点判定"
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.table, stretch=4)

        self.apply_config(ch_cfg)

    def apply_config(self, ch_cfg: dict):
        self.vol_plot.setTitle(f"AI{ch_cfg['id']+1} [{ch_cfg['name']}] - 标准值 vs 板载 AI 读数 ({ch_cfg['start_v']}~{ch_cfg['stop_v']}V)")
        self.err_plot.setTitle(f"AI{ch_cfg['id']+1} [{ch_cfg['name']}] - 绝对误差 (mV) [阈值 ±{ch_cfg['tol_mv']}mV]")
        self.limit_pos.setValue(ch_cfg["tol_mv"])
        self.limit_neg.setValue(-ch_cfg["tol_mv"])

    def clear_data(self):
        self.table.setRowCount(0)
        self.x_set.clear()
        self.y_dmm.clear()
        self.y_brd.clear()
        self.y_err.clear()
        self.curve_dmm.setData([], [])
        self.curve_brd.setData([], [])
        self.curve_err.setData([], [])

    def append_point(self, idx, set_v, dmm_v, board_v, abs_err_mv, rel_err_pct, settle_ms, is_pass):
        self.x_set.append(set_v)
        self.y_dmm.append(dmm_v)
        self.y_brd.append(board_v)
        self.y_err.append(abs_err_mv)

        self.curve_dmm.setData(self.x_set, self.y_dmm)
        self.curve_brd.setData(self.x_set, self.y_brd)
        self.curve_err.setData(self.x_set, self.y_err)

        row = self.table.rowCount()
        self.table.insertRow(row)
        items = [
            str(idx), f"{set_v:.3f}", f"{dmm_v:.5f}", f"{board_v:.4f}",
            f"{abs_err_mv:+.3f}", f"{rel_err_pct:+.3f}%" if abs(dmm_v) > 1e-4 else "—",
            f"{settle_ms}", "PASS" if is_pass else "FAIL"
        ]
        for col, text in enumerate(items):
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignCenter)
            if col == 7:
                item.setFont(QFont("微软雅黑", 9, QFont.Bold))
                item.setBackground(QColor("#C8E6C9" if is_pass else "#FFCDD2"))
                item.setForeground(QColor("#1B5E20" if is_pass else "#B71C1C"))
            self.table.setItem(row, col, item)
        self.table.scrollToBottom()


# ==========================================
# 5.5 仪器连接配置控件（按通信方式动态切换输入项）
# ==========================================
MODE_LAN = "LAN"
MODE_USB = "USB"
MODE_SERIAL = "SERIAL"

MODE_LABEL = {
    MODE_LAN: "🌐 LAN",
    MODE_USB: "🔌 USB",
    MODE_SERIAL: "🔗 串口",
}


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


# ==========================================
# 6. 主窗口
# ==========================================
class FiveChannelAIMainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("5路模拟量输入 (AI) 采集精度自动校准系统 [真实仪器 SCPI + 闭环判稳]")
        self.resize(1380, 840)

        self.ch_configs = load_channels_config()
        self.worker = None
        self.all_ch_results = {ch["id"]: [] for ch in self.ch_configs}
        self.ch_buttons = {}
        self.ch_status_labels = {}
        self.ch_tabs = {}
        self.last_report_path = None
        self.log_buffer: list[tuple[str, str, str]] = []

        pg.setConfigOption("background", "#1E1E1E")
        pg.setConfigOption("foreground", "#D4D4D4")
        self.init_ui()

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)

        # 顶部仪器连接配置栏（支持 LAN / USB / RS-232，按方式动态切换输入项）
        net_group = QGroupBox("仪器连接配置（Keithley 2280S & DMM7510 真实 SCPI 通信：LAN / USB / 串口）")
        net_layout = QHBoxLayout(net_group)

        self.psu_conn = InstrumentConnectionWidget(MODE_LAN, "169.254.103.10", self)
        self.dmm_conn = InstrumentConnectionWidget(MODE_LAN, "192.168.1.102", self)

        self.brd_ip_edit = QLineEdit("192.168.1.103:8080")
        self.brd_ip_edit.setFixedWidth(150)

        self.ping_inst_btn = QPushButton("🔌 测试仪器联机 (*IDN?)")
        self.ping_inst_btn.setStyleSheet("background-color: #00695C; color: white; font-weight: bold; padding: 6px 12px;")
        self.ping_inst_btn.clicked.connect(self.test_instrument_connection)

        self.cfg_btn = QPushButton("⚙️ 5路 AI 参数配置")
        self.cfg_btn.setStyleSheet("background-color: #455A64; color: white; font-weight: bold; padding: 6px 12px;")
        self.cfg_btn.clicked.connect(self.open_config_dialog)

        net_layout.addWidget(QLabel("激励电源 (2280S):"))
        net_layout.addWidget(self.psu_conn, 1)
        net_layout.addWidget(QLabel("基准万用表 (DMM7510):"))
        net_layout.addWidget(self.dmm_conn, 1)
        net_layout.addWidget(QLabel("待测电路板 (仿真):"))
        net_layout.addWidget(self.brd_ip_edit)
        net_layout.addWidget(self.ping_inst_btn)
        net_layout.addWidget(self.cfg_btn)
        root_layout.addWidget(net_group)

        body_layout = QHBoxLayout()

        # 左侧操作面板
        left_panel = QVBoxLayout()
        left_panel.setSpacing(10)

        sn_group = QGroupBox("1. 当前待测整机编号 (SN)")
        sn_layout = QVBoxLayout(sn_group)
        self.sn_input = QLineEdit()
        self.sn_input.setPlaceholderText("扫描或输入设备编号（如 SN2026001）...")
        self.sn_input.setStyleSheet("font-size: 14px; font-weight: bold; padding: 6px; border: 2px solid #1976D2;")
        new_dut_btn = QPushButton("🔄 切换下一台设备（清空当前5路数据）")
        new_dut_btn.clicked.connect(self.reset_for_next_device)
        sn_layout.addWidget(self.sn_input)
        sn_layout.addWidget(new_dut_btn)
        left_panel.addWidget(sn_group)

        ch_group = QGroupBox("2. 模拟量输入 (AI) 分路测试按钮")
        ch_grid = QGridLayout(ch_group)
        ch_grid.setVerticalSpacing(8)

        for ch in self.ch_configs:
            ch_id = ch["id"]
            btn = QPushButton()
            btn.setStyleSheet("text-align: left; font-size: 13px; font-weight: bold; padding: 9px 12px; background-color: #1565C0; color: white;")
            btn.clicked.connect(lambda checked=False, cid=ch_id: self.start_channel_test(cid))

            lbl = QLabel("未测试")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setFixedWidth(96)
            lbl.setMinimumHeight(38)
            lbl.setStyleSheet("background-color: #E0E0E0; font-weight: bold; padding: 4px; border-radius: 3px; font-size: 11px;")

            ch_grid.addWidget(btn, ch_id, 0)
            ch_grid.addWidget(lbl, ch_id, 1)
            self.ch_buttons[ch_id] = btn
            self.ch_status_labels[ch_id] = lbl

        self.stop_btn = QPushButton("■ 紧急停止当前测试（电源归零）")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setStyleSheet("background-color: #C62828; color: white; font-weight: bold; padding: 8px;")
        self.stop_btn.clicked.connect(self.stop_test)
        ch_grid.addWidget(self.stop_btn, len(self.ch_configs), 0, 1, 2)
        left_panel.addWidget(ch_group)

        rep_group = QGroupBox("3. 闭环判稳设置与报告导出")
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

        self.sim_inst_chk = QCheckBox("无仪器纯离线仿真模式（未接真实电源/万用表时勾选）")
        self.sim_fault_chk = QCheckBox("模拟 AI2 (P2传感器) 超差（演示 FAIL）")

        self.export_btn = QPushButton("📄 生成整机 5 路 AI 汇总报告 (Excel)")
        self.export_btn.setStyleSheet("background-color: #2E7D32; color: white; font-size: 13px; font-weight: bold; padding: 10px;")
        self.export_btn.setToolTip("生成 Excel 汇总报告（含精度评定总览、逐点明细、运行日志），生成后自动打开")
        self.export_btn.clicked.connect(self.export_full_report)

        rep_layout.addWidget(QLabel("最小建立延时:"), 0, 0)
        rep_layout.addWidget(self.min_delay_spin, 0, 1)
        rep_layout.addWidget(QLabel("判稳峰峰阈值:"), 1, 0)
        rep_layout.addWidget(self.stab_tol_spin, 1, 1)
        rep_layout.addWidget(self.sim_inst_chk, 2, 0, 1, 2)
        rep_layout.addWidget(self.sim_fault_chk, 3, 0, 1, 2)
        rep_layout.addWidget(self.export_btn, 4, 0, 1, 2)
        left_panel.addWidget(rep_group)
        left_panel.addStretch()

        # 右侧标签页
        self.tab_widget = QTabWidget()
        self.tab_widget.setStyleSheet("QTabBar::tab { font-size: 12px; font-weight: bold; padding: 8px 14px; }")
        for ch in self.ch_configs:
            tab = ChannelViewTab(ch)
            self.ch_tabs[ch["id"]] = tab
            self.tab_widget.addTab(tab, "")

        self.refresh_channel_labels()

        body_layout.addLayout(left_panel, stretch=3)
        body_layout.addWidget(self.tab_widget, stretch=7)
        root_layout.addLayout(body_layout)

        # 把两个连接控件的日志转发到状态栏
        self.psu_conn.log_msg.connect(self.append_log)
        self.dmm_conn.log_msg.connect(self.append_log)
        self.psu_conn.mode_changed.connect(
            lambda m: self._on_conn_mode_changed("psu", m)
        )
        self.dmm_conn.mode_changed.connect(
            lambda m: self._on_conn_mode_changed("dmm", m)
        )

        self.statusBar().showMessage(
            "就绪：顶部每台仪器可独立选择 LAN / USB / 串口，界面会自动切换对应的地址输入项。"
        )
        self.append_log("程序启动完成", "OK")
        if PYVISA_AVAILABLE:
            res = list_visa_resources()
            usb = [r for r in res if is_usbtmc_resource(r)]
            self.append_log(f"PyVISA 就绪，VISA 库：{pyvisa.ResourceManager().visalib}", "DEBUG")
            self.append_log(f"USB 仪器：{usb if usb else '（无）'}", "INFO")
        else:
            self.append_log(f"PyVISA 不可用：{PYVISA_ERR}", "ERR")

    def _on_conn_mode_changed(self, which: str, mode: str):
        """仪器通信方式切换后的联动处理"""
        conn = self.psu_conn if which == "psu" else self.dmm_conn
        label = "2280S 电源" if which == "psu" else "DMM7510 万用表"
        self.append_log(f"{label} 通信方式切换为 {mode}", "DEBUG")

        if mode == MODE_USB:
            # 切到 USB：刷新资源并按型号自动选中
            pid = "2280" if which == "psu" else "7510"
            conn.refresh_usb_resources(silent=True)
            guess = guess_usb_resource(pid)
            if guess:
                conn.set_address(guess)
                self.append_log(f"{label} 自动选中 USB 资源：{guess}", "OK")
            else:
                self.append_log(f"{label} 未找到 USB 资源 (PID {pid})，请手动选择", "WARN")

        elif mode == MODE_SERIAL:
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
                "并确认已安装 NI-VISA Runtime（https://www.ni.com/downloads）。"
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

    def test_instrument_connection(self):
        """一键查询电源与万用表的 *IDN? 验证通信是否畅通（LAN / USB / 串口均可）"""
        self.append_log("=== 仪器联机检测 (*IDN?) ===", "DEBUG")
        msgs = []
        targets = [
            ("电源 2280S", self.psu_conn),
            ("万用表 DMM7510", self.dmm_conn),
        ]
        for label, conn in targets:
            mode = conn.mode
            addr = conn.address
            if not addr:
                msgs.append(f"⚠️ {label} [{mode}] 地址为空，请先填写")
                self.append_log(f"{label} [{mode}] 地址为空", "WARN")
                continue
            client = None
            try:
                client = create_instrument_client(mode, addr, timeout=3.0)
                client.connect()
                idn = client.query("*IDN?")
                msgs.append(f"✅ {label} [{mode}] 连接成功：\n    {addr}\n    {idn}")
                self.append_log(f"{label} [{mode}] {addr} → {idn}", "OK")
            except Exception as e:
                msgs.append(f"❌ {label} [{mode}] ({addr}) 连接失败：\n    {str(e)}")
                self.append_log(f"{label} [{mode}] {addr} → {e}", "ERR")
            finally:
                if client:
                    client.close()
        QMessageBox.information(self, "仪器联机检测结果", "\n\n".join(msgs))

    def refresh_channel_labels(self):
        for ch in self.ch_configs:
            cid = ch["id"]
            self.ch_buttons[cid].setText(f"▶ AI{cid+1}: {ch['name']} ({ch['start_v']:.0f}~{ch['stop_v']:.0f}V)")
            self.ch_tabs[cid].apply_config(ch)
            self.tab_widget.setTabText(cid, f"AI{cid+1}: {ch['name']} ({ch['stop_v']:.0f}V)")

    def open_config_dialog(self):
        if self.worker and self.worker.isRunning():
            QMessageBox.warning(self, "正在测试", "请先停止当前测试再修改通道参数！")
            return
        dlg = ChannelConfigDialog(self.ch_configs, self)
        if dlg.exec() == QDialog.Accepted:
            self.ch_configs = dlg.cfg_list
            self.refresh_channel_labels()
            self.statusBar().showMessage("5路模拟量输入 (AI) 参数已更新并保存至 channels_config.json。")

    def start_channel_test(self, ch_id: int):
        sn = self.sn_input.text().strip()
        if not sn:
            QMessageBox.warning(self, "缺少设备编号", "请先输入或扫描待测整机的【设备编号 (SN)】！")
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
            "dmm_mode": self.dmm_conn.mode,
            "dmm_addr": self.dmm_conn.address,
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
            self.tab_widget.setTabText(ch_id, f"AI{ch_id+1}: {ch['name']} [{grade}]")
            self.append_log(
                f"AI{ch_id+1}【{ch['name']}】完成：{grade} / PASS  "
                f"最大误差 {max_err:.3f}mV (阈值 ±{ch['tol_mv']}mV)  "
                f"相对误差 {acc['rel_err_pct']:.4f}%FS  INL {acc['lin_err_mv']:.3f}mV  "
                f"增益误差 {acc['gain_err_pct']:+.4f}%",
                "OK",
            )
        else:
            lbl.setText(status_text)
            lbl.setStyleSheet("background-color: #FFCDD2; color: #B71C1C; font-weight: bold; padding: 4px; border-radius: 3px; font-size: 11px;")
            self.tab_widget.setTabText(ch_id, f"AI{ch_id+1}: {ch['name']} [FAIL]")
            self.append_log(
                f"AI{ch_id+1}【{ch['name']}】未通过：最大误差 {max_err:.3f}mV "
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
            QMessageBox.warning(self, "无测试数据", "当前尚未测试任何 AI 通道！")
            return

        if not auto_triggered and tested_count < len(self.ch_configs):
            reply = QMessageBox.question(
                self, "部分通道未测试",
                f"当前仅完成了 {tested_count}/5 个模拟量输入通道的测试，确定要提前生成报告吗？",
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
        self.append_log(f"整机 5 路 AI 报告已生成：{report_path.name}", "OK")
        self.statusBar().showMessage(f"整机 5 路 AI 报告已保存，正在打开: {report_path.resolve()}")

        # 生成后立即打开报告
        opened = self.open_report_file(report_path)

        if auto_triggered:
            msg = (
                f"设备 [{sn}] 的 5 路模拟量输入已全部测试完成，整机报告已自动保存！\n\n"
                f"文件：{report_path.name}\n"
                f"路径：{report_path.parent.resolve()}"
            )
            if opened:
                msg += "\n\n已在 Excel 中打开报告。"
            QMessageBox.information(self, "整机测试完成", msg)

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


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = FiveChannelAIMainWindow()
    win.show()
    sys.exit(app.exec())