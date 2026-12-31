"""Qt 兼容层：自动适配 PySide2（兼容 Win7 SP1 + Win10/11）与 PySide6（Win10/11）。

优先顺序：
  - 若环境变量 SCPI_QT_LIB 显式指定了 PySide2 或 PySide6，则按指定加载；
  - 否则优先 PySide6，不可用时自动回退到 PySide2（Win7 打包环境只装 PySide2）。
"""
from __future__ import annotations

import os
import sys

_pref = (os.environ.get("SCPI_QT_LIB") or "").strip()

if _pref == "PyQt5":
    import PyQt5 as QT_PKG
    from PyQt5 import QtCore, QtGui, QtWidgets
    if not hasattr(QtCore, "Signal"):
        QtCore.Signal = QtCore.pyqtSignal
    QT_LIB = "PyQt5"
elif _pref == "PySide2":
    import PySide2 as QT_PKG
    from PySide2 import QtCore, QtGui, QtWidgets
    QT_LIB = "PySide2"
elif _pref == "PySide6":
    import PySide6 as QT_PKG
    from PySide6 import QtCore, QtGui, QtWidgets
    QT_LIB = "PySide6"
else:
    try:
        import PySide6 as QT_PKG
        from PySide6 import QtCore, QtGui, QtWidgets
        QT_LIB = "PySide6"
    except ImportError:
        try:
            import PySide2 as QT_PKG
            from PySide2 import QtCore, QtGui, QtWidgets
            QT_LIB = "PySide2"
        except ImportError:
            import PyQt5 as QT_PKG
            from PyQt5 import QtCore, QtGui, QtWidgets
            if not hasattr(QtCore, "Signal"):
                QtCore.Signal = QtCore.pyqtSignal
            QT_LIB = "PyQt5"

# 强制 pyqtgraph 与当前进程使用同一套 Qt 绑定，避免 Qt5/Qt6 混用导致平台插件崩溃
os.environ["PYQTGRAPH_QT_LIB"] = QT_LIB

# 仅在源码运行时指定 Qt 插件路径；打包成 exe 后由 PyInstaller 运行时钩子负责
if not getattr(sys, "frozen", False):
    _plugin_dir = os.path.join(os.path.dirname(QT_PKG.__file__), "plugins")
    if os.path.isdir(_plugin_dir):
        os.environ["QT_PLUGIN_PATH"] = _plugin_dir
        os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = os.path.join(_plugin_dir, "platforms")


def exec_qt(obj):
    """兼容 PySide2 (exec_) 与 PySide6 (exec) 的事件循环调用。"""
    fn = getattr(obj, "exec", None) or getattr(obj, "exec_")
    return fn()


__all__ = ["QT_LIB", "QT_PKG", "QtCore", "QtGui", "QtWidgets", "exec_qt"]
