# DN80 模拟量精度校准 —— 打包为 exe
#
# 用法（项目根目录）：
#   python build_app.py
#
# 产物：dist\DN80 模拟量精度校准\DN80 模拟量精度校准.exe
# 把整个 dist\DN80 模拟量精度校准 文件夹拷到现场电脑，双击 exe 即可运行。
#
# 说明：
#   - 用 Python 调用 PyInstaller，参数以 Unicode 传给子进程，
#     避免 PowerShell 管道把中文名按 GBK 传成乱码
#   - app.ico 同时作为 exe 图标和窗口图标（打包进包内，main.py 运行期读取）
#   - channels_config.json / ao_channels_config.json 会一并拷到 exe 旁边，
#     程序读写的都是 exe 同目录下的这两个文件（见 core/constants.py 的 BASE_DIR）
#   - 测试报告输出在 exe 同目录下的 TestReports
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

APP_NAME = "DN80 模拟量精度校准"
ROOT = Path(__file__).resolve().parent


def _detect_qt_lib() -> str:
    pref = (os.environ.get("SCPI_QT_LIB") or "").strip()
    if pref in ("PyQt5", "PySide2", "PySide6"):
        return pref
    for name in ("PySide2", "PySide6", "PyQt5"):
        try:
            __import__(name)
            return name
        except ImportError:
            continue
    return "PySide6"


def main() -> int:
    qt_lib = _detect_qt_lib()
    print(f"使用 Qt 绑定：{qt_lib}")
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name", APP_NAME,
        "--hidden-import", f"{qt_lib}.QtCore",
        "--hidden-import", f"{qt_lib}.QtGui",
        "--hidden-import", f"{qt_lib}.QtWidgets",
        "--hidden-import", "serial",
        "--hidden-import", "serial.tools.list_ports",
        "--hidden-import", "usb",
        "--hidden-import", "usb.backend.libusb1",
        "--hidden-import", "usb.backend.libusb0",
        "--hidden-import", "usb.backend.openusb",
        "--hidden-import", "pyvisa_py",
        "--hidden-import", "pyvisa_py.usb",
        "--hidden-import", "pyvisa_py.serial",
        "--hidden-import", "pyvisa_py.tcpip",
    ]
    # 排除用不到的 Qt 绑定与重型库：
    #   避免多套 Qt 绑定被打进来导致平台插件初始化失败
    exclude_qts = [q for q in ("PyQt5", "PyQt6", "PySide2", "PySide6") if q != qt_lib]
    for mod in (
        *exclude_qts,
        "matplotlib", "scipy", "IPython", "notebook", "nbconvert", "nbformat",
        "numba", "gevent", "zmq", "h5py", "lxml", "sphinx", "docutils",
        "jsonschema", "tornado", "jedi", "parso", "cryptography", "PIL",
        "tkinter",
    ):
        args += ["--exclude-module", mod]
    # 图标：exe 图标 + 打包进包内供窗口图标使用（main.py 运行期读取 app.ico）
    icon = ROOT / "app.ico"
    if icon.exists():
        args += ["--icon", str(icon), "--add-data", f"{icon}{os.pathsep}."]
    args.append("main.py")
    print("运行：", " ".join(args))
    ret = subprocess.run(args, cwd=ROOT).returncode
    if ret != 0:
        print(f"[失败] PyInstaller 退出码 {ret}")
        return ret

    # 配置文件拷到 exe 旁边（程序优先读取它们，缺失时回退到内置默认值）
    dist_dir = ROOT / "dist" / APP_NAME
    for cfg in ("channels_config.json", "ao_channels_config.json"):
        src = ROOT / cfg
        if src.exists():
            shutil.copy2(src, dist_dir / cfg)

    print()
    print(f"打包完成：{dist_dir / (APP_NAME + '.exe')}")
    print(f"把整个「{dist_dir}」文件夹拷到目标电脑，双击 exe 运行。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
