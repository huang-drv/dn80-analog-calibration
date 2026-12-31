"""模拟量校准：测试模式选择（精度 / 校准 / 校准+精度）。

【说明】
    一组「测试模式」切换按钮，嵌在主窗口「2. 分路测试」分组里：
        精度         → 通道按钮只做精度测试（原有流程）
        校准         → 通道按钮只做校准
        校准 + 精度  → 通道按钮先校准，校准完成 0.5s 后自动接着做精度测试

    开始按钮就是各通道原有的按钮，本模块不新增任何按钮。

本模块只负责界面与模式状态，不含校准采集流程。
"""
from __future__ import annotations

from core.qt_compat import QtCore, QtWidgets
Qt, Signal = QtCore.Qt, QtCore.Signal
QGroupBox = QtWidgets.QGroupBox
QLabel = QtWidgets.QLabel
QPushButton = QtWidgets.QPushButton
QSizePolicy = QtWidgets.QSizePolicy
QVBoxLayout = QtWidgets.QVBoxLayout

from core.constants import (
    MODE_CALIBRATE, MODE_CAL_THEN_PREC, MODE_LABELS, MODE_PRECISION,
)

# 三个模式常量与文案统一放在 core/constants.py，
# 这里只做向后兼容的再导出（其他模块可能从本模块导入）。
__all__ = [
    "MODE_PRECISION", "MODE_CALIBRATE", "MODE_CAL_THEN_PREC",
    "MODE_LABELS", "CAL_TO_PRECISION_DELAY_S", "CalibrationPanel",
]

# 校准完成后，等待多久再开始精度测试（秒）
CAL_TO_PRECISION_DELAY_S = 0.5


class CalibrationPanel(QGroupBox):
    """
    「测试模式」选择面板。

    对外接口：
        .mode              -> 当前模式 (MODE_PRECISION / MODE_CALIBRATE / MODE_CAL_THEN_PREC)
        .is_calibrate      -> 是否需要先做校准
        .is_precision      -> 是否需要做精度测试
        .mode_changed(str) -> 模式切换信号
        .set_status(text)  -> 更新状态文案
    """

    mode_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__("测试模式", parent)
        self._default_mode = MODE_CAL_THEN_PREC
        self._mode = self._default_mode
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        lay = QVBoxLayout(self)
        lay.setSpacing(6)
        lay.setContentsMargins(8, 6, 8, 6)

        # --- 模式切换按键（单个按键：按钮即显示，点一下切到下一个模式）---
        # 顺序：精度 → 校准 → 校+精 → 精度 ……
        self._mode_order = (MODE_PRECISION, MODE_CALIBRATE, MODE_CAL_THEN_PREC)
        self.toggle_btn = QPushButton()
        self.toggle_btn.setFixedHeight(36)
        self.toggle_btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.toggle_btn.setToolTip(
            "点一下切换到下一个模式：\n"
            "【精度】只做精度测试（原有流程）。\n"
            "【校准】只做校准，解算增益与零点偏移。\n"
            "【校+精】先校准，校准完成后 0.5 秒自动接着做精度测试。")
        self.toggle_btn.setCursor(Qt.PointingHandCursor)
        self.toggle_btn.clicked.connect(self._on_toggle_clicked)

        # --- 状态提示 ---
        self.hint_lbl = QLabel()
        self.hint_lbl.setWordWrap(True)
        self.hint_lbl.setMinimumHeight(28)
        self.hint_lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.hint_lbl.setStyleSheet("font-size: 10px; color: #616161;")

        lay.addWidget(self.toggle_btn)
        lay.addWidget(self.hint_lbl)

        self._apply_mode(self._default_mode)

    # ---------------- 属性 ----------------
    @property
    def mode(self) -> str:
        """当前模式：MODE_PRECISION / MODE_CALIBRATE / MODE_CAL_THEN_PREC"""
        return self._mode

    @property
    def is_calibrate(self) -> bool:
        """是否需要先做校准"""
        return self._mode in (MODE_CALIBRATE, MODE_CAL_THEN_PREC)

    @property
    def is_precision(self) -> bool:
        """是否需要做精度测试"""
        return self._mode in (MODE_PRECISION, MODE_CAL_THEN_PREC)

    def set_mode(self, mode: str):
        if mode in self._mode_order:
            self._apply_mode(mode)
            self.mode_changed.emit(mode)

    # ---------------- 事件 ----------------
    def _on_toggle_clicked(self):
        """单键切换：点一下切到下一个模式（循环）"""
        idx = self._mode_order.index(self._mode)
        mode = self._mode_order[(idx + 1) % len(self._mode_order)]
        self._apply_mode(mode)
        self.mode_changed.emit(mode)

    def _apply_mode(self, mode: str):
        """套用当前模式的文案与配色（按钮本身就是显示）"""
        self._mode = mode
        label = MODE_LABELS.get(mode, mode)
        self.toggle_btn.setText(label)

        colors = {
            MODE_PRECISION: "#1565C0",   # 蓝
            MODE_CALIBRATE: "#6A1B9A",   # 紫
            MODE_CAL_THEN_PREC: "#00695C",  # 青绿
        }
        color = colors.get(mode, "#1565C0")
        self.toggle_btn.setStyleSheet(
            f"QPushButton {{ font-size: 14px; font-weight: bold; padding: 6px 10px; "
            f"border: none; border-radius: 4px; "
            f"background-color: {color}; color: white; }}"
            f"QPushButton:hover {{ background-color: {color}; }}"
            f"QPushButton:disabled {{ background-color: #B0BEC5; color: #ECEFF1; }}")

    def set_status(self, text: str, level: str = "INFO"):
        """更新细状态提示"""
        colors = {
            "INFO": "#616161",
            "OK": "#1B5E20",
            "WARN": "#B8860B",
            "ERR": "#B71C1C",
            "BUSY": "#6A1B9A",
        }
        self.hint_lbl.setText(text)
        self.hint_lbl.setStyleSheet(
            f"color: {colors.get(level, '#616161')}; font-size: 10px; font-weight: bold;")

    def set_busy(self, busy: bool):
        """测试进行中：锁定模式切换"""
        self.toggle_btn.setEnabled(not busy)
