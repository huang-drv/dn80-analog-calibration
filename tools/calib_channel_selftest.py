r"""
验证「当前校准通道」的追踪与提示。

覆盖：
  1. CALIB_START 后通道被锁定，界面大字号指示器显示该通道
  2. 换通道（重新 CALIB_START）→ 指示器跟着变，阶段回到「等待零点」
  3. 采完零点 → 阶段变成「等待满量程」
  4. 通道不匹配时（CALIB_START 通道1，却发 CALIB_POINT 通道3）→ 报状态错乱
  5. CALIB_ABORT → 回到空闲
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

PORT = 6204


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
            seen.append((cmd, payload))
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

    print("=== 当前校准通道 追踪自检 ===")

    win.addr_edit.setText(f"127.0.0.1:{PORT}")
    win.connect_board()
    pump(app, 200)

    # 1. 空闲态
    print(f"[1] 空闲 → 指示器 = {win.cur_ch_lbl.text()!r}")
    assert "空闲" in win.cur_ch_lbl.text(), "未开始时应显示空闲"

    # 2. CALIB_START 通道1
    win.ch_combo.setCurrentIndex(0)          # 通道1
    win.calib_start()
    pump(app, 300)
    print(f"[2] CALIB_START(通道1) → 指示器 = {win.cur_ch_lbl.text()!r}")
    print(f"    阶段 = {win.cur_stage_lbl.text()!r}")
    assert "通道 1" in win.cur_ch_lbl.text(), f"应显示通道1，实际 {win.cur_ch_lbl.text()!r}"
    assert "等待采集零点" in win.cur_stage_lbl.text(), win.cur_stage_lbl.text()
    assert "0V" in win.cur_hint_lbl.text(), f"应提示接 0V，实际 {win.cur_hint_lbl.text()!r}"

    # 3. 采零点 → 阶段变「等待满量程」
    win.calib_point(CAL_POINT_ZERO)
    pump(app, 300)
    print(f"[3] 采零点 → 指示器 = {win.cur_ch_lbl.text()!r}")
    print(f"    阶段 = {win.cur_stage_lbl.text()!r}")
    assert "等待采集满量程" in win.cur_stage_lbl.text(), win.cur_stage_lbl.text()
    assert "10V" in win.cur_hint_lbl.text(), f"应提示接 10V，实际 {win.cur_hint_lbl.text()!r}"

    # 4. 采满量程 → 完成
    win.calib_point(CAL_POINT_FULL)
    pump(app, 300)
    print(f"[4] 采满量程 → 阶段 = {win.cur_stage_lbl.text()!r}")
    assert "校准完成" in win.cur_stage_lbl.text(), win.cur_stage_lbl.text()

    # 5. 换通道：重新 CALIB_START(通道3) → 指示器跟着变，阶段回「等待零点」
    win.ch_combo.setCurrentIndex(2)          # 通道3
    win.calib_start()
    pump(app, 300)
    print(f"[5] CALIB_START(通道3) → 指示器 = {win.cur_ch_lbl.text()!r}")
    print(f"    阶段 = {win.cur_stage_lbl.text()!r}")
    assert "通道 3" in win.cur_ch_lbl.text(), f"应显示通道3，实际 {win.cur_ch_lbl.text()!r}"
    assert "等待采集零点" in win.cur_stage_lbl.text(), "换通道后零点要重采"
    assert "压力给定" in win.cur_ch_lbl.text(), "应显示通道3 的物理名称"

    # 6. 通道错乱：切到通道1（下拉框），但板卡锁定通道3 → 发 CALIB_POINT 通道1
    win.ch_combo.setCurrentIndex(0)          # 下拉框切回通道1
    pump(app, 100)
    log = win.log_text.toPlainText()
    assert "板卡仍锁定" in log, "切换下拉框时应提示与锁定通道的差异"
    print("[6] 切下拉框到通道1 → 已提示与锁定通道(通道3)的差异")

    win.calib_point(CAL_POINT_ZERO)
    pump(app, 300)
    row_txt = win.table.item(win.table.rowCount() - 1, 4).text()
    print(f"[6] 发 CALIB_POINT(通道1) → 表格状态 = {row_txt!r}")
    assert "错乱" in row_txt or "不一致" in row_txt, f"应报通道错乱，实际 {row_txt!r}"
    print("[OK] 通道错乱被识别并报告")

    # 7. CALIB_ABORT → 回到空闲
    win.calib_abort()
    pump(app, 300)
    print(f"[7] CALIB_ABORT → 指示器 = {win.cur_ch_lbl.text()!r}")
    assert "空闲" in win.cur_ch_lbl.text(), "中止后应回到空闲"

    # 8. 板卡侧确认收到的通道号
    print("\n[结果] 板卡收到的命令：")
    for cmd, payload in seen:
        print(f"    0x{cmd:02X}  {payload.hex(' ')}")

    win.close()
    stop.set()
    srv.close()
    print("\n=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
