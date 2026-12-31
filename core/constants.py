"""
全局常量与路径定义。

本模块不依赖任何第三方库，供 core / ui 各层安全导入。
"""
from __future__ import annotations

from pathlib import Path
import sys

# 项目根目录：
#   - 源码运行：本文件位于 <root>/core/constants.py → 取上两级
#   - 打包成 exe（PyInstaller）后：取 exe 所在目录，
#     这样 channels_config.json / TestReports 都落在 exe 旁边，用户可读写
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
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

# 两台仪器（电源 2280S / 万用表 DMM7510）的默认通信方式
DEFAULT_INSTRUMENT_MODE = MODE_USB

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
#       需用 pyserial 直接读写 COM 口，不需要任何 VISA
USB_IFACE_CDC = "CDC"

USB_IFACE_LABEL = {
    USB_IFACE_USBTMC: "USBTMC (VISA)",
    USB_IFACE_CDC: "虚拟串口 (COM)",
}

USB_IFACE_TOOLTIP = (
    "仪器 USB 口有两种接法：\n"
    "• USBTMC —— Windows 识别为「USB 测试与测量设备 (IVI)」，需 VISA 后端\n"
    "• 虚拟串口 —— Windows 识别为「USB 串口设备 (COMx)」，用 pyserial 直连\n"
    "若下拉框里找不到你的仪器，多半是选错了这一项，请切换试试。"
)

# ==========================================
# 串口波特率
# ==========================================
SERIAL_BAUDRATES = (9600, 19200, 38400, 57600, 115200)
DEFAULT_SERIAL_BAUDRATE = 9600

# ==========================================
# 默认通道参数
#
# 注意：start_v 默认从 0.01V 开始（不是 0V）。
# 原因：0V 点上板卡读数恒为 0，无法区分 "真值就是 0" 与 "通道没接线/断线"，
# 且 0V 点对线性度/增益拟合的贡献也无意义。
# 起始电压可通过「⚙️ 通道参数配置」对话框修改。
# ==========================================
DEFAULT_CHANNELS_CONFIG = [
    {"id": 0, "name": "P1传感器", "start_v": 0.01, "stop_v": 10.0, "step_v": 1.0, "tol_mv": 10.0, "curr_limit": 0.05, "parse_key": "P1"},
    {"id": 1, "name": "P2传感器", "start_v": 0.01, "stop_v": 10.0, "step_v": 1.0, "tol_mv": 10.0, "curr_limit": 0.05, "parse_key": "P2"},
    {"id": 2, "name": "压力设定", "start_v": 0.01, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 10.0,  "curr_limit": 0.05, "parse_key": "press_set"},
    {"id": 3, "name": "速率设定", "start_v": 0.01, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 10.0,  "curr_limit": 0.05, "parse_key": "rate_set"},
    {"id": 4, "name": "阀门开度", "start_v": 0.01, "stop_v": 5.0,  "step_v": 0.5, "tol_mv": 10.0,  "curr_limit": 0.05, "parse_key": "deg"},
]

# ==========================================
# 模拟量输出（AO）通道
#
# 与 AI 通道的差异：不在「采集什么」，而在「电路测试方式」——
#   AI 通道：电源 → 被测件「模拟量输入端」；万用表与网口探针打在输入端
#   AO 通道：电源 → 被测件「AO 设定/反馈输入端」；万用表与网口探针打在
#             「模拟量输出端子」，测的是被测件自己产生的输出电压
#
# 上位机流程完全相同（电源输出 → 延时判稳 → 读网口 → 万用表采集 → 对比），
# 网口字段复用板卡已有的 P1 / P2 / deg 三个槽位，因此采集层无需改动。
# 差异只体现在：配置分组、结果分组、界面分组、报告分组。
# ==========================================
DEFAULT_AO_CHANNELS_CONFIG = [
    {"id": 0, "name": "P1传感器输出", "start_v": 0.01, "stop_v": 10.0, "step_v": 0.1, "tol_mv": 100.0, "curr_limit": 0.05, "parse_key": "P1"},
    {"id": 1, "name": "P2传感输出",   "start_v": 0.01, "stop_v": 10.0, "step_v": 0.1, "tol_mv": 100.0, "curr_limit": 0.05, "parse_key": "P2"},
    {"id": 2, "name": "阀门位置输出", "start_v": 0.01, "stop_v": 5.0,  "step_v": 0.05, "tol_mv": 100.0, "curr_limit": 0.05, "parse_key": "deg"},
]

