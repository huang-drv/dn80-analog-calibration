"""
采集卡（DAQ 板卡）TCP 客户端。

【术语说明】
    采集卡 —— 提供 TCP 报文的那台设备本身（硬件层面就是一块 DAQ 板卡）
    被测件 —— 被测试的产品，其模拟量电压经采集卡 ADC 采上来后出现在报文里
    界面上报文内容显示为「被测件读数」，输入采集卡 IP 的框标注为「采集卡」

【协议 —— 已实测确认】
采集卡是"主动推送"型：连上后不需要主机发任何查询命令，
采集卡就会以固定频率不断推送 ASCII 报文，一行一帧：

    data: %8.5f,%8.5f,%8.5f,%8.5f,%8.5f\r\n

即（固件侧原始量 → 已除标度）：

    data: P1_ADC/6400, P2_ADC/6400, press_set_ADC/12800,
          rate_set_ADC/12800, deg_ADC/12800

【字段顺序 → 通道号】
    下标 0 → 通道1：P1        （传感器）
    下标 1 → 通道2：P2        （传感器）
    下标 2 → 通道3：press_set （压力设定）
    下标 3 → 通道4：rate_set  （速率设定）
    下标 4 → 通道5：deg       （阀门开度）

实测推流速率约 56 帧/秒，单帧有 ±0.0001 V 量级抖动。

【连接生命周期】
本类内部自带读线程，连接建立后一直保持，
由调用方在"全部通道测试完成"或异常时调用 close() 释放。

本模块不依赖 PySide6，可脱离 GUI 单独使用与测试。
"""
from __future__ import annotations

import socket
import threading
import time

from .board_proto import (
    CAL_RESULT_OK, CAL_STATE_IDLE, CMD_CALIB_ABORT, CMD_CALIB_POINT,
    CMD_CALIB_START, FRAME_HEAD1, FRAME_HEAD2, HEADER_LEN, MAX_DATA_LEN,
    PROTO_VERSION, CalibResult, CalibSession, ProtocolError,
    build_calib_point_data, build_calib_start_data, build_frame,
    parse_calib_ack, parse_header,
)

# 板卡报文前缀
DATA_PREFIX = b"data:"

# 板卡默认端口
DEFAULT_BOARD_PORT = 6200
DEFAULT_BOARD_ADDR = "192.168.1.165:6200"

# ==========================================
# 板卡控制命令（与固件协议严格对应）
#
# 固件逻辑：
#     if (strncmp(strCmd, "run", ...) == 0) {
#         应答 "start...\r\n"；use_net_debug_flag = 1;   → 开始推数据
#     } else if (strncmp(strCmd, "exit", ...) == 0) {
#         应答 "stop exit\r\n"；use_net_debug_flag = 0;   → 停止推数据
#     }
#
# ⚠️ 板卡是「被动应答」型：连接建立后并不会自动推数据，
#    必须先收到 "run" 才会开始推送；
#    测完必须发 "exit" 让它停推，否则会一直占着网口与 CPU。
# ==========================================
# 启动采集：板卡收到后开始推数据，并应答 "start...\r\n"（不带 \r\n）
RUN_COMMAND = b"run"

# 停止采集：板卡收到后停止推数据，并应答 "stop exit\r\n"（不带 \r\n）
EXIT_COMMAND = b"exit"

# 板卡应答（用于确认命令已被板卡识别）
ACK_START = b"start..."
ACK_STOP = b"stop exit"

# 一次 recv 的缓冲大小（推流速率不高，1KB 足够一次拿到多帧）
RECV_SIZE = 4096

# recv 超时：用于周期性检查停止标志
_RECV_TIMEOUT_S = 0.5


