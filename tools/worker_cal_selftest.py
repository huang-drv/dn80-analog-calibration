r"""
验证 worker 的板卡校准流程（按「测试模式」调度）。

覆盖两种模式：
  1. 【校准】(MODE_CALIBRATE)
     → 只做板卡校准：CALIB_START → POINT×2 → ABORT，不做精度测试
  2. 【校+精】(MODE_CAL_THEN_PREC)
     → 先板卡校准，再接着做精度测试

并校验新协议的数据域长度（1 / 2 / 0 字节）、操作员接线提示、
以及「校+精」模式下精度测试确实被执行。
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

from core.board import BoardSession               # noqa: E402
from core.board_proto import (                   # noqa: E402
    CAL_POINT_FULL, CAL_POINT_ZERO, CAL_STATE_DONE, CAL_STATE_IDLE,
    CAL_STATE_WAIT_FULL, CAL_STATE_WAIT_ZERO,
    CMD_CALIB_ABORT, CMD_CALIB_POINT, CMD_CALIB_START,
    FRAME_HEAD1, HEADER_LEN,
)
from core.constants import (                     # noqa: E402
    MODE_CALIBRATE, MODE_CAL_THEN_PREC, MODE_PRECISION,
)
from core.worker import ChannelTestWorker         # noqa: E402

PORT = 6206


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
                conn.sendall(build_ack(cmd, serial, 0, st))
            elif cmd == CMD_CALIB_ABORT:
                conn.sendall(build_ack(cmd, serial, 0, CAL_STATE_IDLE))


def run_mode(mode: str, port: int):
    """跑一个模式，返回 (logs, finished, points, prompts, seen)"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    stop = threading.Event()
    seen: list = []
    threading.Thread(target=fake_board, args=(srv, stop, seen), daemon=True).start()

    app = QApplication.instance() or QApplication([])

    session = BoardSession()
    session.ensure_connected(f"127.0.0.1:{port}")

    ch_cfg = {"id": 0, "name": "P1传感器", "start_v": 0.01, "stop_v": 10.0,
              "step_v": 1.0, "tol_mv": 10.0, "curr_limit": 0.05, "parse_key": "P1"}
    params = {
        "sn": "SELFTEST", "group": "AI",
        "psu_mode": "LAN", "psu_addr": "", "psu_usb_iface": "USBTMC", "psu_baudrate": None,
        "dmm_mode": "LAN", "dmm_addr": "", "dmm_usb_iface": "USBTMC", "dmm_baudrate": None,
        "brd_ip": f"127.0.0.1:{port}",
        "min_delay_ms": 100, "stab_tol_mv": 0.2,
        "sim_instruments": True,     # 不连真实电源 / 万用表
        "sim_fault": False,
        "cal_mode": mode,
        "do_calibrate": mode in (MODE_CALIBRATE, MODE_CAL_THEN_PREC),
        "cal_then_precision": (mode == MODE_CAL_THEN_PREC),
        "cal_to_precision_delay_s": 0.2,
    }

    worker = ChannelTestWorker(ch_cfg, params, board_session=session)
    logs: list = []
    finished: list = []
    points: list = []

    worker.log_msg.connect(logs.append)
    worker.channel_finished.connect(lambda *a: finished.append(a))
    worker.point_measured.connect(lambda *a: points.append(a))

    worker.start()
    end = time.perf_counter() + 20
    while worker.isRunning() and time.perf_counter() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()

    session.close()
    stop.set()
    srv.close()
    return logs, finished, points, seen


