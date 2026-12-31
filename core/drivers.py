"""Keithley 仪器驱动（2280S 程控电源 / DMM7510 七位半万用表）。"""
from __future__ import annotations

from .constants import SCPI_ERROR_TEXT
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

    def configure_output(self, curr_limit: float):
        """
        只设置电压/限流，【不动输出开关】。

        ⚠️ 【不要】发 :SOUR:FUNC VOLT —— 2280S 手册里没有
           [:SOURce]:FUNCtion 这个命令（只有 :SENSe:FUNCtion，
           那是【测量】功能，不是源功能）。
           2280S 是固定功能的电压源，本来就不需要选源功能。
           发了这条仪器会回 -113 "Undefined header"。
        """
        # 先把电压归零，再设限流 —— 顺序很重要：
        # 这样即使仪器当前是 ON 且带着上一次的电压（比如上次异常退出
        # 留下的 10V），电压也一定是在【输出仍为 0V】的前提下被改掉的，
        # 不会在被测件上出现任何意外电压。
        self.write(":SOUR:VOLT 0.0")
        self.write(f":SOUR:CURR {curr_limit:.4f}")

    def init_output(self, curr_limit: float):
        """
        初始化输出：设定 0V 与限流 → 开启输出。

        ⚠️ 这里【没有】先发 ":OUTP OFF"。
           以前的写法是「关输出 → 设参数 → 开输出」，看起来更保险，
           但实际上多了一次输出关断/重启的跳变：

             · 跳变期间被测件输入端会掉到 0V 再冲上来，
               板卡采样点正好落在跳变里就会读到错误值；
             · 校准零点时更是把已经归零的输出又关一次，
               白白多一轮 ON/OFF 动作，看起来像「多此一举」。

           现在的做法：先把电压设成 0.0（这一步就消除了残留电压），
           再设限流，最后才 :OUTP ON —— 输出开启时电压已经是 0，
           不存在跳变，也不会给被测件施加意外电压。

        输出开关在整个流程里只动两次：连接时开一次、结束时关一次。
        """
        self.configure_output(curr_limit)
        self.write(":OUTP ON")

    def output_on_at(self, volt: float, curr_limit: float):
        """
        设定电压/限流后开启输出（先设值再开通）。

        与 init_output 的区别：init_output 把电压留在 0V
        （用作「先归零、再采零点」的起点）；
        这里是直接开通到指定电压，供调试面板手动使用。
        """
        self.write(f":SOUR:CURR {curr_limit:.4f}")
        self.write(f":SOUR:VOLT {volt:.5f}")
        self.write(":OUTP ON")

    def set_voltage(self, volt: float):
        self.write(f":SOUR:VOLT {volt:.5f}")

    def zero_voltage(self):
        """
        把输出电压归零，但【保持输出开启】。

        采集板卡零点时需要的是「一个低阻的 0V」，
        而不是「高阻的悬空」：
        输出关断时板卡输入端会浮空，容易拾取几十 mV 的寄生电压，
        零点基准就不干净了。开着输出给 0V 反而是更稳的零点基准。
        """
        self.write(":SOUR:VOLT 0.0")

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

    def init_dcv(self, full_scale_v: float = 10.0):
        """
        设置为直流电压测量模式。

        关键：把自动量程关掉、固定到【10 V 量程】。

        ⚠️ 量程必须按 DMM7510 的【合法 DCV 量程】选，不能随手写个数字。
            DMM7510 的 DCV 合法量程只有：
                100 mV / 1 V / 10 V / 100 V / 1000 V
            手册原文（§11 RANGe[:UPPer]）：
                "You can assign any real number using this command.
                 The instrument selects the closest fixed range that is large
                 enough to measure the entered number."
            —— 也就是说传 60 并不会报错，而是【静默落到 100 V 量程】。
            我们要测 0~10 V，落到 100 V 量程会损失两位有效数字，
            读数精度大幅变差（而且量程切换后要重新判稳）。

        固定量程还有一个好处：自动量程每次读数前都会重新判定量程
        （可能做多次内部继电器切换），在 USBTMC 上会显著拉长响应时间，
        是 VI_ERROR_TMO 的常见诱因。固定量程后单次读数耗时稳定在 100~300ms。
        """
        self.write(':SENS:FUNC "VOLT:DC"')
        self.write(":SENS:VOLT:RANG 10")
        self.write(":SENS:VOLT:NPLC 1")
        # 关闭自动归零以外的非必要开销，保持读数速度
        # ⚠️ 正确写法是 :SENS:AZERO:OFF（子命令要带冒号）
        self.write(":SENS:AZERO:OFF")
        # 自动量程关闭后，量程是固定的了
        #
        # ⚠️⚠️ 报头必须是 [:SENSe[1]]::RANGe:AUTO —— 手册 §11-82
        #    【没有 VOLTage 这一层】！写 :SENS:VOLT:RANG:AUTO 会被仪器
        #    当成未定义报头，直接回 -113 "Undefined header"。
        #    （本项目实测踩过这个坑：报头里多了 VOLT 段。）
        self.write(":SENS:RANG:AUTO OFF")

        # ⚠️ 把错误队列清干净。
        #    初始化过程中万一有命令不被接受（比如之前版本发过的
        #    :SENS:VOLT:RANG:AUTO），错误会留在仪器的队列里，
        #    之后每次 :SYST:ERR? 都会先读到那条【陈旧】的 -113，
        #    现场看到"莫名其妙一直报 -113"就是这么来的。
        self.clear_errors()

    def read_error(self) -> tuple[int, str]:
        """
        读一条仪器错误（:SYST:ERR?）。

        DMM7510 的错误码是【标准 IEEE 488.2 SCPI 错误码】：
            -100 Command error        命令错误（不认识这个命令）
            -102 Syntax error         语法错误
            -103 Invalid separator    分隔符非法
            -109 Missing parameter    缺参数
            -113 Undefined header     报头语法正确但本机不认这个命令
        这些是【仪器返回的】，不是 VISA 错误码。

        ⚠️ 为什么必须查：仪器遇到语法错误后，这条错误会留在错误队列里；
           后续查询可能不再返回正常应答（表现为 VISA 超时），
           所以一旦出错就要立刻把队列读干净。

        ⚠️ :SYST:ERR? 本身也可能因为【残留应答】而读错，
           所以这里先 drain() 再查。

        返回 (错误码, 错误描述)；没有错误时返回 (0, "No error")。
        """
        # 先排空接收缓冲区：上一次的残留应答会被误读成本次的结果
        try:
            self.transport.drain()
        except Exception:
            pass
        try:
            resp = self.query(":SYST:ERR?")
        except Exception:
            return (0, "")
        resp = (resp or "").strip()
        if not resp:
            return (0, "")
        # 格式形如  -102,"Syntax error"
        head = resp.split(",")[0].strip()
        try:
            code = int(head)
        except ValueError:
            return (0, resp)
        # 描述部分（可能带引号）
        desc = resp[len(head):].strip()
        if desc.startswith(","):
            desc = desc[1:]
        desc = desc.strip().strip('"')
        return (code, desc)

    def clear_errors(self) -> None:
        """清空仪器错误队列（*:CLS + 把队列读干净）。"""
        try:
            self.transport.drain()
        except Exception:
            pass
        try:
            self.write("*CLS")
        except Exception:
            pass
        for _ in range(10):
            try:
                code, _desc = self.read_error()
            except Exception:
                break
            if code == 0:
                break

    def read_voltage(self) -> float:
        """
        读一个电压值。

        DMM7510 返回的格式可能是：
            - 单一数值:      +1.2345E+00
            - 带统计量:      +1.2345E+00,+0.0000E+00,+12,...
        取第一项即可。

        ⚠️ 一定要先判断【是不是错误应答】，再转 float。
           仪器出错时可能返回：  -102,"Syntax error"
           这串东西 split(",")[0] 是 "-102" —— 它是个【合法的 float】！
           直接 float() 会得到 -102.0，被当成"读到了 -102V"，
           误差计算就彻底错乱，而且现场根本看不出来。
           所以：先按 SCPI 错误格式（负整数 + 描述）识别，再转 float。
        """
        resp = self.query(":READ?")
        resp = (resp or "").strip()
        if not resp:
            raise IOError("万用表返回空读数（:READ? 无应答）。")

        # ---- 先识别 SCPI 错误应答：<负整数>,"<描述>" ----
        head = resp.split(",")[0].strip()
        if head.startswith("-"):
            try:
                code = int(head)
            except ValueError:
                code = None
            if code is not None and code in SCPI_ERROR_TEXT:
                desc = resp[len(head):].strip()
                if desc.startswith(","):
                    desc = desc[1:]
                desc = desc.strip().strip('"')
                raise IOError(
                    f"万用表报错 {code}（{desc}）。\n"
                    f"收到的原始应答：{resp!r}\n"
                    f"【常见原因】\n"
                    f"  1) 量程参数非法 → DCV 合法量程只有 "
                    f"100mV/1V/10V/100V/1000V\n"
                    f"  2) 命令语法错误 → 用 :SYST:ERR? 看仪器自己的描述\n"
                    f"  3) 仪器不在远程模式 → 前面板按 Reset"
                ) from None

        first_val = head
        if not first_val:
            raise IOError(f"万用表返回空读数：{resp!r}")

        # 仪器返回了别的东西（既不是数值也不是已知错误码）—— 报出原始内容
        try:
            return float(first_val)
        except ValueError:
            code, desc = self.read_error()
            if code != 0:
                raise IOError(
                    f"万用表报错 {code}（{desc}）。\n"
                    f"收到的原始应答：{resp!r}\n"
                    f"【常见原因】\n"
                    f"  1) 量程参数非法 → DCV 合法量程只有 "
                    f"100mV/1V/10V/100V/1000V\n"
                    f"  2) 命令语法错误 → 用 :SYST:ERR? 看仪器自己的描述\n"
                    f"  3) 仪器不在远程模式 → 前面板按 Reset"
                ) from None
            raise IOError(
                f"万用表返回值无法解析为数字：{resp!r}") from None
