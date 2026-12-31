"""
SCPI 传输层。

支持三种物理链路：LAN(TCP Raw) / USB(USBTMC via VISA 或 USB虚拟串口) / RS-232(Serial)。
所有传输层只暴露统一的 connect/write/query/close 接口，
切换物理链路不影响上层的 SCPI 指令。

USB 通信有两条完全不同的路径：
    1. USBTMC —— 仪器实现 USBTMC 协议类，Windows 枚举为 IVI 设备，
       需要 VISA 后端（NI-VISA Runtime 或 pyvisa-py + WinUSB）。
    2. 虚拟串口(CDC) —— 仪器把 USB 口枚举成 COM 口，用 pyserial 直连，
       完全不需要 VISA。

VISA 后端优先使用 NI-VISA Runtime；未安装时自动回退到纯 Python 后端
pyvisa-py（配合 pyusb + WinUSB），无需任何 NI 驱动即可使用 USBTMC。

本模块不依赖 PySide6，可脱离 GUI 单独使用与测试。
"""
from __future__ import annotations

import socket
import threading
import time
import warnings

from .constants import (
    DEFAULT_INSTRUMENT_MODE, DEFAULT_SERIAL_BAUDRATE, MODE_LAN, MODE_SERIAL,
    MODE_USB, USB_IFACE_CDC, USB_IFACE_USBTMC, USBTMC_PREFIXES,
)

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

# pyserial：USB 虚拟串口 / RS-232 直连
try:
    import serial
    import serial.tools.list_ports

    PYSERIAL_AVAILABLE = True
    PYSERIAL_ERR = ""
except Exception as _e:  # pragma: no cover
    serial = None
    PYSERIAL_AVAILABLE = False
    PYSERIAL_ERR = str(_e)


# ==========================================
# VISA 后端管理
# ==========================================
def _new_resource_manager(prefer: str | None = None):
    """
    创建 ResourceManager，按优先级尝试后端。

      prefer:
        "NI-VISA"   —— 只用 NI-VISA Runtime
        "pyvisa-py" —— 只用 pyvisa-py
        None        —— 默认：先 NI-VISA，失败再回退 pyvisa-py

    返回 (rm, backend_name)；全部不可用时抛异常。
    """
    if not PYVISA_AVAILABLE:
        raise ConnectionError(
            "PyVISA 不可用，无法进行 USB / 串口通信。\n"
            "请执行：pip install pyvisa pyvisa-py pyusb"
        )

    errors = []

    def _try_ni():
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            rm = pyvisa.ResourceManager()
        return rm, _backend_name(rm)

    def _try_py():
        if not PYVISA_PY_AVAILABLE:
            raise ConnectionError("pyvisa-py 未安装（pip install pyvisa-py pyusb）")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            rm = pyvisa.ResourceManager("@py")
        return rm, _backend_name(rm)

    order = []
    if prefer == "NI-VISA":
        order = [_try_ni]
    elif prefer == "pyvisa-py":
        order = [_try_py]
    else:
        order = [_try_ni, _try_py]

    for fn in order:
        try:
            return fn()
        except Exception as e:
            errors.append(f"{fn.__name__}: {e}")

    raise ConnectionError(
        "没有可用的 VISA 后端。\n"
        + "\n".join(errors)
        + "\n\n解决方案（任选其一）：\n"
        "1. 安装 NI-VISA Runtime: https://www.ni.com/downloads\n"
        "2. 或安装纯 Python 后端: pip install pyvisa-py pyusb\n"
        "3. 或在界面上把 USB 接口类型改成「虚拟串口 (COM)」，用 pyserial 直连"
    )


def _backend_name(rm) -> str:
    """识别实际使用的 VISA 后端名称（NI-VISA 或 pyvisa-py）"""
    visalib = str(getattr(rm, "visalib", "") or "")
    low = visalib.lower()
    if "visa library at py" in low or "pyvisa_py" in low or low.strip() == "py":
        return "pyvisa-py"
    return "NI-VISA"


