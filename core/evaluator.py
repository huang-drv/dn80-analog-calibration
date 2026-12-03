"""通道精度评定：最大/平均/均方根误差、线性度、增益、零点偏置、精度等级等。"""
from __future__ import annotations

import numpy as np


class ChannelAccuracyEvaluator:
    """
    通道精度评定器。

    依据计量检定惯例，从逐点采集数据计算每个模拟量输入通道的精度指标：

      1. 最大绝对误差  (mV)      —— 全部测试点中 |误差| 的最大值
      2. 平均绝对误差  (mV)      —— 全部测试点 |误差| 的算术平均
      3. 均方根误差    (mV)      —— sqrt(mean(err^2))，含随机噪声成分
      4. 相对误差      (%)      —— 最大绝对误差 / 量程上限 × 100%
      5. 线性度误差    (mV)      —— 相对最佳拟合直线的最大偏离（INL）
      6. 增益误差      (%)      —— 拟合斜率相对 1.0 的偏差
      7. 零点偏置      (mV)      —— 拟合截距（0V 处引入的固定误差）
      8. 满量程误差    (mV)      —— 终点处相对理想值的偏差
      9. 噪声水平      (mV)      —— 拟合残差标准差(1σ)，表征随机噪声/重复性
     10. 精度等级判定            —— 按最大绝对误差与阈值之比给出等级
    """

    # 精度等级：(阈值占比上限, 等级名称, 颜色)
    GRADES = [
        (0.30, "A级 (优)", "C6EFCE"),
        (0.60, "B级 (良)", "E2EFDA"),
        (0.85, "C级 (合格)", "FFEB9C"),
        (1.00, "D级 (临界)", "FCE4D6"),
    ]

    @staticmethod
    def evaluate(ch: dict, res: list) -> dict:
        """计算单通道的全部精度指标"""
        n = len(res)
        out = {
            "tested": n > 0,
            "n_points": n,
            "status": "未测试",
            "grade": "—",
            "grade_fill": "EDEDED",
            "max_abs_err_mv": None,
            "avg_abs_err_mv": None,
            "rms_err_mv": None,
            "rel_err_pct": None,
            "lin_err_mv": None,
            "gain_err_pct": None,
            "zero_offset_mv": None,
            "fs_err_mv": None,
            "repeat_mv": None,
            "repeat_label": "噪声水平 (1σ)",
            "slope": None,
            "intercept": None,
            "fit_r2": None,
            "fit_txt": "—",
            "pass": False,
            "fail_points": 0,
        }
        if not res:
            return out

        errs = np.array([r["abs_err_mv"] for r in res], dtype=float)
        dmm = np.array([r["dmm_v"] for r in res], dtype=float)
        board = np.array([r["board_v"] for r in res], dtype=float)

        max_abs = float(np.max(np.abs(errs)))
        avg_abs = float(np.mean(np.abs(errs)))
        rms = float(np.sqrt(np.mean(errs ** 2)))

        out["max_abs_err_mv"] = max_abs
        out["avg_abs_err_mv"] = avg_abs
        out["rms_err_mv"] = rms
        out["fail_points"] = int(sum(1 for r in res if not r["pass"]))
        out["pass"] = all(r["pass"] for r in res)
        out["status"] = "PASS" if out["pass"] else "FAIL"

        # 相对误差：按量程上限（stop_v）折算 FS
        fs = float(ch.get("stop_v", 0.0)) or 1.0
        out["rel_err_pct"] = max_abs / fs * 100.0

        # 线性度 / 增益 / 零点偏置（最小二乘拟合 dmm = k*board + b）
        if n >= 2 and float(np.ptp(board)) > 1e-9:
            k, b = np.polyfit(board, dmm, 1)
            fit = k * board + b
            resid = dmm - fit
            out["slope"] = float(k)
            out["intercept"] = float(b)
            out["lin_err_mv"] = float(np.max(np.abs(resid))) * 1000.0
            out["gain_err_pct"] = (k - 1.0) * 100.0
            out["zero_offset_mv"] = float(b) * 1000.0
            out["fit_txt"] = f"y = {k:.6f}x {b:+.6f}"
            # 决定系数 R²
            ss_res = float(np.sum(resid ** 2))
            ss_tot = float(np.sum((dmm - np.mean(dmm)) ** 2))
            out["fit_r2"] = 1.0 - ss_res / ss_tot if ss_tot > 1e-18 else 1.0
        else:
            out["fit_txt"] = "点数不足"

        # 满量程误差：最高测试点处 板载 - DMM
        top = max(res, key=lambda r: r["dmm_v"])
        out["fs_err_mv"] = (top["board_v"] - top["dmm_v"]) * 1000.0

        # 噪声水平（残差标准差）：单向扫描无重复测点，用拟合残差的 1σ 近似随机噪声/重复性
        if n >= 2 and out["lin_err_mv"] is not None:
            out["repeat_mv"] = float(np.std(resid)) * 1000.0
            out["repeat_label"] = "噪声水平 (1σ)"
        else:
            out["repeat_mv"] = None
            out["repeat_label"] = "噪声水平 (1σ)"

        # 精度等级
        tol = float(ch.get("tol_mv", 0.0)) or 1e-9
        ratio = max_abs / tol
        for limit, name, fill in ChannelAccuracyEvaluator.GRADES:
            if ratio <= limit:
                out["grade"] = name
                out["grade_fill"] = fill
                break
        else:
            out["grade"] = "不合格"
            out["grade_fill"] = "FFC7CE"

        return out

    @staticmethod
    def evaluate_all(ch_configs: list, all_ch_results: dict) -> dict:
        """批量评定所有通道"""
        return {
            ch["id"]: ChannelAccuracyEvaluator.evaluate(ch, all_ch_results.get(ch["id"], []))
            for ch in ch_configs
        }
