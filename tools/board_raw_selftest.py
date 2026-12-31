r"""
验证「板卡网口打印的数据不被美化」。

【要求】
精度测试时显示的板卡数据，必须是板卡【原样推上来】的内容：
    data: %8.5f,%8.5f,%8.5f,%8.5f,%8.5f\r\n
不能被重新排版、补零、改分隔符 —— 那样显示的就不是板卡真实发的内容。

【覆盖】
  1. latest_raw() 返回板卡原始字节（保留 data: 前缀、空格补零、逗号分隔）
  2. 原始字节与板卡实际发出的完全一致（只去行尾 \r）
  3. latest() 解析出的数值与原始字节对应（数值本身不被改）
  4. 非数值行（心跳/调试信息）不影响原始数据
  5. 多帧连续推送时，原始数据跟随最新帧
"""
from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.board import BoardClient                      # noqa: E402

PORT = 6207

# 板卡推流的原始行（严格按固件格式：%8.5f 逗号分隔，末尾 \r\n）
RAW_LINES = [
    b"data:  9.86000, 9.86000, 4.95000, 4.95000, 2.47500\r\n",
    b"data: 10.00000,10.00000, 5.00000, 5.00000, 2.50000\r\n",
    b"data: 10.14000,10.14000, 5.07000, 5.07000, 2.53500\r\n",
]

# 心跳 / 调试行（非数值）—— 不应影响数据帧的解析
NOISE_LINE = b"debug: heartbeat 12345\r\n"


def fake_board(srv: socket.socket, stop: threading.Event):
    """假板卡：收到 run 后按固定间隔推流"""
    conn, _ = srv.accept()
    conn.settimeout(0.5)
    buf = b""

    while not stop.is_set():
        try:
            data = conn.recv(4096)
        except socket.timeout:
            data = b""
        except OSError:
            break
        if data:
            buf += data
            # 只关心有没有收到 run
            if b"run" in buf:
                buf = b""
                break

    # 开始推流
    i = 0
    while not stop.is_set():
        try:
            if i % 3 == 0 and i > 0:
                conn.sendall(NOISE_LINE)
            conn.sendall(RAW_LINES[i % len(RAW_LINES)])
        except OSError:
            break
        i += 1
        time.sleep(0.08)

    try:
        conn.close()
    except OSError:
        pass


def _strip_eol(line: bytes) -> bytes:
    """去掉行尾的 \r\n / \r（板卡报文以 \r\n 结尾）"""
    return line.rstrip(b"\r\n")


def main():
    print("=== 板卡原始数据保真自检（不做美化）===")

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", PORT))
    srv.listen(1)
    stop = threading.Event()
    threading.Thread(target=fake_board, args=(srv, stop), daemon=True).start()

    client = BoardClient("127.0.0.1", PORT)
    client.connect()
    # 板卡是被动应答型：必须显式发 run 才开始推流
    client.start_stream()

    # ---- 1. 等收到数据 ----
    deadline = time.perf_counter() + 5.0
    frame = None
    while time.perf_counter() < deadline:
        frame = client.latest()
        if frame:
            break
        time.sleep(0.05)
    assert frame, "未收到任何数据帧"
    print(f"[1] 收到数据帧: {frame}")

    # ---- 2. 原始字节必须是板卡原样推的内容 ----
    raw = client.latest_raw()
    print(f"[2] 原始报文: {raw!r}")
    assert raw, "latest_raw() 不应为空"

    # 原始报文必须以 "data:" 开头（保留前缀）
    assert raw.startswith(b"data:"), \
        f"原始报文应保留 data: 前缀，实际 {raw!r}"

    # 原始报文必须是板卡推过的某一行的【原样】（只允许去掉行尾 \r）
    matched = None
    for line in RAW_LINES:
        if raw == _strip_eol(line):
            matched = line
            break
    assert matched is not None, (
        f"原始报文与板卡发出的不一致（被美化了）：\n"
        f"  板卡发出: {[repr(_strip_eol(l)) for l in RAW_LINES]}\n"
        f"  实际收到: {raw!r}")

    # 关键：必须保留 %8.5f 的空格补零 和 逗号分隔
    assert b", " in raw or b"," in raw, "原始报文应保留逗号分隔"
    assert raw.count(b",") == 4, f"应是 5 个字段（4 个逗号），实际 {raw.count(b',')}"
    print(f"[OK] 原始报文与板卡发出的一致：{raw.decode()}")

    # ---- 3. 解析出的数值与原始字节对应（数值本身没被改）----
    parts = raw[len(b"data:"):].split(b",")
    parsed = [float(p) for p in parts]
    assert len(parsed) == 5
    # 找到 frame 对应的那一行
    for line in RAW_LINES:
        if _strip_eol(line) == raw:
            expect = [float(p) for p in _strip_eol(line)[len(b"data:"):].split(b",")]
            assert frame == expect[:5], (
                f"解析数值与原始字节不符：{frame} vs {expect[:5]}")
            print(f"[OK] 解析数值与原始字节一致: {frame}")
            break

    # ---- 4. 心跳行不影响数据（不应把原始数据冲掉）----
    time.sleep(0.4)
    raw2 = client.latest_raw()
    frame2 = client.latest()
    print(f"[4] 心跳后原始报文: {raw2!r}")
    assert raw2.startswith(b"data:"), \
        f"心跳行不应污染原始报文，实际 {raw2!r}"
    assert frame2 and len(frame2) == 5, "心跳行不应污染数据帧"
    print("[OK] 非数值行（心跳）不影响数据解析与原始报文")

    # ---- 5. 多帧连续推送，原始数据跟随最新帧 ----
    seen_raw = set()
    deadline = time.perf_counter() + 3.0
    while time.perf_counter() < deadline:
        r = client.latest_raw()
        if r:
            seen_raw.add(r)
        time.sleep(0.05)

    print(f"[5] 观察到的不同原始报文: {[r.decode() for r in seen_raw]}")
    assert len(seen_raw) > 1, "多帧推送时原始报文应跟随变化"

    # 每个观察到的原始报文都必须是板卡推过的原样
    valid = {_strip_eol(l) for l in RAW_LINES}
    for r in seen_raw:
        assert r in valid, f"出现了不在板卡报文里的原始数据：{r!r}"
    print(f"[OK] 全部 {len(seen_raw)} 个原始报文都是板卡原样，无美化")

    client.close()
    stop.set()
    srv.close()

    print("\n=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