def available_visa_backends() -> list[str]:
    """列出当前可用的 VISA 后端名称（供界面显示）"""
    out = []
    for name, checker in (("NI-VISA", "ni"), ("pyvisa-py", "py")):
        try:
            rm, backend = _new_resource_manager(name)
            try:
                out.append(backend)
            finally:
                try:
                    rm.close()
                except Exception:
                    pass
        except Exception:
            continue
    return out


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

    def drain(self):
        """
        丢弃接收缓冲区里的残留数据（可选实现）。

        用途：仪器一次返回多行时，多出来的行会滞留到下一次 query()，
        被误当成那条命令的应答 —— 表现为"万用表莫名其妙报 -113 / -102"。
        """
        return None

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

    def _read_line(self) -> str:
        """
        读一行（以 \\n 结尾），带超时保护。

        ⚠️ 为什么要单独抽出来：
           仪器可能在一次应答里返回【多行】（例如 SCPI 错误信息
           和正常的测量值混在一起）。原来的实现只读到第一个 \\n 就返回，
           多出来的行会滞留在 socket 缓冲区里，
           下一次 query() 读到的就是【上一条命令的残留应答】——
           表现出来就是「万用表莫名其妙报 -113 / -102」。
           所以这里必须把缓冲区里的一行行都读干净。
        """
        chunks: list[bytes] = []
        deadline = time.perf_counter() + self.timeout
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            self.sock.settimeout(remaining)
            try:
                data = self.sock.recv(1024)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
            if b"\n" in data:
                break
        raw = b"".join(chunks)
        return raw.decode("ascii", errors="ignore").strip()

    def query(self, cmd: str) -> str:
        self.write(cmd)
        first = self._read_line()
        # ⚠️ 把后续残留行读干净（仪器一次返回多行时会把后面的行留在缓冲区）
        while True:
            self.sock.settimeout(0.05)   # 极短超时，只为探测有没有残留
            try:
                extra = self.sock.recv(1024)
            except (socket.timeout, OSError):
                break
            if not extra:
                break
            if b"\n" in extra:
                # 还有残留，但已经拿到一整行 —— 继续排空
                continue
            # 半行：不可能（仪器应答都以 \n 结尾），保险起见丢弃
            break
        return first

    def drain(self):
        """
        丢弃接收缓冲区里的所有残留数据。

        用途：仪器报错后重连/重试之前调用，
        避免上一次的残留应答被下一次 query() 误读。
        """
        if not self.sock:
            return
        try:
            self.sock.settimeout(0.05)
            while True:
                data = self.sock.recv(4096)
                if not data:
                    break
        except (socket.timeout, OSError):
            pass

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
        self._rm = None
        self.inst = None
        self.backend = "-"
        # 读超时是 DMM 慢读的主要元凶。
        # PyVISA 的 timeout 属性同时作用于读和写，这里取二者较大值，
        # 避免 :READ? 在自动量程切换较慢时被判定为超时。
        self.read_timeout_ms = max(self.timeout_ms, 15000)

    def connect(self):
        if not PYVISA_AVAILABLE:
            raise ConnectionError(
                f"PyVISA 不可用，无法使用 USB 通信：{PYVISA_ERR}\n"
                "请执行：pip install pyvisa pyvisa-py pyusb"
            )
        self.close()
        rm, backend = _new_resource_manager()
        self._rm = rm
        self.backend = backend

        # 1) 直接精确打开（不再每次连接前无条件调 rm.list_resources()，避免 NI-VISA 扫描卡死）
        res = self.resource
        try:
            self.inst = rm.open_resource(res)
        except Exception as e:
            # 2) 打开失败再做带超时的前缀模糊匹配（如只填到 "USB0::0x05E6::0x7510"）
            all_resources = list_visa_resources(timeout=3.0)
            matched = None
            if res:
                for cand in all_resources:
                    if cand.upper().startswith(res.upper()):
                        matched = cand
                        break
            if not matched:
                self.close()
                raise ConnectionError(
                    f"未找到 VISA 资源 '{self.resource}'。\n"
                    f"当前可用资源：{all_resources}\n"
                    f"打开失败原因：{e}\n"
                    "请用「⟳ 刷新」按钮自动选择正确的资源名。"
                )
            self.inst = rm.open_resource(matched)
            self.resource = matched

        self.inst.timeout = self.read_timeout_ms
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
        # 注意：PyVISA 的 query() 不接受 timeout 关键字参数，
        # 读超时统一由 self.inst.timeout 控制（在 connect() 里设置）。
        return self.inst.query(cmd.strip()).strip()

    def drain(self):
        """
        丢弃接收缓冲区里的残留数据。

        ⚠️ 仪器一次返回多行时（SCPI 错误信息 + 正常应答混在一起），
           多出来的行会滞留到下一次 query()，被误当成那条命令的应答。
           报 -113 / -102 这类"莫名其妙的错误"时，先 drain() 再重试。
        """
        if self.inst is None:
            return
        try:
            # PyVISA flush 需要整数常量 VI_READ_BUF_DISCARD (64)，不能传字符串
            mask = getattr(pyvisa.constants, "VI_READ_BUF_DISCARD", 64)
            self.inst.flush(mask)
        except Exception:
            pass

    def close(self):
        if self.inst is not None:
            try:
                self.inst.close()
            except Exception:
                pass
            self.inst = None
        if self._rm is not None:
            try:
                self._rm.close()
            except Exception:
                pass
            self._rm = None

    def describe(self) -> str:
        return f"USB/VISA[{self.backend}] {self.resource}"


