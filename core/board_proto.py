"""板卡二进制校准协议（FRAM 帧结构）。

【协议要点 —— 依据下位机《模拟量网络自动校准 通信协议文档 V1.0》】

帧格式（上位机 → 设备 / 设备 → 上位机 同构）：

    +------+------+------+----------+------+--------+--------+---------------+
    | 0x55 | 0xAA | 0x01 | DataLen_H | DataLen_L | Serial |  Cmd   |    Data     |
    +------+------+------+----------+------+--------+--------+---------------+
      报头1  报头2  版本   数据域长度(2B, 大端)  序列号   命令字   数据域(DataLen 字节)

    整帧长度 = 7 + 数据域长度

命令字：

    0x20  CALIB_START  开始校准（数据域：通道号 1 字节）
    0x21  CALIB_POINT  采集校准点（数据域：通道号 + 点类型，各 1 字节）
    0x22  CALIB_ABORT  中止校准（数据域：空；回到空闲，已写入 EEPROM 的参数不回滚）

【重要 —— 上位机不发送任何电压值】
    板卡自己知道每个通道的量程（通道1/2 为 10V，通道3/4/5 为 5V），
    上位机只发「通道号 + 点类型」，现场接了多少伏由板卡自己采样校验。
    因此 CALIB_START / CALIB_POINT 的数据域里【没有】满量程电压，
    【没有】期望电压。

⚠️ 字节序规则（板卡网口通信，务必牢记）：
    - 帧头里的【长度字段】 = 大端   （DataLen_H 在前，DataLen_L 在后）
    - 数据域里的【数值】   = 小端   （float / uint16 一律小端）

    ⚠️ 协议文档 §4.3 写的是「实测 ADC 码是大端」，与固件实际不符，
       本项目已按【固件实测行为】改成小端（详见 parse_calib_ack 注释）。
       不要照抄文档 §4.3 的大端 —— 那是本项目实测踩过的坑。

       判据：应答里的实测电压与 ADC 码必须满足 meas_v = code × multiplier，
             对不上就是字节序反了。

【与 ASCII 协议共存】
同一 TCP 端口（6200）上同时存在两种协议：
    - 以 0x55 开头的字节 → 本模块的二进制帧
    - 以 ASCII 字符开头（'r'/'e'/'d'）→ 文本协议（run / exit / data:）
core/board.py 的读线程按首字节分流，详见该模块的 _feed_stream。
"""
from __future__ import annotations

import struct

# ==========================================
# 帧头常量
# ==========================================
FRAME_HEAD1 = 0x55
FRAME_HEAD2 = 0xAA
PROTO_VERSION = 0x01

HEADER_LEN = 7          # 报头2 + 版本 + 长度2 + 序列号 + 命令字
MAX_DATA_LEN = 64      # 单帧数据域上限（应答最大 8 字节，留足余量）
MAX_FRAME_LEN = HEADER_LEN + MAX_DATA_LEN

# ==========================================
# 命令字
# ==========================================
CMD_CALIB_START = 0x20
CMD_CALIB_POINT = 0x21
CMD_CALIB_ABORT = 0x22

# ==========================================
# 校准点类型（§4.2）
# ==========================================
CAL_POINT_ZERO = 0x00    # 零点
CAL_POINT_FULL = 0x01    # 满量程

# ==========================================
# 校准状态（§4.4）
# ==========================================
CAL_STATE_IDLE = 0        # 空闲
CAL_STATE_WAIT_ZERO = 1   # 已开始，等待采集零点
CAL_STATE_WAIT_FULL = 2   # 零点已采集，等待采集满量程
CAL_STATE_DONE = 3        # 校准完成

CAL_STATE_TEXT = {
    CAL_STATE_IDLE: "空闲",
    CAL_STATE_WAIT_ZERO: "等待采集零点",
    CAL_STATE_WAIT_FULL: "等待采集满量程",
    CAL_STATE_DONE: "校准完成",
}

# ==========================================
# 结果码（§4.5）
# ==========================================
CAL_RESULT_OK = 0              # 成功
CAL_RESULT_BAD_CHANNEL = 1     # 通道号非法（不在 1~5）
CAL_RESULT_VOLTAGE_MISMATCH = 2  # 实测与期望偏差 > 2%
CAL_RESULT_UNSTABLE = 3        # 信号不稳定（极差 > 满量程 0.5%）
CAL_RESULT_BAD_STATE = 4       # 状态错误（与当前流程不匹配）
CAL_RESULT_BAD_SPAN = 5        # 满量程跨度无效（满量程码值 ≤ 零点码值）