# 分组标识：模拟量输入 / 模拟量输出
GROUP_AI = "AI"
GROUP_AO = "AO"

GROUP_LABEL = {
    GROUP_AI: "模拟量输入 (AI)",
    GROUP_AO: "模拟量输出 (AO)",
}

# ==========================================
# 模拟量校准
#
# 校准是【精度测试之前】的一个可选前置步骤。
#
# ⚠️ 校准【只作用于 AI 组的 5 个通道】：
#    AO 组（模拟量输出 3 通道）不做精度校准：
#    AO 是被测件主动输出、被测件本身不参与参数标定，
#    校准对它没有意义，因此任何模式下 AO 都只做精度测试。
#
# 校准点默认取量程的 100% / 50% / 20%
#
# ⚠️ 校准点由【板卡】自己决定（板卡协议 §4.2：零点 + 满量程），
#    上位机不参与标定运算，所以这里不再有 K/D 拟合相关常量。
# ==========================================
# 校准所作用的分组：仅模拟量输入 (AI) 的 5 个通道
CAL_TARGET_GROUP = GROUP_AI

# ==========================================
# 测试模式（ui/calibration_ui.py 与 core/worker.py 共用）
#
#   MODE_PRECISION     → 只做精度测试
#   MODE_CALIBRATE     → 只做板卡校准（CALIB_START/POINT/ABORT）
#   MODE_CAL_THEN_PREC → 先板卡校准，完成后自动接着做精度测试
#
# ⚠️ 校准（板卡协议）只作用于 AI 组；AO 组任何模式都只做精度测试。
# ==========================================
MODE_PRECISION = "PREC"
MODE_CALIBRATE = "CAL"
MODE_CAL_THEN_PREC = "CALT"

MODE_LABELS = {
    MODE_PRECISION: "精度",
    MODE_CALIBRATE: "校准",
    MODE_CAL_THEN_PREC: "校+精",
}

# ==========================================
# 【已废弃】临时调试开关 DEBUG_CAL_ONLY
#
# 现在由「测试模式」统一调度（见 MODE_PRECISION / MODE_CALIBRATE /
# MODE_CAL_THEN_PREC）：
#   校准      → 只做板卡校准
#   校+精   → 先板卡校准，再做精度测试
# 所以不再需要这个开关，保留仅为兼容旧代码引用。
# ==========================================
DEBUG_CAL_ONLY = False

# ==========================================
# SCPI 标准错误码（IEEE 488.2 定义的负码，仪器自己返回的）
#
# ⚠️ 这些是【仪器错误码】，与 VISA 状态码完全不是一回事：
#     VISA 超时是 -1073807339 (VI_ERROR_TMO)，
#     仪器语法错误是 -102。
#   最容易搞混的就是 -102：它不是 VISA 错误，是仪器解析命令时报的错。
# ==========================================
SCPI_ERROR_TEXT = {
    -100: "Command error（命令错误）",
    -101: "Invalid character（非法字符）",
    -102: "Syntax error（语法错误）",
    -103: "Invalid separator（分隔符非法）",
    -104: "Data type error（数据类型错误）",
    -105: "GET not allowed",
    -108: "Parameter not allowed（参数不允许）",
    -109: "Missing parameter（缺少参数）",
    -110: "Command header error（命令报头错误）",
    -111: "Header separator error（报头分隔符错误）",
    -112: "Program mnemonic too long（助记符过长）",
    -113: "Undefined header（报头未定义：语法正确但本机不认这条命令）",
    -114: "Header suffix out of range",
    -221: "Settings conflict（设置冲突）",
    -222: "Data out of range（数据超范围）",
    -231: "Data corrupt or stale",
    -241: "Hardware missing",
    -310: "System error",
}

