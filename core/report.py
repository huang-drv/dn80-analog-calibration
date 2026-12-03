"""汇总报告生成器：Excel 汇总报告 + 运行日志页 + 日汇总 CSV。"""
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from .constants import REPORT_ROOT
from .evaluator import ChannelAccuracyEvaluator


class MultiChannelReportGenerator:
    @staticmethod
    def generate(common_params: dict, ch_configs: list, all_ch_results: dict,
                log_entries: list | None = None) -> Path:
        now = datetime.now()
        date_str = now.strftime("%Y-%m-%d")
        time_str = now.strftime("%Y-%m-%d %H:%M:%S")
        file_ts = now.strftime("%Y%m%d_%H%M%S")

        report_dir = REPORT_ROOT / date_str
        report_dir.mkdir(parents=True, exist_ok=True)

        tested_channels = [ch for ch in ch_configs if len(all_ch_results.get(ch["id"], [])) > 0]
        all_tested = (len(tested_channels) == len(ch_configs))
        all_pass = all_tested and all(
            all(r["pass"] for r in all_ch_results[ch["id"]])
            for ch in ch_configs
        )
        overall_status = "PASS" if all_pass else ("INCOMPLETE" if not all_tested else "FAIL")

        safe_sn = "".join(c for c in common_params["sn"] if c.isalnum() or c in "-_")
        xlsx_path = report_dir / f"{safe_sn}_{file_ts}_{overall_status}.xlsx"

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "模拟量输入测试报告"

        font_title = Font(name="微软雅黑", size=14, bold=True, color="FFFFFF")
        font_sec = Font(name="微软雅黑", size=11, bold=True, color="1F4E78")
        font_bold = Font(name="微软雅黑", size=10, bold=True)
        font_norm = Font(name="微软雅黑", size=10)
        font_pass = Font(name="微软雅黑", size=10, bold=True, color="006100")
        font_fail = Font(name="微软雅黑", size=10, bold=True, color="9C0006")
        font_warn = Font(name="微软雅黑", size=10, bold=True, color="9C6500")

        fill_header = PatternFill("solid", fgColor="1F4E78")
        fill_sub = PatternFill("solid", fgColor="D9E1F2")
        fill_sec = PatternFill("solid", fgColor="EDEDED")
        fill_pass = PatternFill("solid", fgColor="C6EFCE")
        fill_fail = PatternFill("solid", fgColor="FFC7CE")
        fill_warn = PatternFill("solid", fgColor="FFEB9C")

        thin_side = Side(style="thin", color="BFBFBF")
        border_all = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
        align_center = Alignment(horizontal="center", vertical="center")

        ws.merge_cells("A1:N1")
        ws["A1"] = "模拟量通道采集精度测试报告"
        ws["A1"].font = font_title
        ws["A1"].fill = fill_header
        ws["A1"].alignment = align_center
        ws.row_dimensions[1].height = 30

        meta_rows = [
            ("设备编号 (SN):", common_params["sn"], "整机总判定:", overall_status),
            ("报告生成时间:", time_str, "完成测试通道:", f"{len(tested_channels)} / 5 路"),
            ("激励源程控电源:", "Keithley 2280S", "标准基准万用表:", "Keithley DMM7510"),
            ("判稳策略参数:", f"最小建立 {common_params['min_delay_ms']}ms / 峰峰收敛 <= {common_params['stab_tol_mv']}mV", "板卡数据源:", "模拟量输入文本协议 (仿真)")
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

        cur_row = 7
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
        ws.cell(cur_row, 1, "一、 通道精度评定总览").font = font_sec
        ws.cell(cur_row, 1).fill = fill_sec
        ws.row_dimensions[cur_row].height = 24
        cur_row += 1

        # ---- 精度评定总览表（14 列）----
        sum_headers = [
            "通道", "输入信号名称", "测试电压范围", "允许误差阈值",
            "最大绝对误差 (mV)", "平均绝对误差 (mV)", "均方根误差 (mV)", "相对误差 (%FS)",
            "线性度误差 (mV)", "增益误差 (%)", "零点偏置 (mV)", "满量程误差 (mV)",
            "拟合公式 (R²)", "精度等级 / 判定",
        ]
        ws.row_dimensions[cur_row].height = 34
        for c_idx, h in enumerate(sum_headers, start=1):
            cell = ws.cell(cur_row, c_idx, h)
            cell.font = font_bold
            cell.fill = fill_sub
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border_all
        cur_row += 1

        accuracy = ChannelAccuracyEvaluator.evaluate_all(ch_configs, all_ch_results)

        for ch in ch_configs:
            ch_id = ch["id"]
            res = all_ch_results.get(ch_id, [])
            acc = accuracy[ch_id]
            ws.row_dimensions[cur_row].height = 26

            if not res:
                row_vals = [
                    f"通道{ch_id + 1}", ch["name"], f"{ch['start_v']:.1f} ~ {ch['stop_v']:.1f} V",
                    f"±{ch['tol_mv']:.1f} mV", "—", "—", "—", "—",
                    "—", "—", "—", "—", "—", "未测试",
                ]
            else:
                avg_ms = int(sum(r["settle_ms"] for r in res) / len(res))
                fit_txt = acc["fit_txt"]
                if acc["fit_r2"] is not None:
                    fit_txt = f"{fit_txt}  (R²={acc['fit_r2']:.6f})"
                row_vals = [
                    f"通道{ch_id + 1}", ch["name"], f"{ch['start_v']:.1f} ~ {ch['stop_v']:.1f} V",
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
                    f"{acc['grade']} / {acc['status']}",
                ]

            for c_idx, val in enumerate(row_vals, start=1):
                cell = ws.cell(cur_row, c_idx, val)
                cell.font = font_norm
                cell.alignment = Alignment(horizontal="center", vertical="center")
                cell.border = border_all
                # 最大误差超阈值时标红
                if c_idx in (5, 6, 7, 9, 12) and res:
                    if acc["max_abs_err_mv"] is not None and acc["max_abs_err_mv"] > ch["tol_mv"]:
                        cell.font = font_fail
                        cell.fill = fill_fail
            # 精度等级单元格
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

        # ---- 精度指标说明 ----
        cur_row += 1
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
        ws.cell(cur_row, 1, "精度指标说明").font = font_sec
        ws.cell(cur_row, 1).fill = fill_sec
        ws.row_dimensions[cur_row].height = 22
        cur_row += 1

        notes = [
            "最大绝对误差：全部测试点中 |板卡读数 - 万用表真值| 的最大值，是判定 PASS/FAIL 的直接依据。",
            "平均绝对误差：全部测试点 |误差| 的算术平均，反映整体误差水平。",
            "均方根误差 RMS：sqrt(mean(err²))，对大误差敏感，可看作含噪声的有效误差。",
            "相对误差 (%FS)：最大绝对误差 ÷ 满量程(测试上限) × 100%，即满量程相对误差。",
            "线性度误差 INL：相对最小二乘最佳拟合直线的最大偏离量，表征非线性成分。",
            "增益误差：拟合斜率相对 1.0 的偏差百分比，表征比例误差(量程缩放)。",
            "零点偏置：拟合截距换算成 mV，表征 0V 处的固定偏差。",
            "满量程误差：最高测试点处板卡读数与万用表真值的差值。",
            "噪声水平 (1σ)：拟合残差的标准差，表征随机噪声与重复性（单向扫描无重复测点时的近似）。",
            "拟合公式：以板卡读数为自变量、万用表真值为因变量的最小二乘直线 y = kx + b，R² 为决定系数(越接近 1 越线性)。",
            "精度等级：按 最大绝对误差/允许阈值 的比值划分 —— ≤30% 为 A 级，≤60% 为 B 级，≤85% 为 C 级，≤100% 为 D 级(临界)，>100% 判不合格。",
        ]
        for note in notes:
            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
            ws.cell(cur_row, 1, f"· {note}").font = font_norm
            ws.cell(cur_row, 1).alignment = Alignment(horizontal="left", vertical="center")
            ws.row_dimensions[cur_row].height = 16
            cur_row += 1

        cur_row += 1
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
        ws.cell(cur_row, 1, "二、 各模拟量输入通道逐点采集明细").font = font_sec
        ws.cell(cur_row, 1).fill = fill_sec
        ws.row_dimensions[cur_row].height = 24
        cur_row += 1

        detail_headers = ["测试点", "电源设定 (V)", "万用表真值 (V)", "板卡读数 (V)", "绝对误差 (mV)", "相对误差 (%)", "稳定耗时 (ms)", "单点判定"]

        for ch in ch_configs:
            ch_id = ch["id"]
            res = all_ch_results.get(ch_id, [])
            acc = accuracy[ch_id]

            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
            sub_title = (
                f"▶ 通道{ch_id + 1}：{ch['name']} "
                f"（范围 {ch['start_v']}~{ch['stop_v']}V，步进 {ch['step_v']}V，阈值 ±{ch['tol_mv']}mV，限流 {ch['curr_limit']}A）"
            )
            ws.cell(cur_row, 1, sub_title).font = font_bold
            ws.cell(cur_row, 1).fill = PatternFill("solid", fgColor="E9EDF4")
            ws.row_dimensions[cur_row].height = 22
            for c in range(1, 15):
                ws.cell(cur_row, c).border = border_all
            cur_row += 1

            if not res:
                ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
                ws.cell(cur_row, 1, "（该模拟量输入通道尚未执行测试）").font = font_norm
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
            ws.cell(cur_row, 1, f"▌通道{ch_id + 1} {ch['name']} —— 精度小结").font = font_bold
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
                    kc.alignment = Alignment(horizontal="center", vertical="center")
                    kc.border = border_all
                    vc = ws.cell(cur_row, j * 2 + 2, v)
                    vc.font = font_norm
                    vc.alignment = Alignment(horizontal="center", vertical="center")
                    vc.border = border_all
                for c in range(len(chunk) * 2 + 1, 15):
                    ws.cell(cur_row, c).border = border_all
                ws.row_dimensions[cur_row].height = 20
                cur_row += 1

            # 精度等级横幅
            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=14)
            grade_cell = ws.cell(cur_row, 1)
            tol_ratio = acc["max_abs_err_mv"] / ch["tol_mv"] * 100.0 if ch["tol_mv"] else 0.0
            grade_cell.value = (
                f"精度等级：{acc['grade']}    通道判定：{acc['status']}    "
                f"最大误差占阈值 {tol_ratio:.1f}%"
            )
            grade_cell.font = font_bold
            grade_cell.fill = PatternFill("solid", fgColor=acc["grade_fill"])
            grade_cell.alignment = Alignment(horizontal="center", vertical="center")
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

        summary_csv = report_dir / f"Daily_Summary_{now.strftime('%Y%m%d')}.csv"
        file_exists = summary_csv.exists()
        with open(summary_csv, mode="a", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            if not file_exists:
                writer.writerow(["测试时间", "设备编号(SN)", "整机判定"] + [f"通道{c['id']+1}_{c['name']}" for c in ch_configs] + ["报告文件名"])
            ch_states = []
            for ch in ch_configs:
                r_list = all_ch_results.get(ch["id"], [])
                ch_states.append("未测" if not r_list else ("PASS" if all(x["pass"] for x in r_list) else "FAIL"))
            writer.writerow([time_str, common_params["sn"], overall_status] + ch_states + [xlsx_path.name])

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
