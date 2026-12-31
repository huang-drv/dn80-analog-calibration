"""
仪器通信诊断工具。

用于回答「明明连接成功了，为什么一跑测试就报 VI_ERROR_TMO」这类问题：
逐环节独立探测，把「连接成功」和「业务指令可用」区分开，
并给出可直接照做的排查建议。

本模块不依赖 PySide6。
"""
from __future__ import annotations

import time

from .constants import MODE_USB, USB_IFACE_CDC, USB_IFACE_USBTMC
from .transport import (
    PYVISA_AVAILABLE, PYSERIAL_AVAILABLE,
    ScpiSocketClient, ScpiSerialClient, ScpiVisaClient,
    available_visa_backends, describe_serial_port, list_serial_ports,
    list_visa_resources,
)

# 各仪器建议的读超时（秒）。DMM7510 自动量程 + 1NPLC 时读数很慢，
# 默认 5s 远远不够，这是 VI_ERROR_TMO 最常见的根因。
DMM_TIMEOUT_S = 20.0
PSU_TIMEOUT_S = 10.0


def _now() -> float:
    return time.perf_counter()


class DiagStep:
    """一个诊断步骤的结果"""

    def __init__(self, name: str, ok: bool, detail: str = "", elapsed_ms: int = 0):
        self.name = name
        self.ok = ok
        self.detail = detail
        self.elapsed_ms = elapsed_ms

    def as_line(self) -> str:
        mark = "OK  " if self.ok else "FAIL"
        t = f"{self.elapsed_ms}ms"
        return f"[{mark}] {self.name:<28} {t:>8}  {self.detail}"


def probe_instrument(mode: str, addr: str, kind: str = "psu",
                    usb_iface: str = USB_IFACE_USBTMC,
                    baudrate: int | None = None) -> list[DiagStep]:
    """
    对单台仪器做逐环节探测。

    kind: "psu" (2280S 电源) / "dmm" (DMM7510 万用表)

    返回 DiagStep 列表，每步含名称/成败/细节/耗时。
    """
    steps: list[DiagStep] = []

    # --- 步骤 0：环境检查 ---
    if mode == MODE_USB and usb_iface == USB_IFACE_CDC:
        ok = PYSERIAL_AVAILABLE
        steps.append(DiagStep(
            "0. pyserial 可用", ok,
            "" if ok else "未安装 pyserial：pip install pyserial"))
    elif mode == MODE_USB:
        backends = available_visa_backends()
        ok = bool(backends)
        steps.append(DiagStep(
            "0. VISA 后端可用", ok,
            f"可用后端：{backends}" if ok else
            "没有可用 VISA 后端（装 NI-VISA Runtime 或 pip install pyvisa-py pyusb）"))

    # --- 步骤 1：资源可见性 ---
    if mode == MODE_USB and usb_iface == USB_IFACE_USBTMC:
        resources = list_visa_resources()
        found = any(r.upper() == addr.upper() for r in resources)
        steps.append(DiagStep(
            "1. 资源可见", found,
            f"目标 {addr} | 全部资源: {resources}"))

    # --- 步骤 2：打开会话 ---
    client = None
    t0 = _now()
    try:
        if mode == MODE_USB and usb_iface == USB_IFACE_CDC:
            port = addr.upper()
            if port.startswith("ASRL"):
                port = f"COM{int(addr[4:].split('::')[0])}"
            desc = describe_serial_port(port)
            client = ScpiSerialClient(port, baudrate=baudrate or 9600, timeout=8.0)
            client.connect()
            detail = f"{port}  {desc}" if desc else port
        elif mode == MODE_USB:
            client = ScpiVisaClient(addr, timeout=8.0)
            client.connect()
            detail = client.describe()
        else:
            client = ScpiSocketClient(*_split_lan(addr), timeout=8.0)
            client.connect()
            detail = client.describe()
        steps.append(DiagStep("2. 打开会话", True, detail, int((_now() - t0) * 1000)))
    except Exception as e:
        steps.append(DiagStep("2. 打开会话", False, f"{type(e).__name__}: {e}",
                               int((_now() - t0) * 1000)))
        return steps

    # --- 步骤 3：*IDN? 身份查询 ---
    t0 = _now()
    try:
        idn = client.query("*IDN?")
        steps.append(DiagStep("3. *IDN? 身份查询", True, idn,
                               int((_now() - t0) * 1000)))
    except Exception as e:
        steps.append(DiagStep("3. *IDN? 身份查询", False,
                               f"{type(e).__name__}: {e}", int((_now() - t0) * 1000)))

    # --- 步骤 4：写指令（仅电源）---
    if kind == "psu":
        t0 = _now()
        try:
            client.write(":OUTP OFF")
            steps.append(DiagStep("4. 写 :OUTP OFF", True, "写指令正常",
                                   int((_now() - t0) * 1000)))
        except Exception as e:
            steps.append(DiagStep("4. 写 :OUTP OFF", False, f"{type(e).__name__}: {e}",
                                   int((_now() - t0) * 1000)))

    # --- 步骤 5：读电压（真实读数耗时测试，最容易超时的一步）---
    t0 = _now()
    try:
        if kind == "dmm":
            # 先清错误队列，避免历史错误让 :READ? 的返回对不上
            try:
                client.write("*CLS")
            except Exception:
                pass
            client.write(':SENS:FUNC "VOLT:DC"')
            # ⚠️ DMM7510 的 DCV 合法量程只有 100mV/1V/10V/100V/1000V，
            #    诊断也统一用 10V 量程（与正式流程保持一致）
            client.write(":SENS:VOLT:RANG 10")
            client.write(":SENS:VOLT:NPLC 1")
            val = client.query(":READ?")
            elapsed = int((_now() - t0) * 1000)
            # 顺手把仪器错误队列读一下：出问题时能直接看到错误码
            err_note = ""
            try:
                err = client.query(":SYST:ERR?")
                if err and not err.strip().startswith("0,"):
                    err_note = f" | 仪器错误：{err.strip()}"
            except Exception:
                pass
            steps.append(DiagStep("5. 读电压 :READ?", True,
                                   f"{val}  (耗时 {elapsed}ms){err_note}", elapsed))
        else:
            resp = client.query(":SOUR:VOLT?")
            elapsed = int((_now() - t0) * 1000)
            steps.append(DiagStep("5. 读电压设定", True,
                                   f"{resp}  (耗时 {elapsed}ms)", elapsed))
    except Exception as e:
        elapsed = int((_now() - t0) * 1000)
        steps.append(DiagStep("5. 读电压 :READ?", False,
                               f"{type(e).__name__}: {e}", elapsed))

    try:
        client.close()
    except Exception:
        pass
    return steps