class BoardClient:
    """
    采集卡 TCP 客户端（长连接 + 后台读线程 + 取最新帧）。

    用法：
        board = BoardClient("192.168.1.165", 6200)
        board.connect()
        values = board.latest()          # [P1, P2, press_set, rate_set, deg]
        ...
        board.close()
    """

    def __init__(self, host: str, port: int = DEFAULT_BOARD_PORT,
                 connect_timeout: float = 5.0):
        self.host = str(host).strip()
        self.port = int(port)
        self.connect_timeout = float(connect_timeout)

        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

        self._lock = threading.Lock()
        self._latest: list[float] | None = None   # 最近一帧的 5 个值
        # 最近一帧的【原始报文】（板卡推上来的原样字节，不做任何美化）
        self._latest_raw: bytes = b""
        self._frame_seq = 0                        # 已收到的帧数（单调递增）
        self._last_frame_ts = 0.0
        self._error = ""
        # 是否已发送 run（板卡是否处于推数据状态）
        self._streaming = False
        # 板卡对 run / exit 的应答（用于确认命令已生效）
        self._ack_start = False
        self._ack_stop = False

        # ---- 二进制协议（校准）相关状态 ----
        self._serial = 0                 # 帧序列号（递增）
        self._calib_ack = None           # 最近一条校准应答
        self._last_serial = -1
        self._last_cmd = -1
        self._ack_event = threading.Event()   # 有新应答时唤醒
        # 校准会话状态机：记住「当前在校准哪个通道」
        # （应答里没有通道号，必须上位机自己记账）
        self.calib = CalibSession()
        # 最近一次发出的原始帧（调试：显示线上真实字节）
        self._last_tx = b""
        # 最近一次收到的原始帧（调试：显示线上真实字节）
        self._last_rx = b""
        # 最近一次校准应答自洽性提示（仅诊断用，不污染 TCP 流错误 _error）
        self._last_consistency_note = ""
        # 统一接收流缓冲区（兼容 TCP 拆包/粘包及文本+二进制混流）
        self._rx_buf = b""
        # 保留旧属性名兼容外部调试代码
        self._text_buf = b""
        self._bin_buf = b""

    # ==========================================
    # 二进制协议请求（校准）
    # ==========================================
    def _send_frame(self, cmd: int, data: bytes = b"") -> int:
        """发送一帧二进制报文，返回使用的序列号。"""
        sock = self._sock
        if sock is None:
            raise ProtocolError("采集卡未连接")
        with self._lock:
            self._serial = (self._serial + 1) & 0xFF
            serial = self._serial
            # 发送新命令前清空可能残留的旧应答，避免误消费迟到的历史应答
            self._calib_ack = None
            self._ack_event.clear()
        frame = build_frame(cmd, data, serial)
        sock.sendall(frame)
        # 记录最近发出的原始帧（调试用：显示线上真实字节）
        with self._lock:
            self._last_tx = frame
        return serial

    @property
    def last_tx(self) -> bytes:
        """最近一次发出的原始帧（十六进制显示用）"""
        with self._lock:
            return self._last_tx or b""

    @property
    def last_rx(self) -> bytes:
        """最近一次收到的原始帧（十六进制显示用）"""
        with self._lock:
            return self._last_rx or b""

    def _wait_ack(self, timeout: float = 3.0):
        """等待一条校准类应答（超时 3s —— 设备需采样 20+32 点）。"""
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            with self._lock:
                ack = self._calib_ack
            if ack is not None:
                with self._lock:
                    self._calib_ack = None
                return ack
            if self._error:
                raise ProtocolError(f"采集卡数据流异常：{self._error}")
            self._ack_event.clear()
            self._ack_event.wait(timeout=0.05)
        raise ProtocolError(f"等待板卡应答超时（{timeout:g}s）")

    def calib_start(self, channel: int, timeout: float = 3.0) -> CalibResult:
        """
        CALIB_START（0x20）：指定要校准的通道。

        数据域只有 1 字节通道号 —— 板卡自己知道各通道的量程，
        上位机不发送任何电压值。

        成功后板卡进入状态 1（等待采集零点）。
        通道在这一刻定死：后续 CALIB_POINT 必须带同一个通道号；
        想换通道就重新发 CALIB_START（零点需重新采）。
        """
        with self._lock:
            self.calib.on_start(channel)
        self._send_frame(CMD_CALIB_START, build_calib_start_data(channel))
        ack = self._wait_ack(timeout)
        with self._lock:
            self.calib.on_state(ack.state)
        self._check_consistency(ack, channel)
        return ack

    def calib_point(self, channel: int, point_type: int,
                    timeout: float = 3.0) -> CalibResult:
        """
        CALIB_POINT（0x21）：采集一个校准点。

        数据域 2 字节：通道号 + 点类型。
        point_type：0 = 零点，1 = 满量程。

        ⚠️ 通道号必须与 CALIB_START 的一致，否则设备会按另一个通道
           处理而状态机还停在本通道上（协议 §5 警告的「状态错乱」）。
        """
        with self._lock:
            matched = self.calib.on_point(channel, point_type)
        self._send_frame(CMD_CALIB_POINT,
                         build_calib_point_data(channel, point_type))
        ack = self._wait_ack(timeout)
        with self._lock:
            self.calib.on_state(ack.state)
        if not matched:
            ack.channel_mismatch = True
        self._check_consistency(ack, channel)
        return ack

    def calib_abort(self, timeout: float = 3.0) -> CalibResult:
        """CALIB_ABORT（0x22）：中止校准，板卡回到空闲状态。"""
        with self._lock:
            self.calib.on_abort()
        self._send_frame(CMD_CALIB_ABORT, b"")
        ack = self._wait_ack(timeout)
        with self._lock:
            self.calib.on_state(ack.state)
        return ack

    # ==========================================
    # 应答自洽性检查
    # ==========================================
    def _check_consistency(self, ack: CalibResult, channel: int) -> None:
        """
        检查应答里的「实测电压」与「ADC 码」是否自洽。

        ⚠️ 为什么要做这个检查：
            板卡字节序规则是【帧头长度大端 + 数据域数值小端】。
            一旦数据域被按大端解析（协议文档 §4.3 的写法），
            两个字段会【同时变得不合理】，而且【不会报任何错】——
            只会静悄悄地让校准失败，现场完全看不出原因。

            所以每次收到校准应答都核对一次：
            实测电压 ≈ ADC 码 × multiplier，对不上就记进错误信息，
            并保留原始字节供排查。
        """
        note = ack.consistency_note(channel)
        with self._lock:
            self._last_consistency_note = note or ""
        # 原始字节已经在 ack.raw 里，调试窗口可以直接看；
        # 注意：自洽性告警仅作诊断提示，不得写入 self._error（那是 TCP 断流错误标志），
        # 否则会导致后续 CALIB_POINT 或精度测试的推流读取被误判为数据流异常。

    # ==========================================
    # 连接管理
    # ==========================================
    def connect(self):
        """建立 TCP 连接、发送 run 启动采集、并启动后台读线程。"""
        self.close()

        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(self.connect_timeout)
        try:
            s.connect((self.host, self.port))
        except Exception:
            try:
                s.close()
            except Exception:
                pass
            raise ConnectionError(
                f"采集卡连接失败：{self.host}:{self.port}\n"
                f"请确认：\n"
                f"  1) 采集卡已上电且网线已插好\n"
                f"  2) 本机 IP 与采集卡在同一网段（采集卡 {self.host}）\n"
                f"  3) 端口 {self.port} 未被占用"
            )

        # 连接成功后再设短超时，让读线程能周期性地检查停止标志
        s.settimeout(_RECV_TIMEOUT_S)
        self._sock = s
        self._stop.clear()
        self._error = ""
        self._streaming = False

        self._thread = threading.Thread(
            target=self._reader_loop, name="board-reader", daemon=True)
        self._thread.start()
        # 注意：这里【不发 run】。
        # 板卡是被动应答型，必须由调用方在测试开始前显式 start_stream()，
        # 测试结束后显式 stop_stream()（对应固件的 run / exit）。

    # ==========================================
    # 采集启停（对应固件的 run / exit 命令）
    # ==========================================
    def start_stream(self) -> bool:
        """
        发送 "run"，让板卡开始推送数据。

        固件收到 "run" 后会应答 "start...\r\n" 并置 use_net_debug_flag = 1。
        返回 True 表示命令已发出（不等应答，交给读线程处理）。
        """
        sock = self._sock
        if sock is None:
            return False
        try:
            sock.sendall(RUN_COMMAND)
            self._streaming = True
            return True
        except Exception as e:
            self._error = f"发送 run 命令失败：{e}"
            return False

    def stop_stream(self) -> bool:
        """
        发送 "exit"，让板卡停止推送数据。

        固件收到 "exit" 后会应答 "stop exit\r\n" 并置 use_net_debug_flag = 0。
        """
        sock = self._sock
        if sock is None:
            return False
        try:
            sock.sendall(EXIT_COMMAND)
            self._streaming = False
            return True
        except Exception as e:
            self._error = f"发送 exit 命令失败：{e}"
            return False

    @property
    def streaming(self) -> bool:
        """当前是否已发送 run（板卡应处于推数据状态）"""
        return self._streaming

    def send_stop(self):
        """兼容旧接口：等价于 stop_stream()。"""
        self.stop_stream()

    def close(self):
        """关闭连接并停止读线程。"""
        self._stop.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            # 先发 exit 让板卡停推（固件：收到 exit 置 use_net_debug_flag = 0）
            if self._streaming:
                try:
                    sock.sendall(EXIT_COMMAND)
                except Exception:
                    pass
                self._streaming = False
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
        th, self._thread = self._thread, None
        if th is not None and th.is_alive():
            th.join(timeout=1.5)

    # ==========================================
    # 数据读取
    # ==========================================
    def latest(self) -> list[float] | None:
        """返回最近一帧的 5 个值（未收到过数据时返回 None）。"""
        with self._lock:
            return list(self._latest) if self._latest is not None else None

    def latest_raw(self) -> bytes:
        """
        返回最近一帧的【原始报文】（板卡推上来的原样字节）。

        ⚠️ 这个字节是板卡真实发出来的内容，没有做任何美化：
        没有重新排版、没有补零、没有改分隔符、保留了 data: 前缀。
        界面显示板卡数据时必须用它，不要用 latest() 重新拼字符串。
        """
        with self._lock:
            return self._latest_raw

    def wait_for_frame(self, timeout: float = 2.0) -> list[float] | None:
        """
        等待至少收到一帧数据后返回最新帧。

        超时仍未收到数据时返回 None（调用方应视为异常）。
        """
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            vals = self.latest()
            if vals is not None:
                return vals
            if self._error:
                raise ConnectionError(
                    f"采集卡数据流中断：{self._error}\n"
                    f"连接地址：{self.host}:{self.port}"
                )
            time.sleep(0.02)
        return None

    def wait_for_new_frame(self, prev_seq: int, timeout: float = 2.0) -> list[float] | None:
        """
        等待比 prev_seq 更新的一帧数据到达后返回该帧。

        用于电源判稳之后读取板卡值，确保拿到的是当前电压点的新帧，
        而不是上一个电压点残留的旧缓存；超时返回 None。
        """
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            with self._lock:
                if self._frame_seq > prev_seq and self._latest is not None:
                    return list(self._latest)
                err = self._error
            if err:
                raise ConnectionError(
                    f"采集卡数据流中断：{err}\n"
                    f"连接地址：{self.host}:{self.port}"
                )
            time.sleep(0.015)
        return None

    def frame_count(self) -> int:
        """已收到的帧数（用于健康检查）。"""
        with self._lock:
            return self._frame_seq

    @property
    def error(self) -> str:
        return self._error

    def describe(self) -> str:
        return f"采集卡 {self.host}:{self.port}"

    # ==========================================
    # 内部实现
    # ==========================================
    def _reader_loop(self):
        """
        读线程：同时处理两种协议（同一端口复用）。

        分流依据为【首字节】：
            0x55            → 二进制帧（校准协议，core/board_proto.py）
            ASCII 字符      → 文本协议（run / exit / data: 推流）

        固件在「校准期间」应关闭推流（use_net_debug_flag = 0），
        此时只会有二进制帧进来。
        """
        sock = self._sock
        if sock is None:
            return
        self._reset_buffers()

        while not self._stop.is_set():
            try:
                data = sock.recv(RECV_SIZE)
            except socket.timeout:
                continue
            except OSError as e:
                if not self._stop.is_set():
                    self._error = f"接收失败：{e}"
                break

            if not data:
                if not self._stop.is_set():
                    self._error = "对端关闭了连接"
                break

            self._feed_stream(data)

    def _reset_buffers(self):
        """重置解析缓冲区（重连时调用）"""
        self._rx_buf = b""
        self._text_buf = b""
        self._bin_buf = b""

    def _feed_stream(self, data: bytes) -> None:
        """
        统一 TCP 流解析器：正确处理拆包、粘包以及文本/二进制混流。

        旧版仅按每次 recv() 的 data[0] == 0x55 分流，遇到以下两种常见 TCP 情况会丢帧超时：
          1) 二进制应答被拆成两次 recv()：第二段首字节不是 0x55，被误送进文本通道丢弃；
          2) 残留文本（如 stop exit\\r\\n 或 data:...\\r\\n）与 55 AA 二进制帧粘在同一个包里：
             整包首字节不是 0x55，55 AA 应答被卡死在文本缓冲区里永远不会触发回调。
        """
        if not data:
            return
        self._rx_buf += data

        bin_magic = bytes((FRAME_HEAD1, FRAME_HEAD2))
        while self._rx_buf:
            buf = self._rx_buf

            # 情况 1：缓冲区以 0x55 开头，可能是二进制帧
            if buf[0] == FRAME_HEAD1:
                if len(buf) < 2:
                    return  # 仅收到 1 字节 0x55，等待下一字节确认是否为 55 AA
                if buf[1] == FRAME_HEAD2:
                    if len(buf) < HEADER_LEN:
                        return  # 帧头未收全，等待后续字节
                    ver = buf[2]
                    dlen = (buf[3] << 8) | buf[4]  # 大端
                    if ver == PROTO_VERSION and dlen <= MAX_DATA_LEN:
                        total = HEADER_LEN + dlen
                        if len(buf) < total:
                            return  # 数据域未收全，等待后续字节
                        raw = buf[:total]
                        self._rx_buf = buf[total:]
                        with self._lock:
                            self._last_rx = raw
                        self._handle_binary_frame(raw)
                        continue
                    # 伪 55 AA（版本或长度非法）：丢弃 1 字节继续同步
                    self._rx_buf = buf[1:]
                    continue

            # 情况 2：缓冲区非 55 AA 开头 → 同时查找换行符（文本帧）与 55 AA（二进制帧）
            nl_idx = buf.find(b"\n")
            bin_idx = buf.find(bin_magic)

            if nl_idx != -1 and (bin_idx == -1 or nl_idx < bin_idx):
                line = buf[:nl_idx]
                self._rx_buf = buf[nl_idx + 1:]
                self._handle_line(line)
                continue

            if bin_idx != -1:
                # 55 AA 之前有未以换行结束的残余字节 → 丢弃残余并立即解析二进制帧
                self._rx_buf = buf[bin_idx:]
                continue

            # 既没有换行也没有 55 AA：保留等待后续字节（若末尾恰好是 0x55 防止被截断）
            if len(buf) > 8192:
                self._rx_buf = buf[-1:] if buf.endswith(bytes((FRAME_HEAD1,))) else b""
            return

    def _handle_binary_frame(self, raw: bytes):
        """处理一帧完整的二进制应答"""
        try:
            dlen, serial, cmd = parse_header(raw)
            data = raw[HEADER_LEN:HEADER_LEN + dlen]
        except Exception as e:
            self._error = f"二进制帧解析失败：{e}"
            return

        with self._lock:
            self._last_serial = serial
            self._last_cmd = cmd

        # 校准类应答统一走校准应答解析（0x20 / 0x21 / 0x22）
        try:
            ack = parse_calib_ack(data)
        except Exception as e:
            self._error = f"校准应答解析失败：{e}"
            return

        with self._lock:
            self._calib_ack = ack
            if ack.state == CAL_STATE_IDLE:
                self._streaming = False
        # 唤醒等待应答的一方
        self._ack_event.set()

    def _handle_line(self, line: bytes):
        # ⚠️ 【原始报文保留】
        #   line 是板卡推上来的【原始一行】（带 data: 前缀和 \r）。
        #   解析用得到的是剥掉前缀、去空白后的数值，
        #   但【原始字节】须留着 —— 界面上要显示板卡真实推的内容，
        #   任何「美化」（重新排版、补零、改分隔符）都是失真。
        raw_line = line
        line = line.strip()
        if not line:
            return

        # ---- 板卡对控制命令的应答（先于数据判断）----
        # 固件：收到 "run" 回 "start...\r\n"；收到 "exit" 回 "stop exit\r\n"
        if line.startswith(ACK_START):
            with self._lock:
                self._ack_start = True
            return
        if line.startswith(ACK_STOP):
            with self._lock:
                self._ack_stop = True
                self._streaming = False
            return

        if line.startswith(DATA_PREFIX):
            line = line[len(DATA_PREFIX):]
        try:
            parts = line.split(b",")
            values = [float(p) for p in parts]
        except ValueError:
            return  # 非数值行，忽略（如固件心跳/调试信息）
        if len(values) < 5:
            return

        with self._lock:
            self._latest = values[:5]
            # 【原始报文】保留板卡推上来的那一行原样（只去掉行尾 \r）
            # 界面显示用它，保证显示的就是板卡真实发的内容。
            self._latest_raw = raw_line.rstrip(b"\r")
            self._frame_seq += 1
            self._last_frame_ts = time.perf_counter()


