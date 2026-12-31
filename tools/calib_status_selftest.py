r"""
校准模式【状态标签】自检（离线）。

【背景 —— 一个真实的界面 bug】
校准明明成功了，通道状态标签却显示【已中断】。

原因：ui/main_window.py 的 on_channel_finished() 里原来写的是
    if stopped or not results:
        status_label.setText("已中断")

而【校准】模式只做 CALIB_START/POINT/ABORT，【不跑电压扫描】，
所以 results 必然是空的 —— 于是被误判成「已中断」。

修正后的判定：
    stopped=True              → 真的被中断      → 显示「已中断」
    stopped=False + 无 results → 校准模式正常完成 → 显示「校准完成」
    err_msg 以 [校准失败] 开头  → 校准失败        → 显示「校准失败」

本脚本用假的 UI 对象跑一遍 on_channel_finished()，
验证这三种情况的标签文字都正确。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from core.constants import CALIB_FAIL, GROUP_AI  # noqa: E402


def main():
    app = QApplication.instance() or QApplication([])

    # 直接测判定逻辑：把 main_window 里的分支抽成可测函数太重，
    # 这里用真实窗口对象跑一遍 on_channel_finished。
    from ui.main_window import FiveChannelAIMainWindow

    win = FiveChannelAIMainWindow()
    ch_id = 0

    def label_text() -> str:
        return win.ch_status_labels[ch_id].text()

    print("=== 校准模式状态标签自检 ===")

    # ---- 1. 校准模式正常完成：stopped=False，results 为空 ----
    win.on_channel_finished(GROUP_AI, ch_id, [], False, "")
    txt = label_text()
    print(f"[1] 校准成功 → 标签 = {txt!r}")
    assert txt == "校准完成", \
        f"校准成功时标签应为「校准完成」，实际 {txt!r}"
    print("[OK] 校准成功不再显示「已中断」")

    # ---- 2. 真的被手动停止 ----
    win.on_channel_finished(GROUP_AI, ch_id, [], True, "")
    txt = label_text()
    print(f"[2] 手动停止 → 标签 = {txt!r}")
    assert txt == "已中断", f"手动停止时标签应为「已中断」，实际 {txt!r}"
    print("[OK] 手动停止仍显示「已中断」")

    # ---- 3. 校准失败（不是通信错误）----
    win.on_channel_finished(GROUP_AI, ch_id, [], False, CALIB_FAIL + "板卡校准失败")
    txt = label_text()
    print(f"[3] 校准失败 → 标签 = {txt!r}")
    assert txt == "校准失败", f"校准失败时标签应为「校准失败」，实际 {txt!r}"
    print("[OK] 校准失败显示「校准失败」，不是「通信错误」")

    # ---- 4. 精度测试正常完成（有 results）----
    #      要给多个点，否则 INL/线性度算不出来（单点无法做线性拟合）
    results = []
    for i, v in enumerate([0.0, 2.0, 4.0, 6.0, 8.0, 10.0], start=1):
        results.append({
            "idx": i, "set_v": v, "dmm_v": v, "board_v": v + 0.0001,
            "board_v_raw": v + 0.0001, "abs_err_mv": 0.1, "rel_err_pct": 0.01,
            "settle_ms": 100, "stable": True, "pass": True,
        })
    win.on_channel_finished(GROUP_AI, ch_id, results, False, "")
    txt = label_text()
    print(f"[4] 精度测试通过 → 标签 = {txt!r}")
    assert "PASS" in txt, f"精度测试通过时标签应含 PASS，实际 {txt!r}"
    print("[OK] 精度测试路径不受影响")

    win.close()
    print("\n=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