# 板卡二进制校准需采集的点位（板卡协议 §4.2：零点 + 满量程）
#   ("zero", 0.0)   → CAL_POINT_ZERO，期望电压 0V
#   ("full", fs)    → CAL_POINT_FULL，期望电压 = 该通道满量程
# 期望电压同时用于「实测电压与期望偏差 > 2%」的校验（板卡侧自行判定）。
BOARD_CAL_POINTS = ("zero", "full")

# 板卡校准应答的等待超时（秒）
# 设备需要采样 20+32 点并在满量程点写 EEPROM，这里给足余量。
BOARD_CAL_ACK_TIMEOUT_S = 8.0

# ==========================================
# 错误信息前缀（用于区分「哪种失败」）
#
# ⚠️ 校准失败【不是】通信错误！
#    校准失败时仪器通信是好的，只是板卡判定了「电压不符」。
#    用这个前缀让界面显示「校准失败」，而不是弹「仪器通信错误」。
# ==========================================
CALIB_FAIL = "[校准失败] "

# ==========================================
# 电源输出闭环整定（以万用表为准）
#
# 电源「设定电压」≠「实际输出电压」：电源自身精度 + 负载压降 + 温漂，
# 典型 设定 10.000V 实测 9.86V（差 140mV，远超 5mV 判定阈值）。
#
# 因此每个测试点都先用万用表整定电源，让【实测值】收敛到目标值，
# 再读板卡值算误差。
#
# ⚠️ 判定口径为【绝对误差 ±5mV】（不是百分比）：
#    目标 10V  → 9.995 ~ 10.005 都算达标
#    目标 0.5V → 0.495 ~ 0.505 都算达标
#    「可以大可以小」—— 万用表测到什么就算什么。
# ==========================================
# 允许的绝对误差（V）：±0.005V = ±5mV
TRIM_REL_TOL = 0.005

# 允许的绝对误差下限（V）：1mV（低于此为万用表自身噪声）
TRIM_ABS_TOL_V = 0.001

# 整定迭代次数上限 / 单次修正量上限（V）
TRIM_MAX_ITER = 6
TRIM_MAX_STEP_V = 1.0

# 是否在精度测试的每个点上做整定
TRIM_ON_PRECISION_POINTS = True

# 通道组 → 配置文件名
GROUP_CONFIG_FILE = {
    GROUP_AI: CONFIG_FILE,
    GROUP_AO: BASE_DIR / "ao_channels_config.json",
}

# 采集卡字段名 → 在报文中的下标（与 core/board.py 的解析顺序一致）
BOARD_FIELD_INDEX = {
    "P1": 0,
    "P2": 1,
    "press_set": 2,
    "rate_set": 3,
    "deg": 4,
}

# 采集卡默认地址
DEFAULT_BOARD_ADDR = "192.168.1.165:6200"


# ==========================================
# 电压范围显示格式化
# ==========================================
def format_v_range(start_v: float, stop_v: float) -> str:
    """
    把电压范围格式化成简洁的「0~10V」形式。

    规则：
      - 起止值都是整数时，去掉小数点显示（10 → "10"）
      - 存在小数时保留必要的小数位（0.5 → "0.5"）
      - 0 起始值统一显示为 "0"（实际扫描从 0.01V 起，界面按满量程 0 起显示）
    """
    def _v(x: float) -> str:
        f = float(x)
        if abs(f - round(f)) < 1e-9:
            return str(int(round(f)))
        return f"{f:.3f}".rstrip("0").rstrip(".")

    s = _v(start_v)
    # 起始值极小（默认 0.01V）时按 0 显示，界面上更符合满量程直觉
    if abs(float(start_v)) < 0.05:
        s = "0"
    return f"{s}~{_v(stop_v)}V"
