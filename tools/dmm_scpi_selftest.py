r"""
DMM7510 SCPI 命令序列自检（离线，不连真实仪器）。

【背景】
现场报 DMM7510 偶发 -102 "Syntax error"。
-102 是【仪器返回的】SCPI 标准错误码（IEEE 488.2），
不是 VISA 错误码 —— 最容易和 VI_ERROR_TMO 搞混。

本脚本用假仪器验证：
  1. init_dcv 发出的命令全部是 DMM7510 合法写法
  2. 量程用 10V（DCV 合法量程：100mV/1V/10V/100V/1000V）
     —— 传 60 会被静默落到 100V 量程，损失两位有效数字
  3. 初始化时先清错误队列
  4. 仪器返回错误字符串时，报错信息里带【仪器错误码 + 描述】
  5. read_error 能解析 "-102,\"Syntax error\"" 这类应答
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.drivers import KeithleyDMM7510Driver      # noqa: E402


class FakeDMM:
    """假万用表：记录收到的命令，按脚本返回应答"""

    def __init__(self, read_reply: str = "+9.99945E+00"):
        self.written: list[str] = []
        self.read_reply = read_reply
        self.error_queue: list[str] = []
        self.timeout = 3.0

    # ---- ScpiClientBase 接口 ----
    def connect(self):
        pass

    def write(self, cmd: str):
        self.written.append(cmd.strip())
        # 模拟仪器遇到不认识的东西就报错
        if "RANG 60" in cmd:
            self.error_queue.append('-102,"Syntax error"')

    def query(self, cmd: str) -> str:
        cmd = cmd.strip()
        self.written.append(cmd)
        if cmd == ":SYST:ERR?":
            if self.error_queue:
                return self.error_queue.pop(0)
            return '0,"No error"'
        if cmd == ":READ?":
            if self.error_queue:
                # 仪器出错时把错误塞在应答里（部分固件的行为）
                return self.error_queue[0]
            return self.read_reply
        return ""

    def close(self):
        pass

    def describe(self):
        return "FAKE-DMM"


def main():
    print("=== DMM7510 SCPI 命令自检 ===")

    # ---- 1. init_dcv 的命令序列 ----
    fake = FakeDMM()
    dmm = KeithleyDMM7510Driver(fake)
    dmm.clear_errors()
    dmm.init_dcv()

    print("[1] init_dcv 实际发出的命令：")
    for c in fake.written:
        print(f"    {c}")

    sent = [c for c in fake.written if c != "*CLS"]

    assert ':SENS:FUNC "VOLT:DC"' in sent, \
        "应发送 :SENS:FUNC \"VOLT:DC\"（手册要求带引号的字符串）"
    print("[OK] :SENS:FUNC \"VOLT:DC\" 写法正确（手册要求带引号）")

    # ---- 2. 量程必须是 10V，不是 60V ----
    assert ":SENS:VOLT:RANG 10" in sent, "量程应为 10V"
    assert ":SENS:VOLT:RANG 60" not in sent, \
        "量程不能是 60 —— DMM7510 的 DCV 没有 60V 量程，会静默落到 100V"
    print("[OK] 量程 = 10V（DMM7510 DCV 合法量程 100mV/1V/10V/100V/1000V）")

    # ---- 3. 自动归零命令 ----
    assert ":SENS:AZERO:OFF" in sent, \
        "自动归零命令应为 :SENS:AZERO:OFF（子命令要带冒号）"
    print("[OK] :SENS:AZERO:OFF 写法正确")

    # ---- 4. 初始化时清了错误队列 ----
    assert "*CLS" in fake.written, "初始化前应先 *CLS 清错误队列"
    assert ":SYST:ERR?" in fake.written, "应读一次 :SYST:ERR? 把队列读干净"
    print("[OK] 初始化前已清空仪器错误队列")

    # ---- 5. read_error 能解析错误应答 ----
    fake2 = FakeDMM()
    fake2.error_queue.append('-102,"Syntax error"')
    dmm2 = KeithleyDMM7510Driver(fake2)
    code, desc = dmm2.read_error()
    print(f"[5] read_error → code={code} desc={desc}")
    assert code == -102, f"应解析出 -102，实际 {code}"
    assert "Syntax" in desc, f"描述应为 Syntax error，实际 {desc!r}"
    print("[OK] :SYST:ERR? 解析正确（-102 = Syntax error）")

    # ---- 6. 读数遇到仪器错误 → 报错要带错误码和描述 ----
    fake3 = FakeDMM()
    fake3.error_queue.append('-102,"Syntax error"')
    dmm3 = KeithleyDMM7510Driver(fake3)
    try:
        dmm3.read_voltage()
        raise AssertionError("应该抛异常但没抛")
    except IOError as e:
        msg = str(e)
        print(f"[6] 捕获的异常：\n{msg}")
        assert "-102" in msg, "异常信息里必须包含仪器错误码"
        assert "Syntax error" in msg, "异常信息里必须包含错误描述"
        assert "100mV/1V/10V/100V/1000V" in msg, \
            "异常信息里应提示合法量程"
    print("[OK] 仪器错误会以「错误码 + 描述 + 排查建议」的形式报出")

    # ---- 7. 正常读数不受影响 ----
    fake4 = FakeDMM(read_reply="+9.99945E+00")
    dmm4 = KeithleyDMM7510Driver(fake4)
    v = dmm4.read_voltage()
    print(f"[7] 正常读数 = {v}")
    assert abs(v - 9.99945) < 1e-9, f"读数不对：{v}"
    print("[OK] 正常读数正确")

    print("\n=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
