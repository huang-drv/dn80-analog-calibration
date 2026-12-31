r"""
验证：
  1. 表格里显示的是【实际线上字节】（完整帧，十六进制），不只是数据域
  2. 电源面板存在且可用（USB / LAN / 串口切换、扫描按钮）
  3. 电源操作走 Keithley2280SDriver 的 SCPI 命令
"""
from __future__ import annotations

import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication      # noqa: E402

from core.board_proto import (                   # noqa: E402
    CAL_POINT_FULL, CAL_POINT_ZERO, CAL_STATE_DONE, CAL_STATE_IDLE,
    CAL_STATE_WAIT_FULL, CAL_STATE_WAIT_ZERO,
    CMD_CALIB_ABORT, CMD_CALIB_POINT, CMD_CALIB_START,
    FRAME_HEAD1, HEADER_LEN,
)
from ui.board_debug_window import BoardCommTestWindow   # noqa: E402

PORT = 6205


def build_ack(cmd, serial, result, state, meas_v=0.0, adc_code=0):
    data = bytes([result, state]) + struct.pack("<f", meas_v) + struct.pack("<H", adc_code)
    return bytes([FRAME_HEAD1, 0xAA, 0x01, (len(data) >> 8) & 0xFF,
                  len(data) & 0xFF, serial & 0xFF, cmd & 0xFF]) + data


def fake_board(srv, stop, seen):
    conn, _ = srv.accept()
    conn.settimeout(0.5)
    buf = b""
    while not stop.is_set():
        try:
            data = conn.recv(4096)
        except socket.timeout:
            continue
        except OSError:
            break
        if not data:
            break
        buf += data
        while len(buf) >= HEADER_LEN:
            if buf[0] != FRAME_HEAD1:
                buf = buf[1:]
                continue
            dlen = (buf[3] << 8) | buf[4]
            if len(buf) < HEADER_LEN + dlen:
                break
            raw = buf[:HEADER_LEN + dlen]
            buf = buf[HEADER_LEN + dlen:]
            serial, cmd = raw[5], raw[6]
            payload = raw[HEADER_LEN:HEADER_LEN + dlen]
            seen.append((cmd, raw, payload))
            if cmd == CMD_CALIB_START:
                conn.sendall(build_ack(cmd, serial, 0, CAL_STATE_WAIT_ZERO))
            elif cmd == CMD_CALIB_POINT:
                pt = payload[1]
                st = CAL_STATE_WAIT_FULL if pt == CAL_POINT_ZERO else CAL_STATE_DONE
                conn.sendall(build_ack(cmd, serial, 0, st, meas_v=1.0, adc_code=round(1.0 / 0.00015625)))
            elif cmd == CMD_CALIB_ABORT:
                conn.sendall(build_ack(cmd, serial, 0, CAL_STATE_IDLE))


def pump(app, ms):
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        app.processEvents()
        time.sleep(0.01)


