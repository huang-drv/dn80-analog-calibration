"""
历史报告查看窗口（独立窗口）。

用途：加载本程序生成的 Excel 报告，查看/对比历史采集曲线。
与主窗口完全独立 —— 不共享 all_ch_results，不会污染当前测试状态。

支持同时加载多份报告，在同一张图上叠加对比。
"""
from __future__ import annotations

from core.qt_compat import QtCore, QtGui, QtWidgets
import pyqtgraph as pg
Qt = QtCore.Qt
QColor, QFont = QtGui.QColor, QtGui.QFont
QComboBox = QtWidgets.QComboBox
QFileDialog = QtWidgets.QFileDialog
QGroupBox = QtWidgets.QGroupBox
QHBoxLayout = QtWidgets.QHBoxLayout
QHeaderView = QtWidgets.QHeaderView
QLabel = QtWidgets.QLabel
QListWidget = QtWidgets.QListWidget
QMessageBox = QtWidgets.QMessageBox
QPushButton = QtWidgets.QPushButton
QTableWidget = QtWidgets.QTableWidget
QTableWidgetItem = QtWidgets.QTableWidgetItem
QVBoxLayout = QtWidgets.QVBoxLayout
QWidget = QtWidgets.QWidget

from core.config import load_channels_config
from core.constants import GROUP_AI, GROUP_AO, format_v_range
from core.importer import load_report


def _fmt_v(v: float) -> str:
    """电压显示：去掉多余的尾随 0，但 0.01 这类小数要完整保留"""
    s = f"{float(v):.3f}".rstrip("0").rstrip(".")
    return s if s else "0"

# 叠加曲线配色（循环使用）
CURVE_COLORS = [
    "#00E676", "#FF9100", "#29B6F6", "#FF5252", "#FFD740",
    "#B388FF", "#FF4081", "#18FFFF", "#69F0AE", "#FFAB00",
]


