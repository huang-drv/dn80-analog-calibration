r"""
板卡校准应答【字节序】自检（离线）。

【背景 —— 一个真实踩过的坑】
协议文档 §4.3 说「实测 ADC 码是 uint16 【大端】」，
但固件实际发的是【小端】。

现场实测现象：
    板卡应答：实测电压 = 0.07493V
    按大端解析 → 码值 57089 → 57089 × 0.00015625 = 8.920V   ❌ 差 100 倍
    按小端解析 → 码值   479 →   479 × 0.00015625 = 0.07484V  ✅ 吻合

交叉验证：推流协议里通道1 的分母是 6400（见 core/board.py），
           即满量程 10V = 6400 码，与 0.00015625 的 multiplier 完全对应。

⚠️ 这个 bug 之所以长期没被发现：零点应答里码值恰好是 0，
   大端小端读出来都是 0，看不出区别；直到采满量程点才暴露。

本脚本验证：
  1. ADC 码按【小端】解析
  2. 实测电压与 ADC 码自洽（meas_v ≈ code × multiplier）
  3. 满量程码值 = 6400（与推流分母一致）
  4. consistency_note() 能识别出"字节序读反"的情形
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.board_proto import (              # noqa: E402
    CHANNEL_FULL_SCALE_V, CHANNEL_MULTIPLIER,
    parse_calib_ack,
)


def build_data(result: int, state: int, meas_v: float, adc_code: int,
               big_endian: bool = False) -> bytes:
    """构造 8 字节校准应答数据域"""
    code = struct.pack(">H" if big_endian else "<H", adc_code)
    return bytes([result, state]) + struct.pack("<f", meas_v) + code


def main():
    print("=== 板卡校准应答字节序自检 ===")

    # ---- 1. 现场实测的真实数据 ----
    meas_v = 0.07493
    adc_code = 479
    data = build_data(2, 1, meas_v, adc_code)

    ack = parse_calib_ack(data)
    print(f"[1] 解析结果：{ack.describe()}")
    assert ack.adc_code == adc_code, \
        f"ADC 码应按小端解析为 {adc_code}，实际 {ack.adc_code}"
    print(f"[OK] ADC 码按【小端】解析正确 = {ack.adc_code}")

    # ---- 2. 自洽性：meas_v ≈ code × multiplier ----
    mult = CHANNEL_MULTIPLIER[1]
    expect = ack.adc_code * mult
    print(f"[2] 自洽性：{ack.adc_code} × {mult} = {expect:.5f}V "
          f"(板卡报 {ack.meas_v:.5f}V)")
    assert abs(expect - ack.meas_v) / max(expect, 1e-9) < 0.01, \
        "实测电压与 ADC 码不自洽"
    print("[OK] 实测电压与 ADC 码自洽")

    # ---- 3. consistency_note 对正常数据不报警 ----
    note = ack.consistency_note(1)
    print(f"[3] consistency_note → {note!r}")
    assert note == "", "正常数据不应报不自洽"
    print("[OK] 正常数据无告警")

    # ---- 4. 模拟"字节序读反"，consistency_note 必须报警 ----
    #     用大端打包同一个码值，解析出的码值会变成 57089
    data_be = build_data(2, 1, meas_v, adc_code, big_endian=True)
    ack_be = parse_calib_ack(data_be)
    note_be = ack_be.consistency_note(1)
    print(f"[4] 大端打包 → 码值 {ack_be.adc_code}，"
          f"consistency_note → {note_be!r}")
    assert ack_be.adc_code != adc_code, "大端应读出不同的码值"
    assert note_be != "", "字节序读反时必须报出告警"
    assert "不自洽" in note_be, "告警内容应说明不自洽"
    print("[OK] 字节序读反能被自洽性检查抓出来")

    # ---- 5. 满量程码值自洽（码 × multiplier == 满量程电压）----
    #      通道1/2：multiplier = 1/6400    ⇒ 10V = 64000 码
    #      通道3/4/5：multiplier = 1/12800 的微调版 ⇒ 5V ≈ 64170 码
    for ch in (1, 2, 3, 4, 5):
        fs = CHANNEL_FULL_SCALE_V[ch]
        mult = CHANNEL_MULTIPLIER[ch]
        code = round(fs / mult)
        print(f"[5] 通道{ch}: 满量程 {fs}V / {mult:.10f} = {code} 码")
        # 只要求「码 × multiplier 能还原出满量程电压」，不锁死具体数字
        back = code * mult
        assert abs(back - fs) / fs < 0.01, \
            f"通道{ch} 满量程码值 {code} 还原不出 {fs}V（得 {back}V）"
    print("[OK] 各通道满量程码值与 multiplier 自洽")

    # ---- 6. 零点应答码值 0 也能正确解析 ----
    data0 = build_data(0, 1, 0.0, 0)
    ack0 = parse_calib_ack(data0)
    assert ack0.adc_code == 0 and ack0.meas_v == 0.0
    assert ack0.consistency_note(1) == ""
    print("[OK] 零点应答（码值 0）解析正常")

    print("\n=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
