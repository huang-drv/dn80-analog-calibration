r"""
板卡通信调试的离线自检脚本（不需要真实板卡）。

起一个假的 TCP 服务器，模拟板卡（按新协议）：
  • 收到 CALIB_START(0x20) → 回「等待零点」状态
  • 收到 CALIB_POINT(0x21) → 回「等待满量程 / 校准完成」
  • 收到 CALIB_ABORT(0x22) → 回「空闲」

并校验【数据域长度】是否符合新协议：
  0x20 → 1 字节（仅通道号）
  0x21 → 2 字节（通道号 + 点类型）
  0x22 → 0 字节（空）

用法：
    .\.venv\Scripts\python.exe tools\board_selftest.py
"""
from __future__ import annotations

import socket
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.board import BoardClient                      # noqa: E402
from core.board_proto import (                           # noqa: E402
    CAL_POINT_FULL, CAL_POINT_ZERO, CAL_STATE_DONE, CAL_STATE_IDLE,
    CAL_STATE_WAIT_FULL, CAL_STATE_WAIT_ZERO,
    CHANNEL_MULTIPLIER,
    CMD_CALIB_ABORT, CMD_CALIB_POINT, CMD_CALIB_START,
    FRAME_HEAD1, HEADER_LEN,
)

PORT = 6201


def build_ack(cmd: int, serial: int, result: int, state: int,
              meas_v: float = 0.0, adc_code: int = 0) -> bytes:
    """
    构造一条校准类应答（8 字节数据域）。

    ⚠️ ADC 码用【小端】打包 —— 与固件实际行为一致。
       固件实测：实测电压 0.07493V 时码值 479，
       大端会读成 57089（= 8.92V），差 100 倍。
       （协议文档 §4.3 写的是大端，与固件不符。）
    """
    data = bytes([result, state]) + struct.pack("<f", meas_v) \
        + struct.pack("<H", adc_code)
    return bytes([FRAME_HEAD1, 0xAA, 0x01,
                  (len(data) >> 8) & 0xFF, len(data) & 0xFF,
                  serial & 0xFF, cmd & 0xFF]) + data


def fake_board(srv: socket.socket, stop: threading.Event, seen: list):
    """假板卡：按命令字回不同应答，并记录收到的数据域长度"""
    conn, _ = srv.accept()
    conn.settimeout(0.5)
    buf = b""
    print("  [假板卡] 客户端已连接")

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
            dlen = (buf[3] << 8) | buf[4]      # 大端
            total = HEADER_LEN + dlen
            if len(buf) < total:
                break
            raw = buf[:total]
            buf = buf[total:]

            serial = raw[5]
            cmd = raw[6]
            payload = raw[HEADER_LEN:HEADER_LEN + dlen]
            seen.append((cmd, dlen, payload))

            if cmd == CMD_CALIB_START:
                ch = payload[0]
                print(f"  [假板卡] CALIB_START 通道{ch}（数据域 {dlen} 字节）")
                conn.sendall(build_ack(cmd, serial, 0, CAL_STATE_WAIT_ZERO))

            elif cmd == CMD_CALIB_POINT:
                ch = payload[0]
                pt = payload[1]
                name = "零点" if pt == CAL_POINT_ZERO else "满量程"
                print(f"  [假板卡] CALIB_POINT 通道{ch} {name}（数据域 {dlen} 字节）")
                state = CAL_STATE_WAIT_FULL if pt == CAL_POINT_ZERO else CAL_STATE_DONE
                # ⚠️ 假板卡也要发【自洽】的数据：
                #    实测电压必须 == ADC 码 × multiplier，否则会被上位机的
                #    自洽性检查判为「字节序解析错误」。
                mult = CHANNEL_MULTIPLIER.get(ch, 0.00015625)
                meas_v = 1.0
                conn.sendall(build_ack(cmd, serial, 0, state,
                                       meas_v=meas_v,
                                       adc_code=round(meas_v / mult)))

            elif cmd == CMD_CALIB_ABORT:
                print(f"  [假板卡] CALIB_ABORT（数据域 {dlen} 字节）")
                conn.sendall(build_ack(cmd, serial, 0, CAL_STATE_IDLE))
            else:
                print(f"  [假板卡] 未知命令字 0x{cmd:02X}")

    try:
        conn.close()
    except Exception:
        pass