class ScpiSerialClient(ScpiClientBase):
    """
    纯 pyserial SCPI 客户端。

    用于两种场景：
      1. RS-232 真实串口（COMx）
      2. USB 虚拟串口（CDC，仪器把 USB 口枚举成 COM 口）

    与 VISA 无关，因此 pyvisa 出问题也照样能用。
    """

    transport_name = "SERIAL"

    def __init__(self, port: str, baudrate: int = DEFAULT_SERIAL_BAUDRATE, timeout: float = 5.0):
        self.port = str(port).strip()
        self.baudrate = int(baudrate)
        self.timeout = timeout
        self.ser = None

    def connect(self):
        if not PYSERIAL_AVAILABLE:
            raise ConnectionError(
                f"pyserial 不可用，无法使用串口 / USB 虚拟串口：{PYSERIAL_ERR}\n"
                "请执行：pip install pyserial"
            )
        self.close()
        self.ser = serial.Serial(
            port=self.port,
            baudrate=self.baudrate,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=self.timeout,
            write_timeout=self.timeout,
        )
        # 打开后清空可能残留的乱码/上一次会话的残留数据
        try:
            self.ser.reset_input_buffer()
            self.ser.reset_output_buffer()
        except Exception:
            pass

    def write(self, cmd: str):
        if self.ser is None:
            raise ConnectionError(f"串口 {self.port} 未连接")
        self.ser.write((cmd.strip() + "\n").encode("ascii"))

    def query(self, cmd: str) -> str:
        if self.ser is None:
            raise ConnectionError(f"串口 {self.port} 未连接")
        self.write(cmd)
        deadline = time.perf_counter() + self.timeout
        chunks = []
        while time.perf_counter() < deadline:
            data = self.ser.readline()
            if data:
                chunks.append(data)
                if data.endswith(b"\n"):
                    break
            else:
                # readline 超时返回空
                break
        if not chunks:
            raise TimeoutError(
                f"串口 {self.port} 读取超时（{self.timeout}s）。\n"
                "可能是：波特率不匹配、仪器未响应 SCPI、或该口不是仪器端口。"
            )
        return b"".join(chunks).decode("ascii", errors="ignore").strip()

    def drain(self):
        """
        丢弃接收缓冲区里的残留数据。

        ⚠️ 仪器一次返回多行时（SCPI 错误信息 + 正常应答混在一起），
           多出来的行会滞留到下一次 query()，被误当成那条命令的应答。
        """
        if self.ser is None:
            return
        try:
            self.ser.reset_input_buffer()
        except Exception:
            pass

    def close(self):
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None

    def describe(self) -> str:
        return f"串口 {self.port}@{self.baudrate}"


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


def list_visa_resources(timeout: float = 3.0) -> list[str]:
    """
    枚举当前 VISA 可见资源（USB 仪器 / 串口 / 网口）。

    ⚠️ 放到守护线程里并加超时保护：
       系统死机/USB 异常后 NI-VISA 的 list_resources() 可能在底层 DLL 永久卡死，
       如果不加超时，主程序启动或点刷新时会直接假死打不开窗口。
    """
    if not PYVISA_AVAILABLE:
        return []
    result: list[list[str]] = []

    def _scan():
        try:
            rm, _ = _new_resource_manager()
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                res = list(rm.list_resources())
            try:
                rm.close()
            except Exception:
                pass
            result.append(res)
        except Exception:
            result.append([])

    th = threading.Thread(target=_scan, name="visa-scan", daemon=True)
    th.start()
    th.join(timeout=timeout)
    if th.is_alive():
        return []
    return result[0] if result else []


def list_serial_ports() -> list[str]:
    """
    枚举物理串口（含 USB 虚拟串口）。
    优先用 pyserial 直接枚举（不依赖 VISA），再补充 VISA 看到的 ASRL。
    """
    ports: list[str] = []
    seen = set()

    if PYSERIAL_AVAILABLE:
        try:
            for p in serial.tools.list_ports.comports():
                if p.device and p.device not in seen:
                    seen.add(p.device)
                    ports.append(p.device)
            return ports
        except Exception:
            pass

    for r in list_visa_resources():
        if r.upper().startswith("ASRL"):
            # ASRL5::INSTR -> COM5
            try:
                idx = int(r[4:].split("::")[0])
                name = f"COM{idx}"
            except Exception:
                name = r
            if name not in seen:
                seen.add(name)
                ports.append(name)
    return ports


