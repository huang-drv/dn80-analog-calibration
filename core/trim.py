"""
电源输出闭环整定：让【万用表实测值】等于目标电压。

【为什么需要】
电源的「设定电压」不等于「实际输出电压」：
    - 电源自身有输出精度（2280S 约 ±0.05% + 读数位）
    - 负载回路有压降
    - 温度漂移
典型现象：设定 10.000V，实测 9.86V —— 差 140mV，远超 5mV 的判定阈值。

【做法：以万用表为准，上下微调找最小误差】
把「电源设定值」当作可调量，把「万用表读数」当作被控量。
先用比例修正把误差量级压下来，然后继续微调，
每一步都记录误差，最终取【误差最小】的那一组作为结果：

    1. 读万用表 → 得实测值 e = 实测 - 目标
    2. 记录这一组 (设定值, 实测值, 误差)
    3. 若 |e| <= 允差 → 达标，退出
    4. 否则按比例把设定值往误差反方向挪一步（阻尼 0.9）
    5. 重复

【为什么允许「可以大可以小」】
判定用的是【绝对误差 ±5mV】，不是百分比：
    - 目标 10V：|实测 - 10V| <= 0.005V  → 9.995 ~ 10.005 都算达标
    - 目标 0.5V：|实测 - 0.5V| <= 0.005V  → 0.495 ~ 0.505 都算达标
所以只要实测值落在这个窗口里就行，具体偏正偏负都可以 ——
这正是「以万用表为准」的意义：万用表读到什么就算什么。

【为什么不直接用百分比】
精度测试的判定阈值本身就是绝对值（通道配置里的 tol_mv，单位 mV），
所以整定也用绝对误差口径，两边一致才不会误判。

【安全】
    - 迭代次数有上限（默认 8 次），不会无限调
    - 单步修正量有上限（默认 1V），防止发散时把电压拉到离谱的值
    - 设定值相对原目标的偏离有上限（默认 0.5V），
      万用表卡死/断线时立刻放弃并把电压拉回
    - 任何一步万用表读数失败 → 立刻放弃整定，保持原设定值
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

# ==========================================
# 默认整定参数
# ==========================================
# 允许的【绝对】误差（V）：±0.005V = ±5mV
# 判定口径是绝对值，所以目标 10V 和目标 0.5V 用同一个门槛。
TRIM_ABS_TOL_V = 0.005

# 低电压时的相对收紧：目标 < 1V 时，门槛取
# min(绝对允差, 目标 × 该比例)，避免 5mV 在 0.5V 点上相当于 1%。
TRIM_REL_TOL_FLOOR = 0.005

# 迭代次数上限
TRIM_MAX_ITER = 8

# 单步修正量上限（V）—— 防止发散时把电压拉飞
TRIM_MAX_STEP_V = 1.0

# 设定值相对原始目标的最大允许偏离（V）
# 安全护栏：万用表读数卡死时，纯比例修正会把电源设定值一路拉飞，
# 超出这个偏离量就放弃整定（正常情况下电源偏差远小于 0.5V，不会触发）。
TRIM_MAX_DEVIATION_V = 0.5

# 阻尼系数：比例修正的收敛系数，1.0 = 纯比例
TRIM_DAMPING = 0.9

# 每次迭代后的稳定等待（秒）—— 给电源输出稳定 + 万用表读数的时间
TRIM_SETTLE_S = 0.15

# 收敛后【上下各探一步】的步长（V）
# 探测的意义：比较「设定值偏大」和「偏小」两侧各差多少，
# 取误差最小的那一组 —— 这就是「调电源上下动，看哪一个更接近」。
# 0 = 不探测（只靠比例修正收敛）。
TRIM_PROBE_STEP_V = 0.002


@dataclass
class TrimResult:
    """一次整定的结果"""
    ok: bool = False                 # 是否达到允差
    target_v: float = 0.0            # 目标电压
    measured_v: float = 0.0          # 最终万用表实测值
    final_set_v: float = 0.0         # 最终电源设定值
    iterations: int = 0              # 迭代次数
    rel_err: float = 0.0             # 最终相对误差
    abs_err_v: float = 0.0           # 最终绝对误差 (V)
    tol_v: float = 0.0               # 本次使用的允差门槛 (V)
    trace: list = field(default_factory=list)   # [(设定, 实测), ...]
    aborted_reason: str = ""         # 中止原因（空 = 正常结束）
    # 上/下两侧各自测到的最小误差（用于展示「最小误差是多少」）
    best_below: tuple = ()           # (设定, 实测) —— 低于目标一侧
    best_above: tuple = ()           # (设定, 实测) —— 高于目标一侧

    def describe(self) -> str:
        s = (f"目标 {self.target_v:.4f}V → 实测 {self.measured_v:.5f}V "
             f"(设定 {self.final_set_v:.5f}V, 迭代 {self.iterations} 次, "
             f"绝对误差 {self.abs_err_v * 1000:+.2f}mV, "
             f"允差 ±{self.tol_v * 1000:.1f}mV)")
        if self.aborted_reason:
            s += f" — {self.aborted_reason}"
        return s


def _threshold(target_v: float, abs_tol_v: float,
                rel_tol_floor: float = TRIM_REL_TOL_FLOOR) -> float:
    """
    计算本次的允差门槛（V）。

    口径：绝对误差为主。
        目标 >= 1V  → 门槛 = 绝对允差（±5mV）
        目标 <  1V  → 门槛 = min(绝对允差, 目标 × 0.5%)
                      （低电压时 5mV 相当于 1% 了，收紧一点更合理）
    """
    t = abs(float(target_v))
    tol = float(abs_tol_v)
    if t < 1.0:
        tol = min(tol, t * float(rel_tol_floor))
    return tol


def trim_psu_to_dmm(psu, dmm, target_v: float,
                     abs_tol_v: float = TRIM_ABS_TOL_V,
                     max_iter: int = TRIM_MAX_ITER,
                     max_step_v: float = TRIM_MAX_STEP_V,
                     max_deviation_v: float = TRIM_MAX_DEVIATION_V,
                     damping: float = TRIM_DAMPING,
                     settle_s: float = TRIM_SETTLE_S,
                     probe_step_v: float = 0.0,
                     on_step=None) -> TrimResult:
    """
    把电源输出整定到【万用表实测 ≈ target_v】。

    参数:
        psu             : Keithley2280SDriver（用于 set_voltage）
        dmm             : KeithleyDMM7510Driver（用于 read_voltage，万用表为准）
        target_v        : 目标电压
        abs_tol_v       : 允许的【绝对】误差（默认 0.005V = ±5mV）
        max_iter        : 最大迭代次数
        max_step_v      : 单步修正量上限
        max_deviation_v : 设定值相对原始目标的最大允许偏离（安全护栏）
        damping         : 比例修正阻尼系数
        settle_s        : 每次修正后的稳定等待时间
        probe_step_v    : 收敛后【上下各探一步】的步长（0 = 不探测）。
                          探测是为了比较「上/下哪一侧误差最小」，
                          取误差最小的那一组作为最终结果。
        on_step         : 回调 fn(iteration, set_v, measured_v, err_v, done)
                          用于把整定过程回报给界面

    返回 TrimResult。
    """
    res = TrimResult(target_v=float(target_v))

    if psu is None or dmm is None:
        # 没有仪器就无法整定，直接按设定值返回
        res.ok = False
        res.final_set_v = float(target_v)
        res.measured_v = float(target_v)
        res.tol_v = _threshold(target_v, abs_tol_v)
        return res

    tol_v = _threshold(float(target_v), abs_tol_v)
    res.tol_v = tol_v

    set_v = float(target_v)
    measured = 0.0

    for it in range(1, max_iter + 1):
        try:
            psu.set_voltage(set_v)
        except Exception:
            # 设定失败：保持原值退出
            res.iterations = it - 1
            res.final_set_v = set_v
            res.aborted_reason = "电源设定失败，放弃整定"
            return res

        # 等电源输出稳定
        if settle_s > 0:
            time.sleep(settle_s)

        try:
            measured = float(dmm.read_voltage())
        except Exception:
            # 万用表读数失败 → 放弃整定，不继续乱调
            res.iterations = it
            res.final_set_v = set_v
            res.measured_v = 0.0
            res.trace.append((set_v, None))
            res.aborted_reason = "万用表读数失败，放弃整定"
            return res

        err_v = measured - float(target_v)
        res.trace.append((set_v, measured))

        # 记录上下两侧各自的最优解（供日志展示「最小误差是多少」）
        if err_v < 0:
            if not res.best_below or abs(err_v) < abs(res.best_below[1] - float(target_v)):
                res.best_below = (set_v, measured)
        else:
            if not res.best_above or abs(err_v) < abs(res.best_above[1] - float(target_v)):
                res.best_above = (set_v, measured)

        if on_step:
            try:
                on_step(it, set_v, measured, err_v, abs(err_v) <= tol_v)
            except Exception:
                pass

        # 达标？
        if abs(err_v) <= tol_v:
            res.ok = True
            res.iterations = it
            res.final_set_v = set_v
            res.measured_v = measured
            res.abs_err_v = err_v
            res.rel_err = (err_v / float(target_v)) if abs(float(target_v)) > 1e-9 else 0.0
            # ---- 上下各探一步，比较哪一侧误差更小 ----
            if probe_step_v > 0:
                _probe_both_sides(psu, dmm, res, set_v, measured, err_v,
                                  probe_step_v, tol_v, settle_s, on_step, it)
            return res

        # 没达标 → 比例修正
        # 误差为正 = 实测偏高 → 电源设定值要往下调，所以取负号
        step = -err_v * damping
        if abs(step) > max_step_v:
            step = max_step_v if step > 0 else -max_step_v
        new_set_v = set_v + step

        # 安全护栏 1：设定值不得为负
        if new_set_v < 0.0:
            new_set_v = 0.0

        # 安全护栏 2：设定值相对【原始目标】的偏离不得超过 max_deviation_v。
        #   万用表卡死 / 断线时，读数不会随设定值变化，
        #   纯比例修正会把设定值一路拉飞（比如目标 10V 被拉到 16V）。
        #   超出偏离量 → 放弃整定，并把电源设定值拉回安全范围内。
        if abs(new_set_v - float(target_v)) > max_deviation_v:
            safe_set_v = set_v
            if abs(safe_set_v - float(target_v)) > max_deviation_v:
                safe_set_v = float(target_v)
            try:
                psu.set_voltage(safe_set_v)
            except Exception:
                pass
            res.ok = False
            res.iterations = it
            res.final_set_v = safe_set_v
            res.measured_v = measured
            res.abs_err_v = err_v
            res.rel_err = ((err_v / float(target_v))
                           if abs(float(target_v)) > 1e-9 else 0.0)
            res.aborted_reason = (
                f"偏离目标超过 {max_deviation_v:g}V（万用表读数可能异常），"
                f"放弃整定并把电源设定值拉回 {safe_set_v:.4f}V")
            return res

        set_v = new_set_v

    # 用完迭代次数仍未达标
    res.ok = False
    res.iterations = max_iter
    res.final_set_v = set_v
    res.measured_v = measured
    res.abs_err_v = measured - float(target_v)
    res.rel_err = ((measured - float(target_v)) / float(target_v)
                   if abs(float(target_v)) > 1e-9 else 0.0)
    return res


def _probe_both_sides(psu, dmm, res: TrimResult, base_set: float,
                      base_meas: float, base_err: float,
                      step_v: float, tol_v: float, settle_s: float,
                      on_step, iter_base: int):
    """
    收敛后【上下各探一步】，比较两侧误差，取最小的那一组作为最终结果。

    这是「调电源上下动，看哪一个更接近」的具体实现：
        基准点   →  +step（偏高一侧）
              →  -step（偏低一侧）
        三组里取 |误差| 最小的那个作为最终设定值。

    探测期间若读数失败，直接保留基准点（不让探测把已经调好的结果弄丢）。
    """
    best = (base_set, base_meas, base_err)
    it = iter_base
    target = float(res.target_v)

    for delta in (step_v, -step_v):
        probe_set = base_set + delta
        # 安全：设定值不得为负，也不得偏离目标太远
        if probe_set < 0.0 or abs(probe_set - target) > TRIM_MAX_DEVIATION_V:
            continue
        try:
            psu.set_voltage(probe_set)
            if settle_s > 0:
                time.sleep(settle_s)
            meas = float(dmm.read_voltage())
        except Exception:
            # 探测失败 → 放弃探测，保留基准点
            try:
                psu.set_voltage(base_set)
            except Exception:
                pass
            break

        it += 1
        err = meas - target
        res.trace.append((probe_set, meas))
        if err < 0:
            if not res.best_below or abs(err) < abs(res.best_below[1] - target):
                res.best_below = (probe_set, meas)
        else:
            if not res.best_above or abs(err) < abs(res.best_above[1] - target):
                res.best_above = (probe_set, meas)

        if on_step:
            try:
                on_step(it, probe_set, meas, err, abs(err) <= tol_v)
            except Exception:
                pass
        if abs(err) < abs(best[2]):
            best = (probe_set, meas, err)

    # 把电源停到最终选中的那一组
    # ⚠️ 必须【重新稳定】：探测阶段最后一次 set_voltage 未必是 best[0]，
    #    而且电源输出到目标值需要建立时间。
    #    不等稳定就返回 → 板卡紧接着采样时拿到的还是旧电压，
    #    会出现「万用表读 9.99945V，板卡却读到 0.00000V」的情况。
    try:
        psu.set_voltage(best[0])
    except Exception:
        pass
    if settle_s > 0:
        time.sleep(settle_s)

    res.final_set_v = best[0]
    res.measured_v = best[1]
    res.abs_err_v = best[2]
    res.rel_err = ((best[2] / target) if abs(target) > 1e-9 else 0.0)
    res.iterations = it
    res.ok = abs(best[2]) <= tol_v
