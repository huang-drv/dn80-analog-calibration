from __future__ import annotations
import os
import sys
import threading

from core.qt_compat import QT_LIB, QtCore, QtGui, QtWidgets, exec_qt
Qt = QtCore.Qt
QFont = QtGui.QFont
QIcon = QtGui.QIcon
QApplication = QtWidgets.QApplication
from core.timer_compat import silence_precise_timer_warning
from ui.main_window import FiveChannelAIMainWindow


def _resource_path(name: str) -> str:
    """
    取随程序分发的资源文件路径。

    - 源码运行：就在项目根目录
    - 打包成 exe：PyInstaller 解包目录（sys._MEIPASS）
    """
    base = getattr(sys, "_MEIPASS", None)
    if base is None:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, name)


def _force_utf8_stdio() -> None:
    """
    把控制台输出统一为 UTF-8。

    ⚠️ Windows 中文系统的控制台默认代码页是 936（GBK）：
        print 中文日志时，遇到 GBK 里没有的字符（emoji、±、→、… 等）
        会直接抛 UnicodeEncodeError；从 GBK 文本文件里读出来的内容
        也会显示成乱码。项目约定全部 UTF-8，所以启动时显式切换。

        errors="replace" 做兜底：万一控制台不支持某些字符，
        显示成 ? 也绝不因为一条日志把整个测试流程打断。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main() -> int:
    _force_utf8_stdio()
    # 统一 Win7 / Win10 高 DPI 缩放策略（Qt5 需显式开启；Qt6 默认已开启，调用旧属性会报弃用警告）
    try:
        if QT_LIB != "PySide6":
            if hasattr(Qt, "AA_EnableHighDpiScaling"):
                QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
            if hasattr(Qt, "AA_UseHighDpiPixmaps"):
                QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
        if hasattr(QApplication, "setHighDpiScaleFactorRoundingPolicy"):
            QApplication.setHighDpiScaleFactorRoundingPolicy(
                Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
            )
    except Exception:
        pass
    app = QApplication(sys.argv)
    if sys.platform.startswith("win"):
        app.setFont(QFont("Microsoft YaHei", 9))
    elif sys.platform == "darwin":
        app.setFont(QFont("PingFang SC", 12))
    # 窗口/任务栏图标（打包后随 exe 一起分发）
    icon_path = _resource_path("app.ico")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    # 静音 Windows 的“precise timer 降级”噪音（非错误，只影响定时器精度）
    silence_precise_timer_warning(app)
    win = FiveChannelAIMainWindow()
    win.show()
    return exec_qt(app)

if __name__ == "__main__":
    rc = main()
    # 若底层 NI-VISA 扫描线程在 C DLL 内卡死，避免退出时残留僵尸进程
    if any(t.name == "visa-scan" and t.is_alive() for t in threading.enumerate()):
        os._exit(rc)
    sys.exit(rc)