def main() -> int:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", PORT))
    srv.listen(1)
    stop = threading.Event()
    seen: list = []
    threading.Thread(target=fake_board, args=(srv, stop, seen), daemon=True).start()

    print(f"=== 板卡通信自检（假板卡 @127.0.0.1:{PORT}）===")

    client = BoardClient("127.0.0.1", PORT)
    client.connect()
    print("[测试] 已连接")

    # ---- 校准流程 ----
    print("\n[测试] 板卡校准：CALIB_START → POINT(零点) → POINT(满量程) → ABORT")
    ack = client.calib_start(1)
    print(f"[结果] {ack.describe()}")
    assert ack.ok and ack.state == CAL_STATE_WAIT_ZERO

    ack = client.calib_point(1, CAL_POINT_ZERO)
    print(f"[结果] {ack.describe()}")
    assert ack.ok and ack.state == CAL_STATE_WAIT_FULL

    ack = client.calib_point(1, CAL_POINT_FULL)
    print(f"[结果] {ack.describe()}")
    assert ack.ok and ack.state == CAL_STATE_DONE

    ack = client.calib_abort()
    print(f"[结果] {ack.describe()}")
    assert ack.ok and ack.state == CAL_STATE_IDLE
    print("[OK] 校准协议全流程正常")

    # ---- 数据域长度校验（新协议的关键）----
    print("\n[测试] 数据域长度校验")
    by_cmd = {}
    for cmd, dlen, payload in seen:
        by_cmd.setdefault(cmd, []).append((dlen, payload))

    assert by_cmd.get(CMD_CALIB_START) and by_cmd[CMD_CALIB_START][0][0] == 1, \
        "CALIB_START 数据域应为 1 字节"
    print(f"[OK] CALIB_START 数据域 = {by_cmd[CMD_CALIB_START][0][0]} 字节（仅通道号）")

    pts = by_cmd[CMD_CALIB_POINT]
    assert all(d == 2 for d, _ in pts), "CALIB_POINT 数据域应为 2 字节"
    assert pts[0][1][1] == CAL_POINT_ZERO, "第一个点应为零点(0)"
    assert pts[1][1][1] == CAL_POINT_FULL, "第二个点应为满量程(1)"
    print(f"[OK] CALIB_POINT 数据域 = {pts[0][0]} 字节（通道号+点类型），"
          f"点类型 {pts[0][1][1]} → {pts[1][1][1]}")

    assert by_cmd.get(CMD_CALIB_ABORT) and by_cmd[CMD_CALIB_ABORT][0][0] == 0, \
        "CALIB_ABORT 数据域应为空"
    print(f"[OK] CALIB_ABORT 数据域 = {by_cmd[CMD_CALIB_ABORT][0][0]} 字节（空）")

    # ---- 换通道：重新 CALIB_START ----
    print("\n[测试] 换通道：重新发 CALIB_START(通道3)")
    ack = client.calib_start(3)
    print(f"[结果] {ack.describe()}")
    assert ack.ok and ack.state == CAL_STATE_WAIT_ZERO, "换通道后状态应回到等待零点"

    # 假板卡是异步记录的，等它收到这一帧
    deadline = time.perf_counter() + 2.0
    while time.perf_counter() < deadline:
        if any(cmd == CMD_CALIB_START and payload[0] == 3
               for cmd, _, payload in seen):
            break
        time.sleep(0.02)

    starts = [p for c, _, p in seen if c == CMD_CALIB_START]
    assert starts[-1][0] == 3, f"CALIB_START 应带新通道号 3，实际 {starts[-1][0]}"
    print("[OK] 换通道后状态回到「等待零点」，零点需重采")

    client.close()
    stop.set()
    srv.close()

    print("\n=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