def parse_board_addr(addr: str, default_port: int = DEFAULT_BOARD_PORT) -> tuple[str, int]:
    """把 "192.168.1.165:6200" 拆成 (ip, port)；未写端口时用默认值。"""
    addr = (addr or "").strip()
    if not addr:
        raise ValueError("采集卡地址为空")
    if ":" in addr:
        ip, port_s = addr.rsplit(":", 1)
        try:
            return ip.strip(), int(port_s.strip())
        except ValueError:
            raise ValueError(f"采集卡地址端口无效：{addr}")
    return addr, default_port


class BoardSession:
    """
    采集卡会话管理器：全程序共用一条长连接。

    需求：连接一旦建立就一直保持（不随通道切换而断开），
    全部通道测试完成、切换到下一台设备时才断开重连。
    板卡只允许单客户端，因此这里全局只持有一个 BoardClient。

    线程安全：worker 线程读数据，UI 线程可能调用 close()，
    两者通过内部锁串行化。
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._client: BoardClient | None = None
        self._addr = ""

    @property
    def addr(self) -> str:
        return self._addr

    def ensure_connected(self, addr: str) -> BoardClient:
        """
        确保已连接到指定地址的采集卡；地址变化则重连，否则复用现有连接。

        ⚠️ 这里【只建 TCP 连接，不发 run、也不等数据帧】。
        板卡是被动应答型：连上后不发命令是不会推数据的，
        所以「连上了但没数据」是正常状态，不能据此判失败。
        采集的启停由 start_stream() / stop_stream() 显式控制。

        返回可用的 BoardClient。
        """
        with self._lock:
            target = (addr or "").strip()
            if self._client is not None and self._addr == target:
                # 已有连接且地址一致：只检查流是否还活着
                if not self._client.error:
                    return self._client
                # 流已断 → 重建
                self._client.close()
                self._client = None

            if self._client is not None:
                self._client.close()
                self._client = None

            host, port = parse_board_addr(target)
            client = BoardClient(host, port)
            client.connect()
            self._client = client
            self._addr = target
            return client

    # ==========================================
    # 采集启停（run / exit）
    # ==========================================
    def start_stream(self) -> bool:
        """发送 "run"，板卡开始推送数据。"""
        with self._lock:
            if self._client is None:
                return False
            return self._client.start_stream()

    def stop_stream(self) -> bool:
        """发送 "exit"，板卡停止推送数据。"""
        with self._lock:
            if self._client is None:
                return False
            return self._client.stop_stream()

    def get_client(self) -> BoardClient | None:
        with self._lock:
            return self._client

    # ==========================================
    # 二进制协议：校准
    # ==========================================
    def calib_start(self, channel: int, timeout: float = 3.0) -> CalibResult:
        """CALIB_START（0x20）：开始校准（指定通道号）。"""
        with self._lock:
            if self._client is None:
                raise ProtocolError("采集卡未连接")
            return self._client.calib_start(channel, timeout)

    def calib_point(self, channel: int, point_type: int,
                    timeout: float = 3.0) -> CalibResult:
        """CALIB_POINT（0x21）：采集校准点（通道号 + 点类型）。"""
        with self._lock:
            if self._client is None:
                raise ProtocolError("采集卡未连接")
            return self._client.calib_point(channel, point_type, timeout)

    def calib_abort(self, timeout: float = 3.0) -> CalibResult:
        """CALIB_ABORT（0x22）：中止校准。"""
        with self._lock:
            if self._client is None:
                raise ProtocolError("采集卡未连接")
            return self._client.calib_abort(timeout)

    @property
    def calib_session(self) -> CalibSession | None:
        """当前校准会话状态机（记录「正在校准哪个通道」）

        应答数据域里没有通道号，所以这个信息只能由上位机自己记。
        """
        with self._lock:
            if self._client is None:
                return None
            return self._client.calib

    def close(self):
        """断开采集卡连接（切换设备或程序退出时调用）。"""
        with self._lock:
            if self._client is not None:
                # 先发 exit 让板卡停推，再断连接（避免板卡继续空转推数据）
                try:
                    self._client.stop_stream()
                except Exception:
                    pass
                self._client.close()
                self._client = None
            self._addr = ""

    def is_alive(self) -> bool:
        with self._lock:
            return self._client is not None and not self._client.error
