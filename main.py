"""
模拟量采集精度测试系统 —— 程序入口。

本文件只负责启动 GUI；业务逻辑分布在：
    core/  配置持久化 / SCPI 驱动 / 精度评定 / 报告生成 / 后台线程
    ui/    连接控件 / 参数弹窗 / 图表页签 / 主窗口
"""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from ui.main_window import FiveChannelAIMainWindow


def main() -> int:
    app = QApplication(sys.argv)
    win = FiveChannelAIMainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
