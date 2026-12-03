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
# 默认通道参数
# ==========================================
DEFAULT_CHANNELS_CONFIG = [
    {"id": 0, "name": "P1传感器", "start_v": 0.0, "stop_v": 10.0, "step_v": 1.0, "tol_mv": 10.0, "curr_limit": 0.05, "parse_key": "AI1"},
    {"id": 1, "name": "P2传感器", "start_v": 0.0, "stop_v": 10.0, "step_v": 1.0, "tol_mv": 10.0, "curr_limit": 0.05, "parse_key": "AI2"},
    {"id": 2, "name": "阀门开度", "start_v": 0.0, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 5.0,  "curr_limit": 0.05, "parse_key": "AI3"},
    {"id": 3, "name": "速率设定", "start_v": 0.0, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 5.0,  "curr_limit": 0.05, "parse_key": "AI4"},
    {"id": 4, "name": "压力设定", "start_v": 0.0, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 5.0,  "curr_limit": 0.05, "parse_key": "AI5"},
]