CAL_RESULT_TEXT = {
    CAL_RESULT_OK: "成功",
    CAL_RESULT_BAD_CHANNEL: "通道号错误",
    CAL_RESULT_VOLTAGE_MISMATCH: "电压不符，请检查信号源",
    CAL_RESULT_UNSTABLE: "信号不稳定，请稍后重试",
    CAL_RESULT_BAD_STATE: "校准流程错乱，请重新开始",
    CAL_RESULT_BAD_SPAN: "满量程信号未接入",
}

# ==========================================
# 通道满量程电压（§8.1 multiplier 反推）
#
#   通道 1、2 的 multiplier 0.00015625       → 10 V 量程
#   通道 3、4、5 的 multiplier 0.00007791... →  5 V 量程
# ==========================================
CHANNEL_FULL_SCALE_V = {
    1: 10.0,
    2: 10.0,
    3: 5.0,
    4: 5.0,
    5: 5.0,
}

# ADC 码 → 电压的 multiplier（§8.1）
CHANNEL_MULTIPLIER = {
    1: 0.00015625,
    2: 0.00015625,
    3: 0.00007791777188328912,
    4: 0.00007791777188328912,
    5: 0.00007791777188328912,
}


class ProtocolError(Exception):
    """协议层错误（帧格式非法、超时等）"""


class CalibResult:
    """一条应答的解析结果（CALIB_START / CALIB_POINT / CALIB_ABORT 共用）"""

    __slots__ = ("result", "state", "meas_v", "adc_code", "raw",
                 "channel_mismatch")

    def __init__(self, result: int, state: int, meas_v: float, adc_code: int,
                 raw: bytes = b""):
        self.result = int(result)
        self.state = int(state)
        self.meas_v = float(meas_v)
        self.adc_code = int(adc_code)
        self.raw = raw
        # True = 这条 CALIB_POINT 的通道号与 CALIB_START 锁定的不一致
        # （设备会按通道号处理，但状态机还停在另一个通道 → 状态错乱）
        self.channel_mismatch = False

    @property
    def ok(self) -> bool:
        return self.result == CAL_RESULT_OK

    @property
    def result_text(self) -> str:
        return CAL_RESULT_TEXT.get(self.result, f"未知结果码 {self.result}")

    @property
    def state_text(self) -> str:
        return CAL_STATE_TEXT.get(self.state, f"未知状态 {self.state}")

    def describe(self) -> str:
        return (f"结果={self.result}({self.result_text}) "
                f"状态={self.state}({self.state_text}) "
                f"实测电压={self.meas_v:.5f}V 码值={self.adc_code}")

    def consistency_note(self, channel: int) -> str:
        """
        自洽性检查：实测电压与 ADC 码是否满足 meas_v ≈ code × multiplier。

        ⚠️ 为什么要检查？
            应答里【实测电压】和【ADC 码】是同一份数据的两种表示，
            必须互相印证。字节序读反时两个字段会【同时变得不合理】，
            而且不会有任何报错 —— 只会让校准莫名其妙地失败。

            历史教训：ADC 码按大端读（文档 §4.3）时，
            0.07493V 被读成码值 57089（= 8.92V），差 100 倍，
            零点采集直接被判「电压不符」，而现场完全看不出原因。

        返回空串表示自洽；否则返回可读的诊断说明。
        """
        mult = CHANNEL_MULTIPLIER.get(int(channel))
        if mult is None:
            return ""
        expect_v = self.adc_code * mult
        # 容差：float 只有 3~4 位有效数字，且允许量化误差
        if abs(expect_v) < 1e-6 and abs(self.meas_v) < 1e-6:
            return ""
        # 相对误差超过 5% 视为不自洽
        denom = max(abs(expect_v), abs(self.meas_v), 1e-9)
        if abs(expect_v - self.meas_v) / denom > 0.05:
            return (f"⚠️ 应答数据不自洽：实测电压 {self.meas_v:.5f}V 与 "
                    f"ADC 码 {self.adc_code}（×{mult} = {expect_v:.5f}V）"
                    f"对不上 —— 疑似字节序解析错误")
        return ""

    def __repr__(self) -> str:
        return f"<CalibResult {self.describe()}>"


