"""汇总报告生成器：Excel 汇总报告 + 运行日志页 + 日汇总 CSV。

报告结构（AI / AO 两组通道各占两个章节）：

    Sheet1「模拟量通道测试报告」
      行 2      设备编号 (SN)
      一、模拟量输入 (AI) 通道精度评定总览
      二、模拟量输入 (AI) 通道逐点采集明细
      三、模拟量输出 (AO) 通道精度评定总览
      四、模拟量输出 (AO) 通道逐点采集明细
      Sheet2「运行日志」

通道头格式（导入器依赖此格式）：
    ▶ 通道3：压力设定 （范围 0.01~5.0V，步进 0.05V，阈值 ±5.0mV，限流 0.05A）
    ▶ AO通道1：P1传感器输出 （范围 ...）
"""
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from .constants import GROUP_AI, GROUP_AO, GROUP_LABEL, REPORT_ROOT, format_v_range
from .evaluator import ChannelAccuracyEvaluator


def _fmt_v(v: float) -> str:
    """电压显示：去掉多余的尾随 0，但 0.01 这类小数要完整保留"""
    s = f"{float(v):.3f}".rstrip("0").rstrip(".")
    return s if s else "0"


class MultiChannelReportGenerator:
    # ---------------- 样式表 ----------------
    @staticmethod
    def _styles():
        return {
            "font_title": Font(name="微软雅黑", size=14, bold=True, color="FFFFFF"),
            "font_sec": Font(name="微软雅黑", size=11, bold=True, color="1F4E78"),
            "font_bold": Font(name="微软雅黑", size=10, bold=True),
            "font_norm": Font(name="微软雅黑", size=10),
            "font_pass": Font(name="微软雅黑", size=10, bold=True, color="006100"),
            "font_fail": Font(name="微软雅黑", size=10, bold=True, color="9C0006"),
            "font_warn": Font(name="微软雅黑", size=10, bold=True, color="9C6500"),
            "fill_header": PatternFill("solid", fgColor="1F4E78"),
            "fill_sub": PatternFill("solid", fgColor="D9E1F2"),
            "fill_sec": PatternFill("solid", fgColor="EDEDED"),
            "fill_pass": PatternFill("solid", fgColor="C6EFCE"),
            "fill_fail": PatternFill("solid", fgColor="FFC7CE"),
            "fill_warn": PatternFill("solid", fgColor="FFEB9C"),
            "border_all": Border(
                left=Side(style="thin", color="BFBFBF"),
                right=Side(style="thin", color="BFBFBF"),
                top=Side(style="thin", color="BFBFBF"),
                bottom=Side(style="thin", color="BFBFBF"),
            ),
            "align_center": Alignment(horizontal="center", vertical="center"),
        }

    @staticmethod
    def generate(common_params: dict, ch_configs: list, all_ch_results: dict,
                log_entries: list | None = None,
                ao_ch_configs: list | None = None,
                ao_results: dict | None = None) -> Path:
        """
        生成汇总报告。

        ch_configs   —— AI 组通道配置
        all_ch_results —— AI 组 {通道id: 逐点结果}
        ao_ch_configs  —— AO 组通道配置（可选）
        ao_results      —— AO 组 {通道id: 逐点结果}（可选）
        """
        now = datetime.now()
        date_str = now.strftime("%Y-%m-%d")
        time_str = now.strftime("%Y-%m-%d %H:%M:%S")
        file_date = now.strftime("%Y%m%d")

        report_dir = REPORT_ROOT / date_str
        report_dir.mkdir(parents=True, exist_ok=True)

        # AO 报告仅包含 AO1、AO2（不包含 AO3 / id==2）
        ao_ch_configs = [c for c in (ao_ch_configs or []) if c.get("id") != 2]
        ao_results = ao_results or {}

        # ---- 整机判定：AI 全部通道 + AO1/AO2 都必须测过且全部 PASS ----
        groups = [
            (GROUP_AI, ch_configs, all_ch_results),
            (GROUP_AO, ao_ch_configs, ao_results),
        ]
        all_channels = [ch for _, cfgs, _ in groups for ch in cfgs]

        def _res_of(group_key, ch_id):
            for g, _, res in groups:
                if g == group_key:
                    return res.get(ch_id, [])
            return []

        tested_count = 0
        all_pass = True
        for g, cfgs, _ in groups:
            for ch in cfgs:
                r = _res_of(g, ch["id"])
                if not r:
                    all_pass = False
                    continue
                tested_count += 1
                if not all(x["pass"] for x in r):
                    all_pass = False

        total_count = len(all_channels)
        all_tested = (tested_count == total_count and total_count > 0)
        overall_status = "PASS" if all_pass else ("INCOMPLETE" if not all_tested else "FAIL")

        safe_sn = "".join(c for c in common_params["sn"] if c.isalnum() or c in "-_")
        xlsx_path = report_dir / f"{safe_sn}_{file_date}_{overall_status}.xlsx"

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "模拟量通道测试报告"

        st = MultiChannelReportGenerator._styles()
        font_title = st["font_title"]
        font_sec = st["font_sec"]
        font_bold = st["font_bold"]
        font_norm = st["font_norm"]
        font_pass = st["font_pass"]
        font_fail = st["font_fail"]
        font_warn = st["font_warn"]
        fill_header = st["fill_header"]
        fill_sub = st["fill_sub"]
        fill_sec = st["fill_sec"]
        fill_pass = st["fill_pass"]
        fill_fail = st["fill_fail"]
        fill_warn = st["fill_warn"]
        border_all = st["border_all"]
        align_center = st["align_center"]

        ws.merge_cells("A1:N1")
        ws["A1"] = "模拟量通道采集精度测试报告"
        ws["A1"].font = font_title
        ws["A1"].fill = fill_header
        ws["A1"].alignment = align_center
        ws.row_dimensions[1].height = 30

        meta_rows = [
            ("设备编号 (SN):", common_params["sn"], "整机总判定:", overall_status),
            ("设备名称:", common_params.get("device_name") or "-", "完成测试通道:", f"{tested_count} / {total_count} 路"),
            ("报告生成时间:", time_str, "标准基准万用表:", "Keithley DMM7510"),
            ("激励源程控电源:", "Keithley 2280S", "数据采集源:", f"采集卡 TCP {common_params.get('brd_ip', '-')} (主动推送 text 协议)"),
            ("判稳策略参数:", f"最小建立 {common_params['min_delay_ms']}ms / 峰峰收敛 <= {common_params['stab_tol_mv']}mV", "", ""),
        ]
        for idx, (k1, v1, k2, v2) in enumerate(meta_rows, start=2):
            ws.row_dimensions[idx].height = 22
            ws.cell(idx, 1, k1).font = font_bold
            ws.cell(idx, 1).fill = fill_sub
            ws.merge_cells(start_row=idx, start_column=2, end_row=idx, end_column=7)
            ws.cell(idx, 2, v1).font = font_norm

            ws.cell(idx, 8, k2).font = font_bold
            ws.cell(idx, 8).fill = fill_sub
            ws.merge_cells(start_row=idx, start_column=9, end_row=idx, end_column=14)
            c_val = ws.cell(idx, 9, v2)
            c_val.font = font_norm
            if k2 == "整机总判定:":
                c_val.alignment = align_center
                if overall_status == "PASS":
                    c_val.font, c_val.fill = font_pass, fill_pass
                elif overall_status == "FAIL":
                    c_val.font, c_val.fill = font_fail, fill_fail
                else:
                    c_val.font, c_val.fill = font_warn, fill_warn

            for c in range(1, 15):
                ws.cell(idx, c).border = border_all

        cur_row = 8
        sec_no = 0

        for group_key, cfgs, res_map in groups:
            if not cfgs:
                continue
            sec_no += 1
            g_label = GROUP_LABEL.get(group_key, group_key)
            g_prefix = "" if group_key == GROUP_AI else "AO"

            # ---- 章节头 ----
            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
            ws.cell(cur_row, 1, f"{'一二三四五六七八九十'[sec_no - 1]}、 {g_label} 通道精度评定总览").font = font_sec
            ws.cell(cur_row, 1).fill = fill_sec
            ws.row_dimensions[cur_row].height = 24
            cur_row += 1

            # ---- 精度评定总览表（14 列）----
            sum_headers = [
                "通道", "输入信号名称", "测试电压范围", "允许误差阈值",
                "最大绝对误差 (mV)", "平均绝对误差 (mV)", "均方根误差 (mV)", "相对误差 (%FS)",
                "线性度误差 (mV)", "增益误差 (%)", "零点偏置 (mV)", "满量程误差 (mV)",
                "拟合公式 (R²)", "判定结果",
            ]
            ws.row_dimensions[cur_row].height = 34
            for c_idx, h in enumerate(sum_headers, start=1):
                cell = ws.cell(cur_row, c_idx, h)
                cell.font = font_bold
                cell.fill = fill_sub
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                cell.border = border_all
            cur_row += 1

            accuracy = ChannelAccuracyEvaluator.evaluate_all(cfgs, res_map)

            for ch in cfgs:
                ch_id = ch["id"]
                res = res_map.get(ch_id, [])
                acc = accuracy[ch_id]
                ws.row_dimensions[cur_row].height = 26
                ch_no = f"{g_prefix}通道{ch_id + 1}"

                if not res:
                    row_vals = [
                        ch_no, ch["name"], format_v_range(ch["start_v"], ch["stop_v"]),
                        f"±{ch['tol_mv']:.1f} mV", "—", "—", "—", "—",
                        "—", "—", "—", "—", "—", "未测试",
                    ]
                else:
                    fit_txt = acc["fit_txt"]
                    if acc["fit_r2"] is not None:
                        fit_txt = f"{fit_txt}  (R²={acc['fit_r2']:.6f})"
                    row_vals = [
                        ch_no, ch["name"], format_v_range(ch["start_v"], ch["stop_v"]),
                        f"±{ch['tol_mv']:.1f} mV",
                        f"{acc['max_abs_err_mv']:.3f}",
                        f"{acc['avg_abs_err_mv']:.3f}",
                        f"{acc['rms_err_mv']:.3f}",
                        f"{acc['rel_err_pct']:.4f}",
                        f"{acc['lin_err_mv']:.3f}",
                        f"{acc['gain_err_pct']:+.4f}",
                        f"{acc['zero_offset_mv']:+.3f}",
                        f"{acc['fs_err_mv']:+.3f}",
                        fit_txt,
                        acc["status"],
                    ]

                for c_idx, val in enumerate(row_vals, start=1):
                    cell = ws.cell(cur_row, c_idx, val)
                    cell.font = font_norm
                    cell.alignment = align_center
                    cell.border = border_all
                    # 最大误差超阈值时标红
                    if c_idx in (5, 6, 7, 9, 12) and res:
                        if acc["max_abs_err_mv"] is not None and acc["max_abs_err_mv"] > ch["tol_mv"]:
                            cell.font = font_fail
                            cell.fill = fill_fail
                # 判定结果单元格（PASS / FAIL）
                grade_cell = ws.cell(cur_row, 14)
                if res:
                    grade_cell.fill = PatternFill("solid", fgColor=acc["grade_fill"])
                    grade_cell.font = font_bold
                    if acc["status"] == "FAIL":
                        grade_cell.font = font_fail
                    elif acc["status"] == "PASS":
                        grade_cell.font = font_pass
                else:
                    grade_cell.fill = fill_warn
                cur_row += 1

            # ---- 精度指标说明（只在第一组后面写一次）----
            if group_key == GROUP_AI:
                cur_row += 1
                ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
                ws.cell(cur_row, 1, "精度指标说明").font = font_sec
                ws.cell(cur_row, 1).fill = fill_sec
                ws.row_dimensions[cur_row].height = 22
                cur_row += 1

                notes = [
                    "最大绝对误差：全部测试点中 |被测件读数 - 万用表真值| 的最大值，是判定 PASS/FAIL 的直接依据。",
                    "平均绝对误差：全部测试点 |误差| 的算术平均，反映整体误差水平。",
                    "均方根误差 RMS：sqrt(mean(err²))，对大误差敏感，可看作含噪声的有效误差。",
                    "相对误差 (%FS)：最大绝对误差 ÷ 满量程(测试上限) × 100%，即满量程相对误差。",
                    "线性度误差 INL：相对最小二乘最佳拟合直线的最大偏离量，表征非线性成分。",
                    "增益误差：拟合斜率相对 1.0 的偏差百分比，表征比例误差(量程缩放)。",
                    "零点偏置：拟合截距换算成 mV，表征 0V 处的固定偏差。",
                    "满量程误差：最高测试点处被测件读数与万用表真值的差值。",
                    "噪声水平 (1σ)：拟合残差的标准差，表征随机噪声与重复性（单向扫描无重复测点时的近似）。",
                    "拟合公式：以被测件读数为自变量、万用表真值为因变量的最小二乘直线 y = kx + b，R² 为决定系数(越接近 1 越线性)。",
                    "判定结果：全部测试点的 |误差| 均不超过该通道的允许误差阈值 → PASS；存在超出阈值的点 → FAIL（本系统只做二分判定，不设等级）。",
                ]
                for note in notes:
                    ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
                    ws.cell(cur_row, 1, f"· {note}").font = font_norm
                    ws.cell(cur_row, 1).alignment = Alignment(horizontal="left", vertical="center")
                    ws.row_dimensions[cur_row].height = 16
                    cur_row += 1

            # ---- 逐点采集明细 ----
            sec_no += 1
            cur_row += 1
            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
            ws.cell(cur_row, 1, f"{'一二三四五六七八九十'[sec_no - 1]}、 {g_label} 通道逐点采集明细").font = font_sec
            ws.cell(cur_row, 1).fill = fill_sec
            ws.row_dimensions[cur_row].height = 24
            cur_row += 1

            detail_headers = ["测试点", "电源设定 (V)", "万用表真值 (V)", "被测件读数 (V)", "绝对误差 (mV)", "相对误差 (%)", "稳定耗时 (ms)", "单点判定"]

            for ch in cfgs:
                ch_id = ch["id"]
                res = res_map.get(ch_id, [])
                acc = accuracy[ch_id]
                ch_no = f"{g_prefix}通道{ch_id + 1}"

                ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
                sub_title = (
                    f"▶ {ch_no}：{ch['name']} "
                    f"（范围 {format_v_range(ch['start_v'], ch['stop_v'])}，步进 {_fmt_v(ch['step_v'])}V，阈值 ±{ch['tol_mv']}mV，限流 {ch['curr_limit']}A）"
                )
                ws.cell(cur_row, 1, sub_title).font = font_bold
                ws.cell(cur_row, 1).fill = PatternFill("solid", fgColor="E9EDF4")
                ws.row_dimensions[cur_row].height = 22
                for c in range(1, 15):
                    ws.cell(cur_row, c).border = border_all
                cur_row += 1

                if not res:
                    ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
                    ws.cell(cur_row, 1, f"（{ch_no} 尚未执行测试）").font = font_norm
                    ws.cell(cur_row, 1).alignment = align_center
                    ws.row_dimensions[cur_row].height = 20
                    for c in range(1, 15):
                        ws.cell(cur_row, c).border = border_all
                    cur_row += 2
                    continue

                ws.row_dimensions[cur_row].height = 21
                for c_idx, h in enumerate(detail_headers, start=1):
                    cell = ws.cell(cur_row, c_idx, h)
                    cell.font = font_bold
                    cell.fill = fill_sub
                    cell.alignment = align_center
                    cell.border = border_all
                cur_row += 1

                for r in res:
                    ws.row_dimensions[cur_row].height = 19
                    vals = [
                        r["idx"], f"{r['set_v']:.3f}", f"{r['dmm_v']:.5f}", f"{r['board_v']:.4f}",
                        f"{r['abs_err_mv']:+.3f}", f"{r['rel_err_pct']:+.3f}%" if abs(r["dmm_v"]) > 1e-4 else "—",
                        f"{r['settle_ms']}" if r["stable"] else f"{r['settle_ms']}(超时)",
                        "PASS" if r["pass"] else "FAIL"
                    ]
                    for c_idx, val in enumerate(vals, start=1):
                        cell = ws.cell(cur_row, c_idx, val)
                        cell.font = font_norm
                        cell.alignment = align_center
                        cell.border = border_all
                        if c_idx == 8:
                            cell.font = font_pass if r["pass"] else font_fail
                            cell.fill = fill_pass if r["pass"] else fill_fail
                    cur_row += 1

                # ---- 本通道精度小结 ----
                avg_ms = int(sum(r["settle_ms"] for r in res) / len(res))
                summary_items = [
                    ("测试点数", f"{acc['n_points']} 点"),
                    ("最大绝对误差", f"{acc['max_abs_err_mv']:.3f} mV"),
                    ("平均绝对误差", f"{acc['avg_abs_err_mv']:.3f} mV"),
                    ("均方根误差", f"{acc['rms_err_mv']:.3f} mV"),
                    ("相对误差", f"{acc['rel_err_pct']:.4f} %FS"),
                    ("线性度误差", f"{acc['lin_err_mv']:.3f} mV"),
                    ("增益误差", f"{acc['gain_err_pct']:+.4f} %"),
                    ("零点偏置", f"{acc['zero_offset_mv']:+.3f} mV"),
                    ("满量程误差", f"{acc['fs_err_mv']:+.3f} mV"),
                    ("噪声水平 (1σ)", f"{acc['repeat_mv']:.3f} mV" if acc["repeat_mv"] is not None else "—"),
                    ("拟合公式", acc["fit_txt"] + (f"  R²={acc['fit_r2']:.6f}" if acc["fit_r2"] is not None else "")),
                    ("平均稳定耗时", f"{avg_ms} ms"),
                    ("超差点数", f"{acc['fail_points']} 点"),
                ]
                ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
                ws.cell(cur_row, 1, f"▌{ch_no} {ch['name']} —— 精度小结").font = font_bold
                ws.cell(cur_row, 1).fill = PatternFill("solid", fgColor="F2F2F2")
                ws.row_dimensions[cur_row].height = 20
                for c in range(1, 15):
                    ws.cell(cur_row, c).border = border_all
                cur_row += 1

                # 用 2 行 x 7 列的紧凑布局展示
                for i in range(0, len(summary_items), 7):
                    chunk = summary_items[i:i + 7]
                    for j, (k, v) in enumerate(chunk):
                        kc = ws.cell(cur_row, j * 2 + 1, k)
                        kc.font = font_bold
                        kc.fill = fill_sub
                        kc.alignment = align_center
                        kc.border = border_all
                        vc = ws.cell(cur_row, j * 2 + 2, v)
                        vc.font = font_norm
                        vc.alignment = align_center
                        vc.border = border_all
                    for c in range(len(chunk) * 2 + 1, 15):
                        ws.cell(cur_row, c).border = border_all
                    ws.row_dimensions[cur_row].height = 20
                    cur_row += 1

                # 判定结果横幅
                ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
                grade_cell = ws.cell(cur_row, 1)
                tol_ratio = acc["max_abs_err_mv"] / ch["tol_mv"] * 100.0 if ch["tol_mv"] else 0.0
                grade_cell.value = (
                    f"判定结果：{acc['status']}    "
                    f"最大绝对误差 {acc['max_abs_err_mv']:.3f}mV / 阈值 ±{ch['tol_mv']}mV"
                    f"（占阈值 {tol_ratio:.1f}%）"
                )
                grade_cell.font = font_bold
                grade_cell.fill = PatternFill("solid", fgColor=acc["grade_fill"])
                grade_cell.alignment = align_center
                ws.row_dimensions[cur_row].height = 22
                for c in range(1, 15):
                    ws.cell(cur_row, c).border = border_all
                cur_row += 2

        col_widths = [11, 16, 17, 15, 15, 15, 15, 14, 14, 13, 14, 14, 26, 18]
        for idx, width in enumerate(col_widths, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = width

        # 运行日志页
        if log_entries:
            MultiChannelReportGenerator._build_log_sheet(wb, log_entries)

        wb.save(xlsx_path)

        # ---- 日汇总 CSV：AI 与 AO（不含 AO3）通道各占一列 ----
        summary_csv = report_dir / f"Daily_Summary_{now.strftime('%Y%m%d')}.csv"
        file_exists = summary_csv.exists()
        ai_cols = [f"AI通道{c['id']+1}_{c['name']}" for c in ch_configs]
        ao_cols = [f"AO通道{c['id']+1}_{c['name']}" for c in ao_ch_configs]
        with open(summary_csv, mode="a", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            if not file_exists:
                writer.writerow(["测试时间", "设备编号(SN)", "整机判定"] + ai_cols + ao_cols + ["报告文件名"])
            ai_states = []
            for c in ch_configs:
                r_list = all_ch_results.get(c["id"], [])
                ai_states.append("未测" if not r_list else ("PASS" if all(x["pass"] for x in r_list) else "FAIL"))
            ao_states = []
            for c in ao_ch_configs:
                r_list = ao_results.get(c["id"], [])
                ao_states.append("未测" if not r_list else ("PASS" if all(x["pass"] for x in r_list) else "FAIL"))
            writer.writerow([time_str, common_params["sn"], overall_status] + ai_states + ao_states + [xlsx_path.name])

        return xlsx_path

    # ==========================================
    # 运行日志页
    # ==========================================
    @staticmethod
    def _build_log_sheet(wb, log_entries: list):
        """把运行日志写入独立工作表"""
        ls = wb.create_sheet("运行日志")
        ls.sheet_view.showGridLines = False

        font_title = Font(name="微软雅黑", size=13, bold=True, color="FFFFFF")
        font_bold = Font(name="微软雅黑", size=10, bold=True)
        font_norm = Font(name="微软雅黑", size=9)
        fill_header = PatternFill("solid", fgColor="1F4E78")
        fill_sub = PatternFill("solid", fgColor="D9E1F2")
        level_fill = {
            "OK": PatternFill("solid", fgColor="E2EFDA"),
            "WARN": PatternFill("solid", fgColor="FFF2CC"),
            "ERR": PatternFill("solid", fgColor="FCE4EC"),
            "DEBUG": PatternFill("solid", fgColor="F2F2F2"),
            "INFO": PatternFill("solid", fgColor="FFFFFF"),
        }
        level_font = {
            "OK": Font(name="微软雅黑", size=9, bold=True, color="2E7D32"),
            "WARN": Font(name="微软雅黑", size=9, bold=True, color="B8860B"),
            "ERR": Font(name="微软雅黑", size=9, bold=True, color="C62828"),
            "DEBUG": Font(name="微软雅黑", size=9, color="808080"),
            "INFO": Font(name="微软雅黑", size=9),
        }

        ls.merge_cells("A1:C1")
        ls["A1"] = "运行日志（测试过程记录）"
        ls["A1"].font = font_title
        ls["A1"].fill = fill_header
        ls["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ls.row_dimensions[1].height = 28

        for c_idx, h in enumerate(["时间", "级别", "内容"], start=1):
            cell = ls.cell(2, c_idx, h)
            cell.font = font_bold
            cell.fill = fill_sub
            cell.alignment = Alignment(horizontal="center", vertical="center")

        row = 3
        for ts, level, msg in log_entries:
            ls.cell(row, 1, ts).font = font_norm
            c = ls.cell(row, 2, level)
            c.font = level_font.get(level, font_norm)
            c.fill = level_fill.get(level, level_fill["INFO"])
            c.alignment = Alignment(horizontal="center", vertical="center")
            ls.cell(row, 3, msg).font = font_norm
            row += 1

        ls.column_dimensions["A"].width = 21
        ls.column_dimensions["B"].width = 9
        ls.column_dimensions["C"].width = 110
        ls.freeze_panes = "A3"
