r"""
用假板卡端到端验证「板卡通信调试窗口」（新协议）。

模拟真实操作：连接 → CALIB_START → 零点 → 满量程 → ABORT，
并检查表格里的发送状态与应答是否正确回填。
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

PORT = 6202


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
            seen.append((cmd, dlen, payload))
            if cmd == CMD_CALIB_START:
                conn.sendall(build_ack(cmd, serial, 0, CAL_STATE_WAIT_ZERO))
            elif cmd == CMD_CALIB_POINT:
                pt = payload[1]
                st = CAL_STATE_WAIT_FULL if pt == CAL_POINT_ZERO else CAL_STATE_DONE
                conn.sendall(build_ack(cmd, serial, 0, st, meas_v=1.0, adc_code=round(1.0 / 0.00015625)))
            elif cmd == CMD_CALIB_ABORT:
                conn.sendall(build_ack(cmd, serial, 0, CAL_STATE_IDLE))


def pump(app, ms):
    """跑事件循环 ms 毫秒"""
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
    win.resize(1180, 780)

    print("=== 板卡通信调试窗口 端到端自检（新协议）===")

    # 1. 连接
    win.addr_edit.setText(f"127.0.0.1:{PORT}")
    win.connect_board()
    pump(app, 200)
    assert win._client is not None, "连接失败"
    print(f"[OK] 连接成功，状态按钮 = {win.state_lbl.text()}")

    # 2. CALIB_START 通道1
    win.ch_combo.setCurrentIndex(0)      # 通道1
    win.calib_start()
    pump(app, 300)
    st0 = win.table.item(0, 4).text()
    print(f"[OK] CALIB_START → 表格状态 = {st0!r}")
    assert "成功" in st0, f"CALIB_START 应成功，实际 {st0}"
    assert "等待采集零点" in win.cal_state_lbl.text(), win.cal_state_lbl.text()

    # 3. CALIB_POINT 零点
    win.calib_point(CAL_POINT_ZERO)
    pump(app, 300)
    st1 = win.table.item(1, 4).text()
    print(f"[OK] CALIB_POINT(零点) → 表格状态 = {st1!r}")
    assert "成功" in st1, f"零点采集应成功，实际 {st1}"
    assert "等待采集满量程" in win.cal_state_lbl.text(), win.cal_state_lbl.text()

    # 4. CALIB_POINT 满量程
    win.calib_point(CAL_POINT_FULL)
    pump(app, 300)
    st2 = win.table.item(2, 4).text()
    print(f"[OK] CALIB_POINT(满量程) → 表格状态 = {st2!r}")
    assert "成功" in st2, f"满量程采集应成功，实际 {st2}"
    assert "校准完成" in win.cal_state_lbl.text(), win.cal_state_lbl.text()

    # 5. CALIB_ABORT
    win.calib_abort()
    pump(app, 300)
    st3 = win.table.item(3, 4).text()
    print(f"[OK] CALIB_ABORT → 表格状态 = {st3!r}")
    assert "成功" in st3, f"ABORT 应成功，实际 {st3}"
    assert "空闲" in win.cal_state_lbl.text(), win.cal_state_lbl.text()

    # 6. 数据域长度校验
    print("\n[结果] 板卡收到的命令与数据域：")
    for cmd, dlen, payload in seen:
        print(f"    0x{cmd:02X}  数据域 {dlen} 字节  {payload.hex(' ')}")
    by_cmd = {}
    for cmd, dlen, payload in seen:
        by_cmd.setdefault(cmd, []).append((dlen, payload))
    assert by_cmd[CMD_CALIB_START][0][0] == 1, "CALIB_START 数据域应为 1 字节"
    assert all(d == 2 for d, _ in by_cmd[CMD_CALIB_POINT]), "CALIB_POINT 数据域应为 2 字节"
    assert by_cmd[CMD_CALIB_ABORT][0][0] == 0, "CALIB_ABORT 数据域应为空"
    print("[OK] 数据域长度符合新协议（1 / 2 / 0 字节）")

    # 7. 换通道警告
    win.ch_combo.setCurrentIndex(2)      # 切到通道3
    win.calib_point(CAL_POINT_ZERO)
    pump(app, 300)
    log = win.log_text.toPlainText()
    assert "请先发 CALIB_START" in log, "换通道后应提示先发 CALIB_START"
    print("[OK] 换通道后提示「请先发 CALIB_START」")

    win.close()
    stop.set()
    srv.close()
    print("\n=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
