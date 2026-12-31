"""
实时日志窗口（独立窗口，调试用）。

与「历史报告查看」窗口一样是可独立打开的窗口，
但不共享任何测试数据，只接收主窗口转发过来的日志行。

特点：
    • 实时追加，带级别配色（INFO / OK / WARN / ERR / DEBUG）
    • 支持按关键字过滤、只看某级别
    • 支持自动滚动（可关）、清空、另存为文本
    • 保留最近 N 行（默认 5000），避免长时间调试把内存撑爆
"""
from __future__ import annotations

from datetime import datetime

from core.qt_compat import QtCore, QtGui, QtWidgets
Qt = QtCore.Qt
QColor = QtGui.QColor
QFont = QtGui.QFont
QTextCharFormat = QtGui.QTextCharFormat
QTextCursor = QtGui.QTextCursor
QCheckBox = QtWidgets.QCheckBox
QComboBox = QtWidgets.QComboBox
QFileDialog = QtWidgets.QFileDialog
QHBoxLayout = QtWidgets.QHBoxLayout
QLabel = QtWidgets.QLabel
QLineEdit = QtWidgets.QLineEdit
QMessageBox = QtWidgets.QMessageBox
QPlainTextEdit = QtWidgets.QPlainTextEdit
QPushButton = QtWidgets.QPushButton
QVBoxLayout = QtWidgets.QVBoxLayout
QWidget = QtWidgets.QWidget

# 各级别的前缀与颜色（与主窗口 append_log 的标记保持一致）
LEVEL_PREFIX = {
    "INFO": "",
    "OK": "[OK]",
    "WARN": "[WARN]",
    "ERR": "[ERR]",
    "DEBUG": "[DBG]",
}

LEVEL_COLOR = {
    "INFO": "#D4D4D4",
    "OK": "#69F0AE",
    "WARN": "#FFD740",
    "ERR": "#FF5252",
    "DEBUG": "#9E9E9E",
}

# 保留的最大行数（超出后丢弃最旧的）
MAX_LINES = 5000


class LogWindow(QWidget):
    """独立日志窗口：实时显示程序日志"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("运行日志")
        self.resize(1000, 600)

        # 完整日志（不过滤），用于「另存为」与级别过滤
        self._lines: list[tuple[str, str, str]] = []   # (时间, 级别, 正文)

        self._init_ui()

    # ---------------- UI ----------------
    def _init_ui(self):
        layout = QVBoxLayout(self)

        # ---- 顶部工具栏 ----
        bar = QHBoxLayout()

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("过滤关键字（回车生效）…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setFixedWidth(240)
        self.filter_edit.returnPressed.connect(self._apply_filter)

        self.level_combo = QComboBox()
        self.level_combo.addItem("全部级别", "")
        for lv in ("INFO", "OK", "WARN", "ERR", "DEBUG"):
            self.level_combo.addItem(lv, lv)
        self.level_combo.setFixedWidth(110)
        self.level_combo.currentIndexChanged.connect(self._apply_filter)

        self.auto_scroll_chk = QCheckBox("自动滚动")
        self.auto_scroll_chk.setChecked(True)

        self.clear_btn = QPushButton("🗑 清空")
        self.clear_btn.clicked.connect(self.clear)

        self.save_btn = QPushButton("💾 另存为…")
        self.save_btn.clicked.connect(self.save_to_file)

        bar.addWidget(QLabel("过滤:"))
        bar.addWidget(self.filter_edit)
        bar.addWidget(QLabel("级别:"))
        bar.addWidget(self.level_combo)
        bar.addWidget(self.auto_scroll_chk)
        bar.addStretch()
        bar.addWidget(self.clear_btn)
        bar.addWidget(self.save_btn)
        layout.addLayout(bar)

        # ---- 日志正文 ----
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.text.setFont(QFont("Consolas", 9))
        self.text.setStyleSheet(
            "QPlainTextEdit { background-color: #1E1E1E; color: #D4D4D4; "
            "border: 1px solid #424242; }")
        layout.addWidget(self.text, 1)

        # ---- 底部状态 ----
        self.status = QLabel("0 条")
        self.status.setStyleSheet("font-size: 10px; color: #616161;")
        layout.addWidget(self.status)

    # ---------------- 日志写入 ----------------
    def append(self, msg: str, level: str = "INFO", ts: str | None = None):
        """追加一条日志（由主窗口转发调用）

        ts 为 None 时用当前时间；回灌历史日志时可传入原始时间戳。
        """
        if not msg:
            return

        if not ts:
            ts = datetime.now().strftime("%H:%M:%S")
        self._lines.append((ts, level, msg))

        # 超出上限就丢弃最旧的
        if len(self._lines) > MAX_LINES:
            del self._lines[:len(self._lines) - MAX_LINES]
            self._rebuild()

        if not self._passes_filter(level, msg):
            self._update_status()
            return

        prefix = LEVEL_PREFIX.get(level, "")
        line = f"[{ts}] {prefix} {msg}".strip()
        self._append_line(line, level)
        self._update_status()

    def _append_line(self, line: str, level: str):
        """把一行写入正文（带级别配色）"""
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(LEVEL_COLOR.get(level, "#D4D4D4")))

        self.text.moveCursor(QTextCursor.End)
        cursor = self.text.textCursor()
        cursor.insertText(line + "\n", fmt)
        self.text.setTextCursor(cursor)

        if self.auto_scroll_chk.isChecked():
            self.text.verticalScrollBar().setValue(
                self.text.verticalScrollBar().maximum())

    def _passes_filter(self, level: str, msg: str) -> bool:
        """按级别 + 关键字过滤"""
        want_level = self.level_combo.currentData()
        if want_level and level != want_level:
            return False
        kw = self.filter_edit.text().strip()
        if kw and kw not in msg:
            return False
        return True

    def _rebuild(self):
        """按当前过滤条件重绘全部日志（丢弃旧行后调用）"""
        self.text.clear()
        for ts, level, msg in self._lines:
            if not self._passes_filter(level, msg):
                continue
            prefix = LEVEL_PREFIX.get(level, "")
            line = f"[{ts}] {prefix} {msg}".strip()
            self._append_line(line, level)

    def _apply_filter(self):
        """过滤条件变化 → 重绘"""
        self._rebuild()

    def _update_status(self):
        self.status.setText(
            f"共 {len(self._lines)} 条"
            f"（当前显示 {len(self.text.toPlainText().splitlines())} 行）"
        )

    # ---------------- 操作 ----------------
    def clear(self):
        """清空日志"""
        self._lines.clear()
        self.text.clear()
        self._update_status()

    def save_to_file(self):
        """把当前【过滤后】的内容另存为文本文件"""
        if not self._lines:
            QMessageBox.information(self, "无日志", "当前没有日志内容可保存。")
            return

        default_name = f"运行日志_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        path, _ = QFileDialog.getSaveFileName(
            self, "保存日志", default_name, "文本文件 (*.txt);;所有文件 (*.*)")
        if not path:
            return

        try:
            with open(path, "w", encoding="utf-8") as f:
                for ts, level, msg in self._lines:
                    prefix = LEVEL_PREFIX.get(level, "")
                    f.write(f"[{ts}] {prefix} {msg}\n".strip() + "\n")
        except Exception as e:
            QMessageBox.critical(self, "保存失败", f"无法写入文件：\n{e}")
            return

        self.status.setText(f"已保存：{path}")
        QMessageBox.information(self, "保存完成", f"日志已保存到：\n{path}")