def describe_serial_port(port: str) -> str:
    """给串口加一段人类可读的描述（VID/PID/产品名），便于分辨 USB 虚拟串口"""
    if not PYSERIAL_AVAILABLE:
        return ""
    try:
        for p in serial.tools.list_ports.comports():
            if p.device == port:
                bits = []
                if p.vid is not None:
                    bits.append(f"VID {p.vid:04X}")
                if p.pid is not None:
                    bits.append(f"PID {p.pid:04X}")
                if p.manufacturer:
                    bits.append(p.manufacturer)
                if p.description:
                    bits.append(p.description)
                return " / ".join(bits)
    except Exception:
        pass
    return ""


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


def guess_usb_serial_port(model_keyword: str) -> str | None:
    """
    在 USB 虚拟串口里按型号关键字猜端口。
    关键字可以是 '2280'、'DMM7510'，与 VID/PID 或产品描述做模糊比对。
    """
    ports = list_serial_ports()
    if not ports:
        return None

    kw = (model_keyword or "").upper().strip()
    if not kw:
        return ports[0] if len(ports) == 1 else None

    digits = "".join(ch for ch in kw if ch.isdigit())
    if not PYSERIAL_AVAILABLE:
        return ports[0] if len(ports) == 1 else None

    for p in serial.tools.list_ports.comports():
        haystack = " ".join(filter(None, [
            f"{p.vid:04X}" if p.vid is not None else "",
            f"{p.pid:04X}" if p.pid is not None else "",
            (p.manufacturer or ""),
            (p.description or ""),
            (p.product or ""),
        ])).upper()
        if digits and digits in haystack:
            return p.device
        if kw in haystack:
            return p.device

    return ports[0] if len(ports) == 1 else None


def create_instrument_client(mode: str, addr: str, timeout: float = 3.0,
                            usb_iface: str = USB_IFACE_USBTMC,
                            baudrate: int | None = None) -> ScpiClientBase:
    """
    根据 mode 与 addr 创建对应的 SCPI 传输层实例。

    mode:
      - "LAN"    : addr 形如 "192.168.1.102:5025"
      - "USB"    : addr 形如 "USB0::0x05E6::0x2280::4344351::INSTR"
                   （也可只填 '2280' 之类的型号关键字，程序会自动匹配）
                   usb_iface="CDC" 时 addr 形如 "COM7"，走 pyserial 直连
      - "SERIAL" : addr 形如 "COM5" 或 "ASRL5::INSTR"
    """
    mode = (mode or DEFAULT_INSTRUMENT_MODE).upper()
    addr = (addr or "").strip()

    if not addr:
        raise ConnectionError(f"通信方式 [{mode}] 下的地址为空，请先在界面上填写地址。")

    if mode == MODE_LAN:
        ip, port = parse_ip_port(addr, 5025)
        return ScpiSocketClient(ip, port, timeout=timeout)

    if mode == MODE_USB:
        if usb_iface == USB_IFACE_CDC:
            # USB 虚拟串口：走 pyserial，不经过 VISA
            port_name = addr
            if port_name.upper().startswith("ASRL"):
                try:
                    port_name = f"COM{int(port_name[4:].split('::')[0])}"
                except Exception:
                    pass
            if not port_name.upper().startswith("COM"):
                raise ConnectionError(
                    f"USB 虚拟串口地址无效：{addr}（应为 COMx）\n"
                    "请在「接口类型」中选择「虚拟串口 (COM)」并从下拉框选择端口。"
                )
            return ScpiSerialClient(port_name, baudrate=baudrate or DEFAULT_SERIAL_BAUDRATE,
                                   timeout=max(timeout, 5.0))

        # --- USBTMC：走 VISA ---
        if not is_usbtmc_resource(addr):
            # 地址不是合法 USBTMC 资源名，当作型号关键字去自动匹配
            guessed = guess_usb_resource(addr)
            if not guessed:
                raise ConnectionError(
                    f"无法自动匹配 USB 资源 '{addr}'。\n"
                    f"当前可用资源：{list_visa_resources()}\n"
                    "若仪器被识别为「USB 串口设备」，请把接口类型改成「虚拟串口 (COM)」。"
                )
            addr = guessed
        return ScpiVisaClient(addr, timeout=timeout)

    if mode == MODE_SERIAL:
        if addr.upper().startswith("ASRL"):
            # ASRL 资源走 VISA
            return ScpiVisaClient(addr, timeout=timeout,
                                  baudrate=baudrate or DEFAULT_SERIAL_BAUDRATE)
        # COMx 走 pyserial（不依赖 VISA）
        if addr.upper().startswith("COM"):
            return ScpiSerialClient(addr, baudrate=baudrate or DEFAULT_SERIAL_BAUDRATE,
                                   timeout=max(timeout, 5.0))
        raise ConnectionError(f"串口地址无效：{addr}（应为 COMx 或 ASRLx::INSTR）")

    raise ValueError(f"未知的通信方式：{mode}")