class CalibSession:
    """
    校准会话状态机（上位机侧记账）。

    【为什么上位机要自己记？】
    应答数据域固定 8 字节（结果码 + 状态 + 实测电压 + ADC 码），
    **不携带通道号** —— 设备只认通道号，不记「第几个」。
    所以「当前在校准哪个通道」必须由上位机自己记住，
    否则无从判断。

    【设备侧的规则（协议 §5）】
        1. 通道在 CALIB_START 那一刻定死，后续 CALIB_POINT 必须用同一个通道号
        2. 想换通道 → 重新发 CALIB_START，状态回到「等待零点」，零点要重新采
        3. 发了 CALIB_START(通道3) 之后再发 CALIB_POINT(通道1) → 状态错乱

    本类把这些规则显式建模，UI 据此提示操作员，
    避免「以为在校准通道 3，其实设备在按通道 1 处理」。
    """

    # 阶段
    STAGE_IDLE = "idle"        # 空闲（没发过 CALIB_START 或已中止）
    STAGE_WAIT_ZERO = "zero"   # 已发 CALIB_START，等采零点
    STAGE_WAIT_FULL = "full"   # 零点已采，等采满量程
    STAGE_DONE = "done"        # 满量程已采，校准完成

    STAGE_TEXT = {
        STAGE_IDLE: "空闲",
        STAGE_WAIT_ZERO: "等待采集零点",
        STAGE_WAIT_FULL: "等待采集满量程",
        STAGE_DONE: "校准完成",
    }

    def __init__(self):
        self.channel = 0        # 当前锁定的板卡通道号（1~5），0 = 无
        self.stage = self.STAGE_IDLE
        # 已完成的校准点：[(通道, 点类型), ...]
        self.done_points: list[tuple[int, int]] = []

    # ---------------- 状态查询 ----------------
    @property
    def active(self) -> bool:
        """是否处于校准流程中（已发过 CALIB_START 且未中止）"""
        return self.channel != 0

    @property
    def stage_text(self) -> str:
        return self.STAGE_TEXT.get(self.stage, self.stage)

    def describe(self) -> str:
        """一行摘要，用于界面显示"""
        if not self.active:
            return "空闲（未开始校准）"
        return (f"通道{self.channel} · {self.stage_text}")

    # ---------------- 状态迁移 ----------------
    def on_start(self, channel: int):
        """发出 CALIB_START(channel)：锁定通道，零点重新采"""
        self.channel = int(channel)
        self.stage = self.STAGE_WAIT_ZERO
        # 换通道 → 之前的点作废，零点需重采
        self.done_points = []

    def on_point(self, channel: int, point_type: int) -> bool:
        """
        发出 CALIB_POINT(channel, point_type)。

        返回 False 表示【通道不匹配】—— 设备会按通道号处理，
        但状态机还停在另一个通道上，属于协议文档警告的「状态错乱」。
        """
        if self.channel and int(channel) != self.channel:
            return False
        if point_type == 0:      # 零点
            self.stage = self.STAGE_WAIT_FULL
        else:                    # 满量程
            self.stage = self.STAGE_DONE
        self.done_points.append((int(channel), int(point_type)))
        return True

    def on_abort(self):
        """发出 CALIB_ABORT：回到空闲（已写入 EEPROM 的参数不回滚）"""
        self.channel = 0
        self.stage = self.STAGE_IDLE
        self.done_points = []

    def on_state(self, state: int):
        """按设备返回的状态同步（设备状态是权威的）"""
        if state == 0:
            self.stage = self.STAGE_IDLE
        elif state == 1:
            self.stage = self.STAGE_WAIT_ZERO
        elif state == 2:
            self.stage = self.STAGE_WAIT_FULL
        elif state == 3:
            self.stage = self.STAGE_DONE

    def reset(self):
        """清空会话状态"""
        self.channel = 0
        self.stage = self.STAGE_IDLE
        self.done_points = []


# ==========================================
# 帧编解码
# ==========================================
def build_frame(cmd: int, data: bytes = b"", serial: int = 0) -> bytes:
    """
    组装一帧。

    参数:
        cmd    —— 命令字
        data   —— 数据域（不含长度字段）
        serial —— 序列号（1 字节，建议递增，设备原样回传）
    """
    if len(data) > MAX_DATA_LEN:
        raise ProtocolError(f"数据域过长：{len(data)} > {MAX_DATA_LEN}")
    return bytes([
        FRAME_HEAD1,
        FRAME_HEAD2,
        PROTO_VERSION,
        (len(data) >> 8) & 0xFF,   # 数据域长度：大端
        len(data) & 0xFF,
        serial & 0xFF,
        cmd & 0xFF,
    ]) + bytes(data)


