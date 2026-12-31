"""单通道图表 + 明细表格页签。"""
from __future__ import annotations

from core.qt_compat import QtCore, QtGui, QtWidgets
import pyqtgraph as pg
Qt = QtCore.Qt
QColor, QFont = QtGui.QColor, QtGui.QFont
QHeaderView = QtWidgets.QHeaderView
QHBoxLayout = QtWidgets.QHBoxLayout
QTableWidget = QtWidgets.QTableWidget
QTableWidgetItem = QtWidgets.QTableWidgetItem
QVBoxLayout = QtWidgets.QVBoxLayout
QWidget = QtWidgets.QWidget


from core.constants import GROUP_AI, GROUP_AO, format_v_range


def _fmt_v(v: float) -> str:
    """电压显示：去掉多余的尾随 0，但 0.01 这类小数要完整保留"""
    s = f"{float(v):.3f}".rstrip("0").rstrip(".")
    return s if s else "0"


class ChannelViewTab(QWidget):
    def __init__(self, ch_cfg: dict, group: str = GROUP_AI):
        super().__init__()
        self.group = group
        self.x_set, self.y_dmm, self.y_brd, self.y_err = [], [], [], []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        charts = QHBoxLayout()
        charts.setSpacing(4)
        self.vol_plot = pg.PlotWidget()
        self.vol_plot.addLegend()
        self.vol_plot.showGrid(x=True, y=True)
        self.curve_dmm = self.vol_plot.plot(pen=pg.mkPen("#00E676", width=2), symbol="o", symbolSize=6, name="万用表标准值")
        self.curve_brd = self.vol_plot.plot(pen=pg.mkPen("#FF9100", width=2, style=Qt.DashLine), symbol="x", symbolSize=7, name="被测件读数")

        self.err_plot = pg.PlotWidget()
        self.err_plot.showGrid(x=True, y=True)
        self.curve_err = self.err_plot.plot(pen=pg.mkPen("#29B6F6", width=2), symbol="s", symbolSize=6)
        self.limit_pos = pg.InfiniteLine(pos=ch_cfg["tol_mv"], angle=0, pen=pg.mkPen("#FF5252", style=Qt.DashLine))
        self.limit_neg = pg.InfiniteLine(pos=-ch_cfg["tol_mv"], angle=0, pen=pg.mkPen("#FF5252", style=Qt.DashLine))
        self.err_plot.addItem(self.limit_pos)
        self.err_plot.addItem(self.limit_neg)

        charts.addWidget(self.vol_plot)
        charts.addWidget(self.err_plot)
        # 曲线区占大头（8 : 2）
        layout.addLayout(charts, stretch=8)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "序号", "电源设定 (V)", "万用表真值 (V)", "被测件读数 (V)",
            "绝对误差 (mV)", "相对误差 (%)", "稳定耗时 (ms)", "单点判定"
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        # 行高压缩，让下面表格占更少空间
        self.table.verticalHeader().setDefaultSectionSize(18)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 表格区只占小头（2 : 8）
        layout.addWidget(self.table, stretch=2)

        self.apply_config(ch_cfg)

    def apply_config(self, ch_cfg: dict):
        is_ao = (self.group == GROUP_AO)
        ch_no = f"AO通道{ch_cfg['id']+1}" if is_ao else f"通道{ch_cfg['id']+1}"
        rng = format_v_range(ch_cfg["start_v"], ch_cfg["stop_v"])
        self.vol_plot.setTitle(
            f"{ch_no} [{ch_cfg['name']}] - 标准值 vs 被测件读数 ({rng})")
        self.err_plot.setTitle(
            f"{ch_no} [{ch_cfg['name']}] - 绝对误差 (mV) [阈值 ±{ch_cfg['tol_mv']}mV]")
        self.limit_pos.setValue(ch_cfg["tol_mv"])
        self.limit_neg.setValue(-ch_cfg["tol_mv"])

    def clear_data(self):
        self.table.setRowCount(0)
        self.x_set.clear()
        self.y_dmm.clear()
        self.y_brd.clear()
        self.y_err.clear()
        self.curve_dmm.setData([], [])
        self.curve_brd.setData([], [])
        self.curve_err.setData([], [])

    def load_results(self, results: list, ch_cfg: dict | None = None):
        """整体载入一组逐点数据（用于导入历史报告）"""
        self.clear_data()
        if ch_cfg:
            self.apply_config(ch_cfg)
        for r in results:
            self.append_point(
                r["idx"], r["set_v"], r["dmm_v"], r["board_v"],
                r["abs_err_mv"], r["rel_err_pct"], r["settle_ms"], r["pass"],
            )

    def append_point(self, idx, set_v, dmm_v, board_v, abs_err_mv, rel_err_pct, settle_ms, is_pass):
        self.x_set.append(set_v)
        self.y_dmm.append(dmm_v)
        self.y_brd.append(board_v)
        self.y_err.append(abs_err_mv)

        self.curve_dmm.setData(self.x_set, self.y_dmm)
        self.curve_brd.setData(self.x_set, self.y_brd)
        self.curve_err.setData(self.x_set, self.y_err)

        row = self.table.rowCount()
        self.table.insertRow(row)
        items = [
            str(idx), f"{set_v:.3f}", f"{dmm_v:.5f}", f"{board_v:.4f}",
            f"{abs_err_mv:+.3f}", f"{rel_err_pct:+.3f}%" if abs(dmm_v) > 1e-4 else "—",
            f"{settle_ms}", "PASS" if is_pass else "FAIL"
        ]
        for col, text in enumerate(items):
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignCenter)
            if col == 7:
                item.setFont(QFont("微软雅黑", 9, QFont.Bold))
                item.setBackground(QColor("#C8E6C9" if is_pass else "#FFCDD2"))
                item.setForeground(QColor("#1B5E20" if is_pass else "#B71C1C"))
            self.table.setItem(row, col, item)
        self.table.scrollToBottom()
