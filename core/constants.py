"""
全局常量与路径定义。

本模块不依赖任何第三方库，可被 core / ui 各层安全导入。
"""
from __future__ import annotations

from pathlib import Path

# 项目根目录（本文件位于 <root>/core/constants.py）
BASE_DIR = Path(__file__).resolve().parent.parent

# 通道参数配置文件（基于项目根目录的绝对路径，避免工作目录变化导致读不到配置）
CONFIG_FILE = BASE_DIR / "channels_config.json"

# 报告输出根目录
REPORT_ROOT = BASE_DIR / "TestReports"

# ==========================================
# 通信方式
# ==========================================
MODE_LAN = "LAN"
MODE_USB = "USB"
MODE_SERIAL = "SERIAL"

MODE_LABEL = {
    MODE_LAN: "🌐 LAN",
    MODE_USB: "🔌 USB",
    MODE_SERIAL: "🔗 串口",
}

# USBTMC 资源名格式为 "USB<bus>::0xVID::0xPID::<serial>::INSTR"
# 注意：前缀是 "USB0::"（带总线号），不是 "USB::"（那是 GPIB-over-USB 的写法）
USBTMC_PREFIXES = ("USB0::", "USB1::", "USB2::", "USB3::", "USB4::", "USB5::")

# ==========================================
# USB 接口类型（同一台仪器的 USB 口有两种接法）
# ==========================================
# USBTMC：仪器实现 USBTMC 协议类，Windows 枚举为「USB Test and Measurement Device (IVI)」
#         VISA 资源形如 USB0::0x05E6::0x2280::4344351::INSTR
USB_IFACE_USBTMC = "USBTMC"

# CDC：仪器把 USB 口枚举成虚拟串口（RS-232 over USB），设备管理器显示「USB 串口设备 (COMx)」
#       需要 pyserial 直接读写 COM 口，不需要任何 VISA
USB_IFACE_CDC = "CDC"

USB_IFACE_LABEL = {
    USB_IFACE_USBTMC: "USBTMC (VISA)",
    USB_IFACE_CDC: "虚拟串口 (COM)",
}

USB_IFACE_TOOLTIP = (
    "仪器 USB 口有两种接法：\n"
    "• USBTMC —— Windows 识别为「USB 测试与测量设备(IVI)」，需 VISA 后端\n"
    "• 虚拟串口 —— Windows 识别为「USB 串口设备 (COMx)」，用 pyserial 直连\n"
    "若下拉框里找不到你的仪器，多半是选错了这一项，可切换试试。"
)

# ==========================================
# 串口波特率
# ==========================================
SERIAL_BAUDRATES = (9600, 19200, 38400, 57600, 115200)
DEFAULT_SERIAL_BAUDRATE = 9600

# ==========================================
# 默认通道参数
# ==========================================
DEFAULT_CHANNELS_CONFIG = [
    {"id": 0, "name": "P1传感器", "start_v": 0.0, "stop_v": 10.0, "step_v": 1.0, "tol_mv": 10.0, "curr_limit": 0.05, "parse_key": "AI1"},
    {"id": 1, "name": "P2传感器", "start_v": 0.0, "stop_v": 10.0, "step_v": 1.0, "tol_mv": 10.0, "curr_limit": 0.05, "parse_key": "AI2"},
    {"id": 2, "name": "阀门开度", "start_v": 0.0, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 5.0,  "curr_limit": 0.05, "parse_key": "AI3"},
    {"id": 3, "name": "速率设定", "start_v": 0.0, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 5.0,  "curr_limit": 0.05, "parse_key": "AI4"},
    {"id": 4, "name": "压力设定", "start_v": 0.0, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 5.0,  "curr_limit": 0.05, "parse_key": "AI5"},
]