class HistoryViewerWindow(QWidget):
    """独立的历史报告查看 / 对比窗口"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("历史报告查看")
        self.resize(1240, 780)

        self.ch_configs = load_channels_config(GROUP_AI)
        self.ao_ch_configs = load_channels_config(GROUP_AO)
        # 已加载的报告：{显示名: {"path", "sn", "generated_at", "channels", "ao_channels", "color"}}
        self.reports: dict[str, dict] = {}
        self._color_idx = 0
        # 当前查看的分组：AI / AO
        self.group = GROUP_AI

        self._init_ui()
        self._refresh_ui()

    # ---------------- UI ----------------
    def _init_ui(self):
        layout = QVBoxLayout(self)

        # ---- 顶部工具栏 ----
        bar = QHBoxLayout()
        self.load_btn = QPushButton("📂 加载报告")
        self.load_btn.setStyleSheet(
            "background-color: #00695C; color: white; font-size: 13px; "
            "font-weight: bold; padding: 8px 14px;")
        self.load_btn.clicked.connect(self.load_reports)

        self.remove_btn = QPushButton("➖ 移除选中")
        self.remove_btn.clicked.connect(self.remove_selected)

        self.clear_btn = QPushButton("🗑 清空全部")
        self.clear_btn.clicked.connect(self.clear_all)

        self.group_combo = QComboBox()
        self.group_combo.addItem("模拟量输入 (AI)", GROUP_AI)
        self.group_combo.addItem("模拟量输出 (AO)", GROUP_AO)
        self.group_combo.setFixedWidth(140)
        self.group_combo.currentIndexChanged.connect(self._on_group_changed)

        self.ch_combo = QComboBox()
        self.ch_combo.setFixedWidth(220)
        self.ch_combo.currentIndexChanged.connect(self._on_channel_changed)

        self.list_widget = QListWidget()
        self.list_widget.setFixedWidth(260)
        self.list_widget.itemSelectionChanged.connect(self._on_selection_changed)

        bar.addWidget(self.load_btn)
        bar.addWidget(self.remove_btn)
        bar.addWidget(self.clear_btn)
        bar.addSpacing(20)
        bar.addWidget(QLabel("分组:"))
        bar.addWidget(self.group_combo)
        bar.addWidget(QLabel("通道:"))
        bar.addWidget(self.ch_combo)
        bar.addStretch()
        bar.addWidget(QLabel("已加载:"))
        bar.addWidget(self.list_widget)
        layout.addLayout(bar)

        # ---- 图表区 ----
        charts = QHBoxLayout()

        self.vol_plot = pg.PlotWidget()
        self.vol_plot.addLegend()
        self.vol_plot.showGrid(x=True, y=True)
        self.vol_plot.setLabel("bottom", "电源设定电压 (V)")
        self.vol_plot.setLabel("left", "电压 (V)")

        self.err_plot = pg.PlotWidget()
        self.err_plot.showGrid(x=True, y=True)
        self.err_plot.setLabel("bottom", "电源设定电压 (V)")
        self.err_plot.setLabel("left", "绝对误差 (mV)")
        self.limit_pos = pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen("#FF5252", style=Qt.DashLine))
        self.limit_neg = pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen("#FF5252", style=Qt.DashLine))
        self.err_plot.addItem(self.limit_pos)
        self.err_plot.addItem(self.limit_neg)

        charts.addWidget(self.vol_plot)
        charts.addWidget(self.err_plot)
        layout.addLayout(charts, stretch=5)

        # ---- 明细表 ----
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "报告", "测试点", "电源设定 (V)", "万用表真值 (V)", "被测件读数 (V)",
            "绝对误差 (mV)", "相对误差 (%)", "单点判定",
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.table, stretch=4)

    # ---------------- 载入 ----------------
    def load_reports(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择报告文件（可多选）", "", "Excel 报告 (*.xlsx)"
        )
        if not paths:
            return

        ok_count = 0
        errors = []
        for p in paths:
            try:
                data = load_report(p)
            except Exception as e:
                errors.append(f"{p}\n  {e}")
                continue
            self._add_report(data)
            ok_count += 1

        self._refresh_ui()

        if errors:
            QMessageBox.warning(
                self, "部分文件导入失败",
                f"成功 {ok_count} 个，失败 {len(errors)} 个：\n\n" + "\n\n".join(errors),
            )
        elif ok_count:
            self.append_log(f"已加载 {ok_count} 份历史报告", "OK")

    def _add_report(self, data: dict):
        """把一份解析好的报告加入对比集合"""
        # 显示名：SN + 时间，同名时加序号
        base = data.get("sn") or "未知设备"
        ts = (data.get("generated_at") or "")[5:16].replace("-", "/")
        name = f"{base} {ts}".strip()
        if name in self.reports:
            i = 2
            while f"{name} ({i})" in self.reports:
                i += 1
            name = f"{name} ({i})"

        color = CURVE_COLORS[self._color_idx % len(CURVE_COLORS)]
        self._color_idx += 1

        self.reports[name] = {
            "sn": data.get("sn", ""),
            "generated_at": data.get("generated_at", ""),
            "channels": data.get("channels", {}),
            "ao_channels": data.get("ao_channels", {}),
            "color": color,
            "source": data.get("source", ""),
        }
        self.list_widget.addItem(name)
        self.list_widget.item(self.list_widget.count() - 1).setForeground(
            QColor(color))

    def remove_selected(self):
        for item in self.list_widget.selectedItems():
            self.reports.pop(item.text(), None)
            self.list_widget.takeItem(self.list_widget.row(item))
        self._refresh_ui()

    def clear_all(self):
        self.reports.clear()
        self.list_widget.clear()
        self._refresh_ui()

    # ---------------- 刷新显示 ----------------
    def _on_group_changed(self, _idx):
        self.group = self.group_combo.currentData() or GROUP_AI
        self._refresh_ui()

    def _on_channel_changed(self, _idx):
        self._refresh_ui()

    def _on_selection_changed(self):
        # 选中即高亮，其余淡化
        self._refresh_ui()

    def _current_configs(self) -> list:
        """当前分组的通道配置列表"""
        return self.ao_ch_configs if self.group == GROUP_AO else self.ch_configs

    def _refresh_ui(self):
        """按当前分组与通道重绘所有曲线和表格"""
        ch_idx = self.ch_combo.currentIndex()
        configs = self._current_configs()
        is_ao = (self.group == GROUP_AO)
        ch_prefix = "AO" if is_ao else ""

        self.vol_plot.clear()
        self.err_plot.clear()
        self.vol_plot.addLegend()
        self.table.setRowCount(0)

        # 重新加阈值线（clear 会移除）
        tol = None
        if 0 <= ch_idx < len(configs):
            tol = configs[ch_idx]["tol_mv"]
            self.limit_pos.setValue(tol)
            self.limit_neg.setValue(-tol)
            self.err_plot.addItem(self.limit_pos)
            self.err_plot.addItem(self.limit_neg)

        selected = {i.text() for i in self.list_widget.selectedItems()}

        for name, rep in self.reports.items():
            # 按分组取对应的通道集合
            src = rep.get("ao_channels", {}) if is_ao else rep.get("channels", {})
            ch = src.get(ch_idx)
            if not ch:
                continue
            color = rep["color"]
            dimmed = bool(selected) and name not in selected
            alpha = 70 if dimmed else 255

            xs = [r["set_v"] for r in ch["results"]]
            ys = [r["dmm_v"] for r in ch["results"]]
            ys_brd = [r["board_v"] for r in ch["results"]]
            ys_err = [r["abs_err_mv"] for r in ch["results"]]

            pen_ref = pg.mkPen(QColor(0, 230, 118, alpha), width=2)
            pen_brd = pg.mkPen(QColor(255, 145, 0, alpha), width=2, style=Qt.DashLine)
            pen_err = pg.mkPen(QColor(color).darker(140), width=2)

            self.vol_plot.plot(xs, ys, pen=pen_ref, symbol="o", symbolSize=5,
                               name=f"{name} 标准值")
            self.vol_plot.plot(xs, ys_brd, pen=pen_brd, symbol="x", symbolSize=6,
                               name=f"{name} 被测件")
            self.err_plot.plot(xs, ys_err, pen=pen_err, symbol="s", symbolSize=5,
                               name=f"{name}")

            # 明细表
            for r in ch["results"]:
                row = self.table.rowCount()
                self.table.insertRow(row)
                items = [
                    name, str(r["idx"]), f"{r['set_v']:.3f}", f"{r['dmm_v']:.5f}",
                    f"{r['board_v']:.4f}", f"{r['abs_err_mv']:+.3f}",
                    f"{r['rel_err_pct']:+.3f}%" if abs(r["dmm_v"]) > 1e-4 else "—",
                    "PASS" if r["pass"] else "FAIL",
                ]
                for col, text in enumerate(items):
                    item = QTableWidgetItem(text)
                    item.setTextAlignment(Qt.AlignCenter)
                    if col == 0:
                        item.setForeground(QColor(color))
                    if col == 7:
                        item.setFont(QFont("微软雅黑", 9, QFont.Bold))
                        item.setBackground(
                            QColor("#C8E6C9" if r["pass"] else "#FFCDD2"))
                        item.setForeground(
                            QColor("#1B5E20" if r["pass"] else "#B71C1C"))
                    self.table.setItem(row, col, item)

        # 标题
        if 0 <= ch_idx < len(configs):
            cfg = configs[ch_idx]
            ch_no = f"{ch_prefix}通道{ch_idx+1}"
            rng = format_v_range(cfg["start_v"], cfg["stop_v"])
            self.vol_plot.setTitle(
                f"{ch_no} [{cfg['name']}] - 标准值 vs 被测件读数 ({rng})")
            self.err_plot.setTitle(
                f"{ch_no} [{cfg['name']}] - 绝对误差 (mV) [阈值 ±{tol}mV]")
        else:
            self.vol_plot.setTitle("电压对比")
            self.err_plot.setTitle("绝对误差")

        if not self.reports:
            self.vol_plot.setTitle("电压对比（未加载报告）")
            self.err_plot.setTitle("绝对误差（未加载报告）")

        # 通道下拉：按当前分组重建
        if self.ch_combo.count() != len(configs):
            cur = self.ch_combo.currentIndex()
            self.ch_combo.blockSignals(True)
            self.ch_combo.clear()
            for cfg in configs:
                self.ch_combo.addItem(f"{ch_prefix}通道{cfg['id']+1}: {cfg['name']}")
            self.ch_combo.setCurrentIndex(max(0, cur))
            self.ch_combo.blockSignals(False)

    def append_log(self, msg: str, level: str = "INFO"):
        # 历史窗口是独立窗口，日志直接输出到控制台
        print(f"[{level}] {msg}")
