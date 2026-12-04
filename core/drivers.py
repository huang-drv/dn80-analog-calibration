"""Keithley 仪器驱动（2280S 程控电源 / DMM7510 七位半万用表）。"""
from __future__ import annotations

from .transport import ScpiClientBase

# DMM7510 读电压的合理超时（秒）。
# 自动量程 + 1 NPLC 下，单次 :READ? 可能耗时 1~10s，
# 默认 5s 会直接触发 VI_ERROR_TMO，这里放宽到 20s。
DMM_READ_TIMEOUT_S = 20.0
PSU_READ_TIMEOUT_S = 10.0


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

    def read_voltage(self) -> float:
        """读回当前电压设定值"""
        resp = self.query(":SOUR:VOLT?")
        return float(resp.strip())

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
        """
        设置为直流电压测量模式。

        关键：把自动量程关掉、固定到 60V 量程。
        自动量程在每次读数前都会重新判定量程（可能做多次内部继电器切换），
        在 USBTMC 上会显著拉长响应时间，是 VI_ERROR_TMO 的常见诱因。
        固定量程后单次读数耗时稳定在 100~300ms。
        """
        self.write(':SENS:FUNC "VOLT:DC"')
        self.write(":SENS:VOLT:RANG 60")
        self.write(":SENS:VOLT:NPLC 1")
        # 关闭自动归零以外的非必要开销，保持读数速度
        self.write(":SENS:AZERO OFF")

    def read_voltage(self) -> float:
        """
        读一个电压值。

        DMM7510 返回的格式可能是：
          - 单一数值:      +1.2345E+00
          - 带统计量:      +1.2345E+00,+0.0000E+00,+12,...
        取第一项即可。
        """
        resp = self.query(":READ?")
        first_val = resp.split(",")[0].strip()
        if not first_val:
            raise ValueError(f"万用表返回空读数：{resp!r}")
        return float(first_val)
