"""通道参数配置弹窗（AI / AO 两组各自独立配置）。"""
from __future__ import annotations

from core.qt_compat import QtCore, QtGui, QtWidgets
Qt = QtCore.Qt
QColor = QtGui.QColor
QDialog = QtWidgets.QDialog
QDoubleSpinBox = QtWidgets.QDoubleSpinBox
QHBoxLayout = QtWidgets.QHBoxLayout
QHeaderView = QtWidgets.QHeaderView
QLabel = QtWidgets.QLabel
QMessageBox = QtWidgets.QMessageBox
QPushButton = QtWidgets.QPushButton
QTableWidget = QtWidgets.QTableWidget
QTableWidgetItem = QtWidgets.QTableWidgetItem
QVBoxLayout = QtWidgets.QVBoxLayout

from core.config import save_channels_config
from core.constants import DEFAULT_AO_CHANNELS_CONFIG, DEFAULT_CHANNELS_CONFIG


class ChannelConfigDialog(QDialog):
    """
    通道参数配置弹窗。

    group="AI" → 5 路模拟量输入通道（channels_config.json）
    group="AO" → 3 路模拟量输出通道（ao_channels_config.json）
    """

    def __init__(self, cfg_list: list, parent=None, group: str = "AI"):
        super().__init__(parent)
        self.group = group
        is_ao = (group == "AO")
        self.setWindowTitle("通道参数配置 - 模拟量输出 (AO)" if is_ao
                            else "通道参数配置 - 模拟量输入 (AI)")
        self.resize(820, 320)
        self.cfg_list = [dict(c) for c in cfg_list]

        layout = QVBoxLayout(self)
        tip = QLabel("提示：双击单元格修改参数。设定限流保护可防止接线短路烧毁被测件端口。")
        tip.setStyleSheet("color: #1565C0; font-weight: bold;")
        layout.addWidget(tip)

        if is_ao:
            tip2 = QLabel(
                "模拟量输出通道：电源接被测件 AO 设定/反馈输入端，"
                "万用表与网口探针打在模拟量输出端子。"
            )
            tip2.setWordWrap(True)
            tip2.setStyleSheet("color: #00695C;")
            layout.addWidget(tip2)

        self.table = QTableWidget(len(self.cfg_list), 7)
        self.table.setHorizontalHeaderLabels([
            "通道号", "通道名称", "起始电压 (V)", "终止电压 (V)",
            "步进增量 (V)", "误差阈值 (±mV)", "限流保护 (A)"
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.load_to_table()
        layout.addWidget(self.table)

        # ---- 判稳峰峰阈值（全局参数，与通道参数一起配置）----
        stab_row = QHBoxLayout()
        stab_row.addWidget(QLabel("判稳峰峰阈值:"))
        self.stab_tol_spin = QDoubleSpinBox()
        self.stab_tol_spin.setRange(0.01, 10.0)
        self.stab_tol_spin.setDecimals(2)
        self.stab_tol_spin.setSingleStep(0.05)
        self.stab_tol_spin.setValue(0.20)
        self.stab_tol_spin.setSuffix(" mV")
        self.stab_tol_spin.setToolTip(
            "闭环判稳的峰峰值收敛阈值。\n"
            "连续读取万用表，波动 <= 此值且到位即认为该点已稳定。\n"
            "阈值越大越容易判定稳定，但精度会下降。")
        stab_row.addWidget(self.stab_tol_spin, 1)
        stab_hint = QLabel("（连续读数峰峰值 <= 此值即判稳）")
        stab_hint.setStyleSheet("color: #616161; font-size: 11px;")
        stab_row.addWidget(stab_hint)
        layout.addLayout(stab_row)

        btn_bar = QHBoxLayout()
        reset_btn = QPushButton("恢复默认参数")
        reset_btn.clicked.connect(self.reset_defaults)
        save_btn = QPushButton("💾 保存并应用配置")
        save_btn.setStyleSheet("background-color: #2E7D32; color: white; font-weight: bold; padding: 6px 16px;")
        save_btn.clicked.connect(self.validate_and_accept)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)

        btn_bar.addWidget(reset_btn)
        btn_bar.addStretch()
        btn_bar.addWidget(cancel_btn)
        btn_bar.addWidget(save_btn)
        layout.addLayout(btn_bar)

    def load_to_table(self):
        for row, ch in enumerate(self.cfg_list):
            id_item = QTableWidgetItem(f"通道{row + 1}")
            id_item.setFlags(id_item.flags() & ~Qt.ItemIsEditable)
            id_item.setTextAlignment(Qt.AlignCenter)
            id_item.setBackground(QColor("#EEEEEE"))

            vals = [
                ch["name"],
                f"{ch['start_v']:.3f}".rstrip("0").rstrip(".") or "0",
                f"{ch['stop_v']:.2f}",
                f"{ch['step_v']:.2f}",
                f"{ch['tol_mv']:.2f}",
                f"{ch['curr_limit']:.3f}",
            ]
            self.table.setItem(row, 0, id_item)
            for col, text in enumerate(vals, start=1):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, col, item)

    def reset_defaults(self):
        defaults = (DEFAULT_AO_CHANNELS_CONFIG if self.group == "AO"
                     else DEFAULT_CHANNELS_CONFIG)
        self.cfg_list = [dict(c) for c in defaults]
        self.load_to_table()

    def validate_and_accept(self):
        new_list = []
        try:
            for row in range(self.table.rowCount()):
                name = self.table.item(row, 1).text().strip()
                start_v = float(self.table.item(row, 2).text())
                stop_v = float(self.table.item(row, 3).text())
                step_v = float(self.table.item(row, 4).text())
                tol_mv = float(self.table.item(row, 5).text())
                curr_limit = float(self.table.item(row, 6).text())

                if not name:
                    raise ValueError(f"通道{row+1} 名称不能为空")
                if start_v < 0 or stop_v <= start_v or stop_v > 12.0:
                    raise ValueError(f"通道{row+1} ({name}) 电压范围非法（需满足 0 <= 起始 < 终止 <= 12V）")
                if step_v <= 0 or step_v > (stop_v - start_v):
                    raise ValueError(f"通道{row+1} ({name}) 步进值不合理")
                if tol_mv <= 0 or curr_limit <= 0 or curr_limit > 1.0:
                    raise ValueError(f"通道{row+1} ({name}) 阈值或限流保护值超出安全范围")

                updated = dict(self.cfg_list[row])
                updated.update({
                    "name": name, "start_v": start_v, "stop_v": stop_v,
                    "step_v": step_v, "tol_mv": tol_mv, "curr_limit": curr_limit,
                })
                new_list.append(updated)
        except ValueError as e:
            QMessageBox.warning(self, "参数校验失败", str(e))
            return

        self.cfg_list = new_list
        save_channels_config(self.cfg_list, self.group)
        self.accept()