def _split_lan(addr: str) -> tuple[str, int]:
    from .transport import parse_ip_port
    return parse_ip_port(addr, 5025)


def diagnose_all(psu_mode: str, psu_addr: str, dmm_mode: str, dmm_addr: str,
                  psu_usb_iface: str = USB_IFACE_USBTMC,
                  dmm_usb_iface: str = USB_IFACE_USBTMC,
                  psu_baud: int | None = None,
                  dmm_baud: int | None = None) -> dict:
    """
    对两台仪器做完整诊断，返回结构化结果。
    """
    report = {
        "psu": {
            "steps": probe_instrument(psu_mode, psu_addr, "psu",
                                      psu_usb_iface, psu_baud),
        },
        "dmm": {
            "steps": probe_instrument(dmm_mode, dmm_addr, "dmm",
                                      dmm_usb_iface, dmm_baud),
        },
        "env": {
            "visa": PYVISA_AVAILABLE,
            "pyserial": PYSERIAL_AVAILABLE,
            "visa_backends": available_visa_backends(),
            "visa_resources": list_visa_resources(),
            "serial_ports": list_serial_ports(),
        },
    }
    return report


def format_diagnosis(report: dict) -> str:
    """把诊断结果格式化成可直接显示的中文文本"""
    lines = []
    env = report.get("env", {})
    lines.append("── 环境 ──────────────────────────────")
    lines.append(f"  PyVISA      : {'可用' if env.get('visa') else '不可用'}")
    lines.append(f"  pyserial    : {'可用' if env.get('pyserial') else '不可用'}")
    lines.append(f"  VISA 后端   : {env.get('visa_backends') or '（无）'}")
    lines.append(f"  VISA 资源   : {env.get('visa_resources') or '（无）'}")
    lines.append(f"  串口列表    : {env.get('serial_ports') or '（无）'}")

    for key, title in (("psu", "电源 2280S"), ("dmm", "万用表 DMM7510")):
        lines.append("")
        lines.append(f"── {title} ─────────────────────────")
        for st in report.get(key, {}).get("steps", []):
            lines.append("  " + st.as_line())

    lines.append("")
    lines.append("── 结论提示 ─────────────────────────")
    for line in _conclusion(report):
        lines.append("  " + line)
    return "\n".join(lines)


def _conclusion(report: dict) -> list[str]:
    """根据诊断结果给出可操作的建议"""
    tips = []
    psu_steps = report.get("psu", {}).get("steps", [])
    dmm_steps = report.get("dmm", {}).get("steps", [])

    for key, steps, label in (("psu", psu_steps, "电源"), ("dmm", dmm_steps, "万用表")):
        if not steps:
            continue
        if steps[0].ok and not steps[0].detail:
            continue
        idn_step = next((s for s in steps if s.name.startswith("3.")), None)
        read_step = next((s for s in steps if s.name.startswith("5.")), None)

        if idn_step and not idn_step.ok:
            tips.append(
                f"{label}：*IDN? 无响应。会话能打开但仪器不回话，"
                "通常是仪器仍在跑上一次的命令、或被其它软件（KickStart）占用。"
                "试试给仪器前面板按一下 Reset。"
            )
        elif read_step and not read_step.ok:
            tips.append(
                f"{label}：身份查询正常但读数超时 —— 这正是 VI_ERROR_TMO 的根因。"
                "程序已自动把读超时放宽到 20s；若仍超时，说明该指令在 USBTMC 下不支持，"
                "可改用 LAN 方式。"
            )

    env = report.get("env", {})
    if env.get("pyserial") and not env.get("visa"):
        tips.append("当前没有可用 VISA 后端，但 pyserial 可用 —— "
                    "把 USB 接口类型切成「虚拟串口 (COM)」即可直接工作。")
    if not env.get("serial_ports") and not env.get("visa_resources"):
        tips.append("既没找到串口也没找到 VISA 资源：检查 USB 线是否为数据线、"
                    "设备管理器是否出现 IVI 设备、是否被 Zadig 换成 WinUSB。")
    if not tips:
        tips.append("全部环节通过 —— 通信链路本身没问题。")
    return tips
