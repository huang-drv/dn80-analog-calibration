"""
报告导入解析。

读取本程序生成的 Excel 汇总报告，还原出各通道的逐点采集数据，
用于回看历史测试数据的曲线。

报告结构（见 report.py）：
    Sheet1「模拟量输入测试报告」
      行 2      设备编号 (SN)
      「二、各模拟量输入通道逐点采集明细」之后
      ▶ 通道N：名称 （范围 a~bV，步进 cV，阈值 ±d mV，限流 e A）   ← 通道头
      测试点 | 电源设定 | 万用表真值 | 板卡读数 | ...            ← 明细表头
      数据行...
"""
from __future__ import annotations

import re
from pathlib import Path

import openpyxl

# 通道头：▶ 通道3：阀门开度 （范围 0.0~5.0V，步进 0.5V，阈值 ±5.0mV，限流 0.05A）
_CH_HEAD_RE = re.compile(
    r"▶\s*通道\s*(\d+)\s*[：:]\s*(?P<name>.*?)\s*"
    r"[（(]\s*范围\s*(?P<start>[\d.]+)\s*~\s*(?P<stop>[\d.]+)\s*V\s*[，,]\s*"
    r"步进\s*(?P<step>[\d.]+)\s*V\s*[，,]\s*"
    r"阈值\s*±\s*(?P<tol>[\d.]+)\s*mV\s*[，,]\s*"
    r"限流\s*(?P<curr>[\d.]+)\s*A"
)

# 稳定耗时可能是 "123" 或 "123(超时)"
_SETTLE_RE = re.compile(r"^\s*(\d+)")


def _to_float(text) -> float | None:
    """把单元格转成 float；'—' 或空返回 None"""
    if text is None:
        return None
    s = str(text).strip().replace("—", "").replace("－", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _row_texts(ws, row_idx: int) -> list[str]:
    return ["" if c.value is None else str(c.value).strip()
            for c in ws[row_idx]]


def _parse_channel_head(text: str) -> dict | None:
    m = _CH_HEAD_RE.search(text)
    if not m:
        return None
    return {
        "id": int(m.group(1)) - 1,
        "name": m.group("name").strip(),
        "start_v": float(m.group("start")),
        "stop_v": float(m.group("stop")),
        "step_v": float(m.group("step")),
        "tol_mv": float(m.group("tol")),
        "curr_limit": float(m.group("curr")),
    }


def _parse_data_row(cells: list[str]) -> dict | None:
    """把一行明细转成结果字典；不是数据行返回 None"""
    if not cells or not cells[0].isdigit():
        return None
    try:
        idx = int(cells[0])
    except ValueError:
        return None

    set_v = _to_float(cells[1])
    dmm_v = _to_float(cells[2])
    board_v = _to_float(cells[3])
    abs_err_mv = _to_float(cells[4])
    if set_v is None or dmm_v is None or board_v is None:
        return None

    rel_err_pct = _to_float(cells[5]) or 0.0
    m = _SETTLE_RE.match(cells[6]) if len(cells) > 6 else None
    settle_ms = int(m.group(1)) if m else 0
    stable = bool(m) and "超时" not in cells[6]
    passed = len(cells) > 7 and cells[7].strip().upper() == "PASS"

    return {
        "idx": idx,
        "set_v": set_v,
        "dmm_v": dmm_v,
        "board_v": board_v,
        "abs_err_mv": abs_err_mv if abs_err_mv is not None else 0.0,
        "rel_err_pct": rel_err_pct,
        "settle_ms": settle_ms,
        "stable": stable,
        "pass": passed,
    }


def load_report(path: str | Path) -> dict:
    """
    解析 Excel 报告。

    返回:
        {
            "sn": "SN2026001",
            "generated_at": "2026-12-03 21:30:00",
            "channels": {
                0: {"name": ..., "start_v": ..., "stop_v": ..., "step_v": ...,
                    "tol_mv": ..., "curr_limit": ..., "results": [ {...}, ... ]},
                ...
            }
        }
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"文件不存在：{path}")

    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.worksheets[0]

    sn = ""
    generated_at = ""
    channels: dict[int, dict] = {}

    rows = list(ws.iter_rows(values_only=True))
    detail_start = None
    for i, row in enumerate(rows):
        first = "" if row[0] is None else str(row[0])
        if "设备编号" in first:
            sn = "" if len(row) < 2 or row[1] is None else str(row[1]).strip()
        if "报告生成时间" in first:
            generated_at = "" if len(row) < 2 or row[1] is None else str(row[1]).strip()
        if "逐点采集明细" in first:
            detail_start = i
            break

    if detail_start is None:
        raise ValueError(
            "这不是本程序生成的报告文件。\n"
            "未找到「二、各模拟量输入通道逐点采集明细」章节。"
        )

    current: dict | None = None
    skip_header = False

    for row in rows[detail_start + 1:]:
        cells = ["" if v is None else str(v).strip() for v in row]

        head = _parse_channel_head(cells[0] if cells else "")
        if head:
            current = dict(head)
            current["results"] = []
            channels[current["id"]] = current
            skip_header = True
            continue

        if current is None:
            continue

        # 明细表头行：测试点 | 电源设定 ...
        if cells and cells[0] == "测试点":
            skip_header = False
            continue

        record = _parse_data_row(cells)
        if record is not None:
            current["results"].append(record)
            continue

        # 遇到非数据行（精度小结横幅 / 空行）→ 结束当前通道
        if cells and cells[0].startswith("▌"):
            current = None
            skip_header = False

    if not channels:
        raise ValueError("报告中没有找到任何通道的采集数据。")

    # 过滤掉没有数据的通道
    channels = {k: v for k, v in channels.items() if v["results"]}

    if not channels:
        raise ValueError("报告中所有通道都没有采集数据。")

    return {
        "sn": sn,
        "generated_at": generated_at,
        "channels": channels,
        "source": path.name,
    }
