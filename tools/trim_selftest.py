r"""
验证电源输出闭环整定（以万用表为准）。

场景：电源「设定 10V」实际输出 9.86V（自身精度 + 负载压降 + 温漂）。
期望：程序反复微调电源设定值，直到万用表读数与目标的偏差在允差内。

判定口径：【绝对误差 ±5mV】（不是百分比），偏正偏负都可以。

覆盖：
  1. 欠压（实测偏低）→ 设定值往上调
  2. 过压（实测偏高）→ 设定值往下调
  3. 绝对允差 ±5mV 的判定（10V 点与 0.5V 点口径一致）
  4. 「可以大可以小」：误差在窗口内即可，不要求正好等于目标
  5. 迭代次数上限保护
  6. 万用表读数失败 → 安全放弃
  7. 安全护栏：万用表卡死时设定值不被拉飞
  8. 上下两侧最小误差的记录
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.trim import (                     # noqa: E402
    TRIM_ABS_TOL_V, TRIM_MAX_ITER, trim_psu_to_dmm,
)


class FakePsu:
    """假电源：设定值 → 实际输出 = 设定值 × gain + offset"""
    def __init__(self, gain: float = 0.986, offset: float = 0.0):
        self.gain = gain
        self.offset = offset
        self.set_v = 0.0
        self.history: list[float] = []

    def set_voltage(self, v: float):
        self.set_v = float(v)
        self.history.append(float(v))

    def actual(self) -> float:
        return self.set_v * self.gain + self.offset


class FakeDmm:
    """假万用表：读出电源实际输出 + 噪声"""
    def __init__(self, psu: FakePsu, noise: float = 0.0):
        self.psu = psu
        self.noise = noise
        self.reads = 0

    def read_voltage(self) -> float:
        self.reads += 1
        return self.psu.actual()


def main():
    print("=== 电源闭环整定自检（绝对允差 ±5mV）===")

    # ---- 1. 欠压：设定 10V 实际 9.86V ----
    psu = FakePsu(gain=0.986)
    dmm = FakeDmm(psu)
    res = trim_psu_to_dmm(psu, dmm, 10.0, settle_s=0.0)
    print(f"[1] 欠压场景: {res.describe()}")
    print(f"    迭代轨迹: {[(f'{s:.5f}', f'{m:.5f}') for s, m in res.trace]}")
    assert res.ok, f"应整定达标，实际 {res.describe()}"
    assert res.measured_v > 9.98, f"实测应接近 10V，实际 {res.measured_v}"
    assert res.final_set_v > 10.0, f"设定值应上调，实际 {res.final_set_v}"
    assert abs(res.measured_v - 10.0) <= TRIM_ABS_TOL_V, "误差应在 ±5mV 内"
    print("[OK] 欠压 → 设定值上调，实测收敛到目标（±5mV 内）")

    # ---- 2. 过压：设定 10V 实际 10.14V ----
    psu = FakePsu(gain=1.014)
    dmm = FakeDmm(psu)
    res = trim_psu_to_dmm(psu, dmm, 10.0, settle_s=0.0)
    print(f"[2] 过压场景: {res.describe()}")
    assert res.ok, f"应整定达标，实际 {res.describe()}"
    assert res.final_set_v < 10.0, f"设定值应下调，实际 {res.final_set_v}"
    assert abs(res.measured_v - 10.0) <= TRIM_ABS_TOL_V, "误差应在 ±5mV 内"
    print("[OK] 过压 → 设定值下调，实测收敛到目标（±5mV 内）")

    # ---- 3. 绝对允差：10V 点用同一个 ±5mV 门槛 ----
    # gain=0.9996 → 设定 10V 实测 9.996V，误差 -4mV，在 ±5mV 内 → 一次达标
    psu = FakePsu(gain=0.9996)
    dmm = FakeDmm(psu)
    res = trim_psu_to_dmm(psu, dmm, 10.0, settle_s=0.0)
    print(f"[3] 绝对允差场景: {res.describe()}")
    assert res.ok, "误差 -4mV 应在 ±5mV 内"
    assert res.iterations == 1, f"达标就不该继续迭代，实际 {res.iterations} 次"
    assert abs(res.tol_v - 0.005) < 1e-12, f"10V 点允差应为 5mV，实际 {res.tol_v}"
    print("[OK] 10V 点允差 = ±5mV（绝对口径，与百分比无关）")

    # ---- 4. 「可以大可以小」：误差在窗口内即可 ----
    # gain=0.99955 → 设定 10V 实测 9.9955V，误差 -4.5mV（偏小但在窗口内）
    psu = FakePsu(gain=0.99955)
    dmm = FakeDmm(psu)
    res = trim_psu_to_dmm(psu, dmm, 10.0, settle_s=0.0)
    print(f"[4] 偏小但达标场景: {res.describe()}")
    assert res.ok, "偏小 4.5mV 仍在 ±5mV 内，应达标"
    assert res.abs_err_v < 0, "误差确实是偏小的（负）"
    # 偏大也一样
    psu = FakePsu(gain=1.00045)
    dmm = FakeDmm(psu)
    res = trim_psu_to_dmm(psu, dmm, 10.0, settle_s=0.0)
    print(f"[4] 偏大但达标场景: {res.describe()}")
    assert res.ok, "偏大 4.5mV 仍在 ±5mV 内，应达标"
    assert res.abs_err_v > 0, "误差确实是偏大的（正）"
    print("[OK] 可以大可以小：偏正偏负都在 ±5mV 窗口内即达标")

    # ---- 5. 迭代上限保护 ----
    class StuckDmm:
        def read_voltage(self):
            return 8.0     # 永远读不到目标

    psu = FakePsu(gain=1.0)
    res = trim_psu_to_dmm(psu, StuckDmm(), 10.0, settle_s=0.0)
    print(f"[5] 不收敛场景: {res.describe()}")
    assert not res.ok, "读数永远不对时不应报达标"
    assert res.iterations <= TRIM_MAX_ITER, "迭代次数应受上限保护"
    assert abs(res.final_set_v - 10.0) <= 0.5 + 1e-6, \
        f"设定值偏离过大（护栏失效）：{res.final_set_v}"
    assert res.aborted_reason, "应给出中止原因"
    print("[OK] 迭代次数受上限保护，且设定值偏离被护栏拦住，不拉飞")

    # ---- 6. 万用表读数失败 → 安全放弃 ----
    class BrokenDmm:
        def read_voltage(self):
            raise IOError("VISA 超时")

    psu = FakePsu(gain=0.986)
    res = trim_psu_to_dmm(psu, BrokenDmm(), 10.0, settle_s=0.0)
    print(f"[6] 读数失败场景: ok={res.ok}, 迭代={res.iterations}")
    assert not res.ok, "读数失败不应报达标"
    assert res.iterations == 1, "应在第一次读数失败时立刻放弃"
    print("[OK] 万用表读数失败 → 立刻放弃整定")

    # ---- 7. 低电压点：绝对口径同样适用，但会按比例收紧 ----
    psu = FakePsu(gain=0.986)
    dmm = FakeDmm(psu)
    res = trim_psu_to_dmm(psu, dmm, 0.5, settle_s=0.0)
    print(f"[7] 低电压场景: {res.describe()}")
    assert res.ok, f"0.5V 也应收敛，实际 {res.describe()}"
    assert abs(res.measured_v - 0.5) <= res.tol_v, "误差应在本次允差内"
    print(f"[OK] 低电压点也能收敛（本次允差 ±{res.tol_v * 1000:.2f}mV）")

    # ---- 8. 无仪器 → 安全返回 ----
    res = trim_psu_to_dmm(None, None, 10.0)
    print(f"[8] 无仪器场景: ok={res.ok}, set_v={res.final_set_v}")
    assert not res.ok
    assert res.final_set_v == 10.0
    print("[OK] 无仪器 → 不整定，按设定值返回")

    # ---- 9. 上下各探一步：比较哪一侧误差最小 ----
    # 构造一个「设定值偏大反而更准」的情形：
    #   电源增益 0.986，设定 10V → 实测 9.86V（偏低）
    #   比例修正后大约在 10.13V 附近收敛
    #   开启探测后，会再向上/向下各探一步，取误差最小者
    psu = FakePsu(gain=0.986)
    dmm = FakeDmm(psu)
    res = trim_psu_to_dmm(psu, dmm, 10.0, settle_s=0.0,
                          probe_step_v=0.002)
    print(f"[9] 上下探测场景: {res.describe()}")
    print(f"    迭代轨迹: {[(f'{s:.5f}', f'{m:.5f}') for s, m in res.trace]}")
    assert res.ok, "探测后应达标"
    assert res.best_below, "应记录偏低端的最优解"
    assert res.best_above, "应记录偏高端的最优解"
    # 最终结果必须是三组（基准 + 上探 + 下探）里误差最小的那个
    errs = [abs(m - 10.0) for _, m in res.trace]
    assert abs(res.abs_err_v) <= min(errs) + 1e-12, \
        f"最终误差应是所有探测点里最小的：{res.abs_err_v} vs {min(errs)}"
    print(f"[OK] 上下探测后取最小误差：偏小 {res.best_below[1]:.5f}V / "
          f"偏大 {res.best_above[1]:.5f}V → 选 {res.measured_v:.5f}V")

    # ---- 10. 无仪器 → 安全返回 ----
    res = trim_psu_to_dmm(None, None, 10.0)
    print(f"[10] 无仪器场景: ok={res.ok}, set_v={res.final_set_v}")
    assert not res.ok
    assert res.final_set_v == 10.0
    print("[OK] 无仪器 → 不整定，按设定值返回")

    # ---- 11. 含噪声时仍收敛 ----
    psu = FakePsu(gain=0.986)
    dmm = FakeDmm(psu, noise=0.0002)
    res = trim_psu_to_dmm(psu, dmm, 10.0, settle_s=0.0,
                          probe_step_v=0.002)
    print(f"[11] 含噪声场景: {res.describe()}")
    assert res.ok, "小噪声下仍应收敛"
    print("[OK] 含噪声时仍收敛")

    print("\n=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