def main():
    print("=== worker 板卡校准流程自检（按测试模式调度）===")

    # ================= 模式 1：【校准】 =================
    print("\n---------- 模式：【校准】(MODE_CALIBRATE) ----------")
    logs, finished, points, seen = run_mode(MODE_CALIBRATE, PORT)

    for line in logs:
        print("   ", line)

    assert finished, "worker 未结束"
    group, ch_id, results, stopped, err = finished[0]
    print(f"[结果] stopped={stopped} err={err!r} results={len(results)}")
    assert stopped is False, f"应正常结束，实际 stopped={stopped} err={err}"
    assert len(results) == 0, f"【校准】模式不应有精度测试点，实际 {len(results)}"
    assert len(points) == 0, "【校准】模式不应上报测量点"
    # 不再弹窗等待人工确认：worker 跑完就结束，没有被卡住
    print("[OK] 【校准】模式：只做校准，不做精度测试")

    # 日志里应有零点 / 满量程的处理说明（不弹窗）
    log_text = "\n".join(logs)
    assert "零点采集" in log_text, "日志应说明零点如何处理"
    assert "满量程点" in log_text, "日志应说明满量程点如何处理"
    print("[OK] 校准过程自动完成，日志里有零点/满量程说明，无弹窗")

    # 数据域长度（新协议关键）
    print("[结果] 板卡收到的命令与数据域：")
    for cmd, dlen, payload in seen:
        print(f"    0x{cmd:02X}  数据域 {dlen} 字节  {payload.hex(' ')}")

    cmds = [c for c, _, _ in seen]
    assert cmds.count(CMD_CALIB_START) == 1, "应有 1 次 CALIB_START"
    assert cmds.count(CMD_CALIB_POINT) == 2, "应有 2 个校准点（零点 + 满量程）"
    assert cmds.count(CMD_CALIB_ABORT) == 1, "应有 1 次 CALIB_ABORT"
    assert cmds.index(CMD_CALIB_START) < cmds.index(CMD_CALIB_POINT), \
        "CALIB_START 应在 CALIB_POINT 之前"

    start_dlens = [d for c, d, _ in seen if c == CMD_CALIB_START]
    point_dlens = [d for c, d, _ in seen if c == CMD_CALIB_POINT]
    abort_dlens = [d for c, d, _ in seen if c == CMD_CALIB_ABORT]
    assert start_dlens == [1], f"CALIB_START 数据域应为 1 字节，实际 {start_dlens}"
    assert point_dlens == [2, 2], f"CALIB_POINT 数据域应为 2 字节，实际 {point_dlens}"
    assert abort_dlens == [0], f"CALIB_ABORT 数据域应为空，实际 {abort_dlens}"
    print("[OK] 数据域长度符合新协议（1 / 2 / 0 字节）")

    pts = [p for c, _, p in seen if c == CMD_CALIB_POINT]
    assert pts[0][0] == 1, "通道号应为 1"
    assert pts[0][1] == CAL_POINT_ZERO, "第一个点应是零点"
    assert pts[1][1] == CAL_POINT_FULL, "第二个点应是满量程"
    assert len(pts[0]) == 2, "CALIB_POINT 数据域里不应有电压"
    print("[OK] 校准点只带通道号+点类型，不带电压")

    # ================= 模式 2：【校+精】 =================
    print("\n---------- 模式：【校+精】(MODE_CAL_THEN_PREC) ----------")
    logs2, finished2, points2, seen2 = run_mode(MODE_CAL_THEN_PREC, PORT + 1)

    for line in logs2:
        print("   ", line)

    assert finished2, "worker 未结束"
    group2, ch_id2, results2, stopped2, err2 = finished2[0]
    print(f"[结果] stopped={stopped2} err={err2!r} results={len(results2)} "
          f"points={len(points2)}")
    assert stopped2 is False, f"应正常结束，实际 stopped={stopped2} err={err2}"

    # 校准部分仍然完整执行
    cmds2 = [c for c, _, _ in seen2]
    assert cmds2.count(CMD_CALIB_START) == 1, "【校+精】也应先做板卡校准"
    assert cmds2.count(CMD_CALIB_POINT) == 2, "【校+精】也应采 2 个校准点"
    print("[OK] 【校+精】模式：先做板卡校准（无弹窗，自动完成）")

    # 然后做精度测试（应有测量点）
    print(f"[结果] 精度测试点 = {len(results2)} 个")
    assert len(results2) > 0, "【校+精】模式应继续做精度测试"
    assert len(points2) > 0, "【校+精】模式应上报测量点"
    print("[OK] 【校+精】模式：校准后自动接着做精度测试")

    print("\n=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
