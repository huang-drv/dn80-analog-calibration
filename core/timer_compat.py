"""Suppress Qt precise-timer downgrade warnings on Windows.

Install immediately after creating QApplication. Other Qt messages are
forwarded to the previous message handler, or to stderr as a fallback.
"""
from __future__ import annotations

from .qt_compat import QtCore, QtWidgets
QtMsgType = QtCore.QtMsgType
qInstallMessageHandler = QtCore.qInstallMessageHandler
QApplication = QtWidgets.QApplication

# Match the Qt timer downgrade diagnostics.
_NOISE_PATTERNS = (
    "Failed to create a precise timer",
    "downgrading to a coarse one",
    "QEventDispatcherWin32Private::registerTimer",
)

_installed = False
_default_handler = None


def _default_output(msg_type, context, message: str) -> None:
    """Write Qt messages to stderr when no previous handler is installed."""
    import sys
    try:
        stream = sys.stderr
        prefix = ""
        if msg_type == QtMsgType.QtWarningMsg:
            prefix = "Warning: "
        elif msg_type == QtMsgType.QtCriticalMsg:
            prefix = "Critical: "
        elif msg_type == QtMsgType.QtFatalMsg:
            prefix = "Fatal: "
        stream.write(f"{prefix}{message}\n")
        stream.flush()
    except Exception:
        pass


def _message_handler(msg_type, context, message: str) -> None:
    """Suppress timer diagnostics and forward other Qt messages."""
    if any(pat in message for pat in _NOISE_PATTERNS):
        return
    if _default_handler is not None:
        _default_handler(msg_type, context, message)
    else:
        _default_output(msg_type, context, message)


def silence_precise_timer_warning(app: QApplication | None = None) -> None:
    """Configure timer resolution and install the message filter once."""
    global _installed, _default_handler

    if app is None:
        app = QApplication.instance()
    if app is None:
        return

    # Use the default timer resolution when supported by this Qt version.
    try:
        app.setTimerResolution(0)
    except Exception:
        pass

    # Keep the previous handler so unrelated messages remain visible.
    if not _installed:
        _default_handler = qInstallMessageHandler(_message_handler)
        if _default_handler is None:
            _default_handler = _default_output
        _installed = True
