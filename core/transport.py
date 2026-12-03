"""
SCPI 传输层。

支持三种物理链路：LAN(TCP Raw) / USB(USBTMC via VISA) / RS-232(Serial)。
所有传输层只暴露统一的 connect/write/query/close 接口，
切换物理链路不影响上层的 SCPI 指令。

USB 通信优先使用 NI-VISA Runtime；未安装时自动回退到纯 Python 后端
pyvisa-py（配合 pyusb + WinUSB），无需任何 NI 驱动即可使用 USBTMC。

本模块不依赖 PySide6，可脱离 GUI 单独使用与测试。
"""
from __future__ import annotations

import socket
import warnings

from .constants import USBTMC_PREFIXES

# PyVISA（USB USBTMC / 串口 / GPIB 等 VISA 资源通信）
try:
    import pyvisa

    PYVISA_AVAILABLE = True
    PYVISA_ERR = ""
except Exception as _e:  # pragma: no cover
    pyvisa = None
    PYVISA_AVAILABLE = False
    PYVISA_ERR = str(_e)

# pyvisa-py：纯 Python 的 VISA 后端，不依赖 NI-VISA Runtime
try:
    import pyvisa_py  # noqa: F401

    PYVISA_PY_AVAILABLE = True
except Exception:  # pragma: no cover
    PYVISA_PY_AVAILABLE = False


def _new_resource_manager():
    """
    创建 ResourceManager，按优先级尝试后端：

      1. 默认后端（NI-VISA Runtime，若已安装）
      2. pyvisa-py（纯 Python 后端，免 NI 驱动）

    返回 (rm, backend_name)；全部不可用时抛异常。
    """
    if not PYVISA_AVAILABLE:
        raise ConnectionError(
            "PyVISA 不可用，无法进行 USB / 串口通信。\n"
            "请执行：pip install pyvisa pyvisa-py pyusb"
        )

    errors = []

    # 1) 优先 NI-VISA Runtime
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            rm = pyvisa.ResourceManager()
        return rm, _backend_name(rm)
    except Exception as e:
        errors.append(f"NI-VISA: {e}")

    # 2) 回退 pyvisa-py
    if PYVISA_PY_AVAILABLE:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                rm = pyvisa.ResourceManager("@py")
            return rm, _backend_name(rm)
        except Exception as e:
            errors.append(f"pyvisa-py: {e}")

    raise ConnectionError(
        "没有可用的 VISA 后端。\n"
        + "\n".join(errors)
        + "\n\n解决方案（任选其一）：\n"
        "1. 安装 NI-VISA Runtime: https://www.ni.com/downloads\n"
        "2. 或安装纯 Python 后端: pip install pyvisa-py pyusb"
    )


def _backend_name(rm) -> str:
    """识别实际使用的 VISA 后端名称（NI-VISA 或 pyvisa-py）"""
    visalib = str(getattr(rm, "visalib", "") or "")
    low = visalib.lower()
    if "visa library at py" in low or "pyvisa_py" in low or low.strip() == "py":
        return "pyvisa-py"
    return "NI-VISA"


def parse_ip_port(addr_str: str, default_port: int = 5025) -> tuple[str, int]:
    """把 "1.2.3.4:5025" 拆成 (ip, port)；未写端口时用默认值。"""
    addr_str = addr_str.strip()
    if ":" in addr_str:
        ip, port_s = addr_str.split(":", 1)
        return ip.strip(), int(port_s.strip())
    return addr_str, default_port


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
        self.backend = "-"

    def connect(self):
        if not PYVISA_AVAILABLE:
            raise ConnectionError(
                f"PyVISA 不可用，无法使用 USB 通信：{PYVISA_ERR}\n"
                "请执行：pip install pyvisa pyvisa-py pyusb"
            )
        self.close()
        rm, backend = _new_resource_manager()
        self.backend = backend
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
        return f"USB/VISA[{self.backend}] {self.resource}"


# ==========================================
# VISA 资源枚举与匹配
# ==========================================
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
        rm, _ = _new_resource_manager()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            res = list(rm.list_resources())
        try:
            rm.close()
        except Exception:
            pass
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
    from .constants import MODE_LAN, MODE_USB, MODE_SERIAL

    mode = (mode or MODE_LAN).upper()
    addr = (addr or "").strip()

    if not addr:
        raise ConnectionError(f"通信方式 [{mode}] 下的地址为空，请先在界面上填写地址。")

    if mode == MODE_LAN:
        ip, port = parse_ip_port(addr, 5025)
        return ScpiSocketClient(ip, port, timeout=timeout)

    if mode == MODE_USB:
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

    if mode == MODE_SERIAL:
        if not addr.upper().startswith("ASRL"):
            # 允许填 COMx
            if addr.upper().startswith("COM"):
                idx = addr[3:]
                addr = f"ASRL{idx}::INSTR"
            else:
                raise ConnectionError(f"串口地址无效：{addr}（应为 COMx 或 ASRLx::INSTR）")
        return ScpiVisaClient(addr, timeout=timeout, baudrate=9600)

    raise ValueError(f"未知的通信方式：{mode}")
