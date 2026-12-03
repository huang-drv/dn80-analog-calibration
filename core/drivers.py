"""Keithley 仪器驱动（2280S 程控电源 / DMM7510 七位半万用表）。"""
from __future__ import annotations

from .transport import ScpiClientBase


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