def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", PORT))
    srv.listen(1)
    stop = threading.Event()
    seen: list = []
    threading.Thread(target=fake_board, args=(srv, stop, seen), daemon=True).start()

    app = QApplication([])
    win = BoardCommTestWindow()

    print("=== 十六进制帧显示 + 电源面板 自检 ===")

    # ---- 1. 电源面板存在 ----
    modes = [win.psu_mode_combo.itemData(i) for i in range(win.psu_mode_combo.count())]
    print(f"[1] 电源通信方式 = {modes}")
    assert "USB" in modes and "LAN" in modes and "SERIAL" in modes, "缺 USB/LAN/串口"
    ifaces = [win.psu_iface_combo.itemData(i) for i in range(win.psu_iface_combo.count())]
    print(f"[1] USB 接口类型 = {ifaces}")
    assert len(ifaces) == 2, "USB 应有 USBTMC / 虚拟串口 两种"

    # 未连接时电源按钮禁用
    assert not win.psu_on_btn.isEnabled(), "未连电源时输出按钮应禁用"
    assert not win.psu_off_btn.isEnabled()
    assert not win.psu_zero_btn.isEnabled()
    print("[OK] 未连接电源时输出按钮为禁用状态")

    # 切到 USB 模式 → 接口类型可见
    win.psu_mode_combo.setCurrentIndex(0)      # USB
    pump(app, 50)
    assert win.psu_iface_combo.isVisibleTo(win), "USB 模式应显示接口类型"
    win.psu_mode_combo.setCurrentIndex(1)      # LAN
    pump(app, 50)
    print("[OK] 随通信方式切换界面元素")

    # ---- 2. 连接板卡，跑命令，检查十六进制 ----
    win.addr_edit.setText(f"127.0.0.1:{PORT}")
    win.connect_board()
    pump(app, 200)

    win.ch_combo.setCurrentIndex(0)      # 通道1
    win.calib_start()
    pump(app, 300)

    tx = win.table.item(0, 2).text()
    rx = win.table.item(0, 3).text()
    print(f"[2] 表格「实际发送」列 = {tx!r}")
    print(f"[2] 表格「实际应答」列 = {rx!r}")

    # 发送列必须是完整帧：55 AA 01 00 01 SS 20 01
    assert tx.startswith("55 AA 01 00 01"), f"发送帧应以 55 AA 01 00 01 开头，实际 {tx!r}"
    assert tx.endswith("20 01"), f"CALIB_START 帧应以 20 01 结尾，实际 {tx!r}"
    assert len(tx.split()) == 8, f"帧长应为 8 字节（7+1），实际 {len(tx.split())} 字节"

    # 应答列：55 AA 01 00 08 SS 20 + 8 字节数据域 = 15 字节
    assert rx.startswith("55 AA 01 00 08"), f"应答帧应以 55 AA 01 00 08 开头，实际 {rx!r}"
    assert len(rx.split()) == 15, f"应答帧应为 15 字节（7+8），实际 {len(rx.split())} 字节"

    # 与板卡侧实际收到的字节一致
    cmd, raw, _ = seen[0]
    assert tx == raw.hex(" ").upper(), f"界面显示应与线上字节一致：{tx} vs {raw.hex(' ').upper()}"
    print("[OK] 表格显示的就是线上真实字节")

    # CALIB_POINT 的帧
    win.calib_point(CAL_POINT_ZERO)
    pump(app, 300)
    tx1 = win.table.item(1, 2).text()
    rx1 = win.table.item(1, 3).text()
    print(f"[2] CALIB_POINT 发送 = {tx1!r}")
    assert tx1.endswith("21 01 00"), f"应为 21 01 00，实际 {tx1!r}"
    assert len(tx1.split()) == 9, f"帧长应为 9 字节（7+2），实际 {len(tx1.split())}"

    win.calib_point(CAL_POINT_FULL)
    pump(app, 300)
    tx2 = win.table.item(2, 2).text()
    print(f"[2] CALIB_POINT(满量程) 发送 = {tx2!r}")
    assert tx2.endswith("21 01 01"), f"应为 21 01 01，实际 {tx2!r}"

    # CALIB_ABORT 的帧：7 字节，无数据域
    win.calib_abort()
    pump(app, 300)
    tx3 = win.table.item(3, 2).text()
    print(f"[2] CALIB_ABORT 发送 = {tx3!r}")
    assert tx3.endswith("22"), f"应以 22 结尾，实际 {tx3!r}"
    assert len(tx3.split()) == 7, f"帧长应为 7 字节（7+0），实际 {len(tx3.split())}"
    print("[OK] 各命令的帧长与数据域正确")

    # ---- 3. 电源操作走 SCPI ----
    # 用假传输层验证 SCPI 命令序列
    from core.drivers import Keithley2280SDriver

    class FakeTransport:
        def __init__(self):
            self.writes: list[str] = []
            self.timeout = 3.0
            self.closed = False

        def connect(self):
            pass

        def write(self, cmd):
            self.writes.append(cmd)

        def query(self, cmd):
            self.writes.append(cmd)
            return "KEITHLEY INSTRUMENTS,2280S,1.0.0"

        def close(self):
            self.closed = True

        def describe(self):
            return "Fake"

    ft = FakeTransport()
    psu = Keithley2280SDriver(ft)
    psu.init_output(0.5)
    psu.set_voltage(10.0)
    psu.write(":OUTP ON")
    psu.safe_shutdown()
    print(f"[3] 电源 SCPI 命令序列 = {ft.writes}")
    assert ":SOUR:VOLT 10.00000" in ft.writes, "应有电压设定命令"
    assert ":OUTP ON" in ft.writes, "应有输出打开命令"
    assert ft.writes[-1] == ":OUTP OFF", "归零时应最后关闭输出"
    print("[OK] 电源命令序列正确")

    # ---- 输出开关【不能有多余的关断】----
    # init_output 的设计目标是：连接时开一次、结束时关一次，
    # 中间不再有 ":OUTP OFF"。之前是「关→设→开」，多一轮跳变。
    ft2 = FakeTransport()
    psu2 = Keithley2280SDriver(ft2)
    psu2.init_output(0.05)
    print(f"[3b] init_output 命令序列 = {ft2.writes}")
    assert ":OUTP OFF" not in ft2.writes, \
        f"init_output 不应再关断输出，实际序列 {ft2.writes}"
    assert ft2.writes.count(":OUTP ON") == 1, "init_output 只应开一次输出"
    # 电压必须先归零再开输出：开机瞬间不能带着上一次的电压
    assert ft2.writes.index(":SOUR:VOLT 0.0") < ft2.writes.index(":OUTP ON"), \
        f"电压应先归零再开输出，实际序列 {ft2.writes}"
    print("[OK] init_output：不再多余关断，且先归零后开通")

    # ---- zero_voltage：归零但保持输出开启 ----
    ft3 = FakeTransport()
    psu3 = Keithley2280SDriver(ft3)
    psu3.init_output(0.05)
    psu3.set_voltage(10.0)
    psu3.zero_voltage()
    print(f"[3c] zero_voltage 命令序列 = {ft3.writes}")
    assert ":SOUR:VOLT 0.00000" in ft3.writes, "zero_voltage 应把电压设为 0"
    assert ft3.writes.count(":OUTP OFF") == 0, \
        "zero_voltage 不应关闭输出（浮空会让零点基准不干净）"
    print("[OK] zero_voltage：只归零，不关输出")

    # ---- output_on_at：先设值再开通，避免 0V→目标值的跳变 ----
    ft4 = FakeTransport()
    psu4 = Keithley2280SDriver(ft4)
    psu4.output_on_at(10.0, 0.05)
    print(f"[3d] output_on_at 命令序列 = {ft4.writes}")
    assert ft4.writes.index(":SOUR:VOLT 10.00000") < ft4.writes.index(":OUTP ON"), \
        f"应先设电压再开输出，实际序列 {ft4.writes}"
    print("[OK] output_on_at：先设电压再开通")

    win.close()
    stop.set()
    srv.close()
    print("\n=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