def parse_header(buf: bytes) -> tuple[int, int, int]:
    """
    解析帧头。

    返回 (数据域长度, 序列号, 命令字)。
    长度不足 7 字节时抛 ProtocolError。
    """
    if len(buf) < HEADER_LEN:
        raise ProtocolError(f"帧头不足：{len(buf)} < {HEADER_LEN}")
    if buf[0] != FRAME_HEAD1 or buf[1] != FRAME_HEAD2:
        raise ProtocolError(
            f"帧头错误：{buf[0]:02X} {buf[1]:02X}（应为 55 AA）")
    if buf[2] != PROTO_VERSION:
        raise ProtocolError(f"协议版本错误：{buf[2]:02X}（应为 01）")
    dlen = (buf[3] << 8) | buf[4]      # 大端
    if dlen > MAX_DATA_LEN:
        raise ProtocolError(f"数据域长度异常：{dlen}")
    return dlen, buf[5], buf[6]


def parse_frame(raw: bytes) -> tuple[int, int, bytes]:
    """
    解析完整帧。

    返回 (序列号, 命令字, 数据域)。
    """
    dlen, serial, cmd = parse_header(raw)
    if len(raw) < HEADER_LEN + dlen:
        raise ProtocolError(
            f"帧长度不足：收到 {len(raw)}，应为 {HEADER_LEN + dlen}")
    return serial, cmd, raw[HEADER_LEN:HEADER_LEN + dlen]


def parse_calib_ack(data: bytes) -> CalibResult:
    """
    解析校准应答数据域（8 字节）。

        偏移 0  长度 1  结果码
        偏移 1  长度 1  校准状态
        偏移 2  长度 4  实测电压（float 小端）
        偏移 6  长度 2  实测 ADC 码（uint16 【小端】）

    ⚠️ 字节序 —— 实测与协议文档 §4.3 不一致，以【固件实际行为】为准。

    文档 §4.3 说「实测 ADC 码是 uint16 大端」，但固件实际发的是
    【小端】。判据（现场实测反馈）：

        板卡应答：实测电压 = 0.07493V
        按大端解析 → 码值 57089 → 57089 × 0.00015625 = 8.920V  × 差 100 倍
        按小端解析 → 码值   479 →   479 × 0.00015625 = 0.07484V ✓ 吻合

    交叉验证：推流协议里通道1 的分母是 6400（见 core/board.py），
    即满量程 10V = 6400 码 —— 与 0.00015625 的 multiplier 完全对应。

    ⚠️ 这个 bug 之前没被发现，是因为零点应答里码值恰好是 0，
       大端小端读出来都是 0，看不出区别；直到采满量程点才暴露。
    """
    if len(data) < 8:
        raise ProtocolError(f"校准应答数据域不足：{len(data)} < 8")
    result = data[0]
    state = data[1]
    meas_v = struct.unpack("<f", data[2:6])[0]
    adc_code = (data[7] << 8) | data[6]     # 小端（固件实际行为，非文档 §4.3）
    return CalibResult(result, state, meas_v, adc_code, raw=data)


# ==========================================
# 数据域构造
# ==========================================
def build_calib_start_data(channel: int) -> bytes:
    """
    CALIB_START 数据域（1 字节）。

        偏移 0  长度 1  通道号 1~5

    ⚠️ 不带满量程电压：板卡自己知道各通道量程。
    通道在 CALIB_START 这一刻定死，后续 CALIB_POINT 必须用同一个通道号；
    想换通道就重新发一次 CALIB_START（零点需重新采）。
    """
    return bytes([int(channel) & 0xFF])


def build_calib_point_data(channel: int, point_type: int) -> bytes:
    """
    CALIB_POINT 数据域（2 字节）。

        偏移 0  长度 1  通道号 1~5（必须与 CALIB_START 的一致）
        偏移 1  长度 1  点类型（0=零点，1=满量程）

    ⚠️ 不带期望电压：板卡自己采样并校验。
    """
    return bytes([int(channel) & 0xFF, int(point_type) & 0xFF])


def code_to_voltage(adc_code: int, channel: int) -> float:
    """ADC 码 → 电压（按 §8.1 的 multiplier）"""
    mult = CHANNEL_MULTIPLIER.get(int(channel))
    if mult is None:
        return float(adc_code) * 0.00015625
    return float(adc_code) * mult
